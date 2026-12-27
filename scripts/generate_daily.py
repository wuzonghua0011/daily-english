#!/usr/bin/env python3
"""Generate a new daily American English learning article + expressive podcast MP3 audio
and prepend it to data/articles.json for GitHub Pages auto-publishing.
"""

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data" / "articles.json"
AUDIO_DIR = ROOT / "audio"

TEXT_MODEL = os.environ.get("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite")
TTS_MODEL = os.environ.get("GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts")
TIMEZONE = os.environ.get("APP_TIMEZONE", "Asia/Tokyo")

CATEGORIES = [
    "旅行见闻 · Travel Stories",
    "美剧与流行文化 · Pop Culture",
    "科技趣闻 · Tech & Daily Life",
    "日常生活与社交 · Daily Life",
    "社会热点与习惯 · Modern Habits",
    "轻松对话故事 · Casual Conversations",
]

VOICES = [
    ("Puck", "美式播客男声 · Puck"),
    ("Aoede", "美式播客女声 · Aoede"),
]


def normalize_key(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def save_pcm_to_wav(pcm_bytes: bytes, wav_path: Path, sample_rate: int = 24000) -> None:
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)


def wav_to_mp3(wav_path: Path, mp3_path: Path, bitrate: str = "48k") -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(wav_path),
            "-ac",
            "1",
            "-ar",
            "24000",
            "-b:a",
            bitrate,
            str(mp3_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def get_audio_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
    ).decode().strip()
    return float(out)


def detect_speech_segments(audio_path: Path, noise_db: str = "-35dB", min_silence: float = 0.45):
    """Return list of (start, end) non-silent speech intervals in seconds."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-i",
            str(audio_path),
            "-af",
            f"silencedetect=noise={noise_db}:d={min_silence}",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    stderr = proc.stderr
    total_dur = get_audio_duration(audio_path)

    silences = []
    cur_start = None
    for line in stderr.splitlines():
        m_start = re.search(r"silence_start:\s*([0-9.]+)", line)
        if m_start:
            cur_start = float(m_start.group(1))
        m_end = re.search(r"silence_end:\s*([0-9.]+)", line)
        if m_end and cur_start is not None:
            silences.append((cur_start, float(m_end.group(1))))
            cur_start = None
    if cur_start is not None:
        silences.append((cur_start, total_dur))

    segments = []
    pos = 0.0
    for s_start, s_end in silences:
        if s_start - pos > 0.15:
            segments.append((max(0.0, pos - 0.03), min(total_dur, s_start + 0.05)))
        pos = s_end
    if total_dur - pos > 0.15:
        segments.append((max(0.0, pos - 0.03), total_dur))
    return segments


_LAST_TTS_TS = 0.0
TTS_MIN_INTERVAL = float(os.environ.get("TTS_MIN_INTERVAL", "22"))


def synthesize_tts_wav(client: genai.Client, prompt: str, voice_name: str, wav_path: Path) -> None:
    """Call Gemini TTS with Free-Tier pacing (<=3 RPM) and smart 429/503 retry."""
    global _LAST_TTS_TS
    last_err = None
    for attempt in range(1, 9):
        elapsed = time.monotonic() - _LAST_TTS_TS
        if _LAST_TTS_TS > 0 and elapsed < TTS_MIN_INTERVAL:
            sleep_pad = TTS_MIN_INTERVAL - elapsed
            print(f"[TTS pace] sleeping {sleep_pad:.1f}s to respect Free Tier RPM...", file=sys.stderr)
            time.sleep(sleep_pad)
        try:
            _LAST_TTS_TS = time.monotonic()
            response = client.models.generate_content(
                model=TTS_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=types.SpeechConfig(
                        voice_config=types.VoiceConfig(
                            prebuilt_voice_config=types.PrebuiltVoiceConfig(
                                voice_name=voice_name
                            )
                        )
                    ),
                ),
            )
            parts = response.candidates[0].content.parts
            audio_bytes = None
            for part in parts:
                if getattr(part, "inline_data", None) and part.inline_data.data:
                    audio_bytes = part.inline_data.data
                    break
            if not audio_bytes:
                raise RuntimeError("Empty audio response from Gemini TTS")
            save_pcm_to_wav(audio_bytes, wav_path)
            return
        except Exception as exc:
            last_err = exc
            err_str = str(exc)
            m = re.search(r"retry in\s+([0-9.]+)s", err_str, re.I)
            if m:
                wait_s = float(m.group(1)) + 3.0
            elif "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                wait_s = 65.0
            else:
                wait_s = attempt * 6
            print(f"[TTS retry {attempt}/8] {exc} — sleeping {wait_s:.1f}s...", file=sys.stderr)
            time.sleep(wait_s)
    raise RuntimeError(f"TTS failed after 8 attempts: {last_err}")


def build_sprite_mp3(
    client: genai.Client,
    items: list[str],
    voice_name: str,
    mp3_path: Path,
    style_hint: str,
) -> dict[str, list[float]]:
    """Synthesize a list of phrases or sentences into one MP3 sprite + timestamp map.
    Falls back to individual clip concatenation if silence detection does not match item count,
    guaranteeing 100% alignment between text and audio.
    """
    unique_items = []
    seen = set()
    for it in items:
        k = normalize_key(it)
        if k and k not in seen:
            seen.add(k)
            unique_items.append(it.strip())

    if not unique_items:
        return {}

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        # First try batch synthesis with explicit 1.2s pauses (fast & cheap: 1 API call)
        numbered_lines = "\n\n".join(unique_items)
        batch_prompt = (
            f"Read each line below in {style_hint}. "
            "Do NOT read any numbers or extra commentary—only read the exact English text on each line. "
            "Pause cleanly for about 1.2 seconds of complete silence between lines:\n\n"
            f"{numbered_lines}"
        )
        batch_wav = td_path / "batch.wav"
        synthesize_tts_wav(client, batch_prompt, voice_name, batch_wav)
        wav_to_mp3(batch_wav, mp3_path, bitrate="48k")

        # Try several silence thresholds on the final MP3 so timestamps match decoded MP3 exactly
        for noise_db in ("-35dB", "-30dB", "-40dB"):
            for min_sil in (0.55, 0.45, 0.38, 0.30, 0.65, 0.80, 0.25):
                segs = detect_speech_segments(mp3_path, noise_db=noise_db, min_silence=min_sil)
                if len(segs) == len(unique_items):
                    return {
                        normalize_key(text): [round(st, 2), round(en, 2)]
                        for text, (st, en) in zip(unique_items, segs)
                    }

        # Fallback: split into smaller chunks of 5 items, synthesize each chunk, and concat with 0.6s silence
        print(
            f"[Sprite] Batch segment count mismatch for {mp3_path.name}; falling back to exact per-item concat.",
            file=sys.stderr,
        )
        concat_parts = []
        sprite_map = {}
        cursor = 0.0
        gap_wav = td_path / "gap.wav"
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                "-t", "0.5", str(gap_wav),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        for idx, text in enumerate(unique_items):
            item_wav = td_path / f"item_{idx}.wav"
            synthesize_tts_wav(
                client,
                f"Read ONLY this exact English text in {style_hint}, with no extra words:\n{text}",
                voice_name,
                item_wav,
            )
            dur = get_audio_duration(item_wav)
            sprite_map[normalize_key(text)] = [round(cursor, 2), round(cursor + dur, 2)]
            concat_parts.append(item_wav)
            cursor += dur
            if idx < len(unique_items) - 1:
                concat_parts.append(gap_wav)
                cursor += 0.5

        list_file = td_path / "concat.txt"
        list_file.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in concat_parts), encoding="utf-8"
        )
        merged_wav = td_path / "merged.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(merged_wav)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        wav_to_mp3(merged_wav, mp3_path, bitrate="48k")
        return sprite_map


def generate_article_json(
    client: genai.Client, day_number: int, today_str: str, next_category: str, recent_titles: list[str]
) -> dict:
    recent_block = "\n".join(f"- {t}" for t in recent_titles[:10]) or "- (none yet)"
    prompt = f"""You are an American English podcast writer and ESL coach for a Chinese intermediate-upper learner whose goals are:
1) Everyday life & overseas travel
2) Watching American TV shows & listening to English podcasts without subtitles

Write Day {day_number} ({today_str}) in the category: "{next_category}".
Avoid repeating any of these recent topics/titles:
{recent_block}

Return ONLY a valid JSON object (no markdown fences) matching this exact schema:
{{
  "id": "{today_str}-day-{day_number}",
  "dayNumber": {day_number},
  "date": "{today_str}",
  "category": "{next_category}",
  "title": "Catchy natural English title",
  "subtitle": "简明中文副标题（15-25字）",
  "wordCount": 290,
  "paragraphs": [
    {{ "en": "Paragraph 1 in natural conversational American English...", "zh": "自然流畅的中文译文..." }},
    {{ "en": "Paragraph 2...", "zh": "..." }},
    {{ "en": "Paragraph 3...", "zh": "..." }},
    {{ "en": "Paragraph 4...", "zh": "..." }}
  ],
  "phrases": [
    {{
      "text": "exact phrase as it appears in the article",
      "ipa": "/.../",
      "pos": "短语动词",
      "meaning": "简洁中文释义",
      "tip": "美式连读/弱读/重音提示",
      "example": "A natural everyday or travel example sentence."
    }}
  ],
  "vocab": {{
    "word": {{ "ipa": "/.../", "pos": "n./v./adj./adv.", "meaning": "中文释义" }}
  }},
  "keyExpressions": [
    {{
      "term": "base form of expression",
      "ipa": "/.../",
      "meaning": "中文释义",
      "tip": "美式发音连读与重音要点",
      "exampleEn": "Natural American English example sentence.",
      "exampleZh": "自然中文例句译文。"
    }}
  ],
  "shadowing": [
    {{
      "marked": "Sentence with <strong>STRESSED</strong> words and <span class=\\"slash\\">/</span> thought-group pauses.",
      "plain": "Exact plain English sentence matching the article."
    }}
  ],
  "speakingPrompts": [
    "Open-ended speaking question 1 in natural English (with brief Chinese hint in parentheses)",
    "Open-ended speaking question 2 in natural English (with brief Chinese hint in parentheses)"
  ]
}}

Requirements:
- Total article length: 250-340 words across 4 paragraphs.
- Tone: natural, warm, conversational American English (like a great podcast or sitcom monologue), great for reading aloud.
- Include 10-14 items in "phrases" (exact substrings from paragraphs[].en).
- Include 45-70 content words in "vocab" (lowercase keys) covering key words in the article.
- Include 6-7 items in "keyExpressions".
- Include 3 items in "shadowing" taken from the article.
- Include 2 items in "speakingPrompts".
- Set "wordCount" to the actual word count of the English paragraphs.
"""
    response = None
    last_err = None
    for attempt in range(1, 6):
        try:
            response = client.models.generate_content(
                model=TEXT_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.85,
                ),
            )
            break
        except Exception as exc:
            last_err = exc
            wait_s = attempt * 10
            print(f"[Text retry {attempt}/5] {exc} — sleeping {wait_s}s...", file=sys.stderr)
            time.sleep(wait_s)
    if response is None:
        raise RuntimeError(f"Article generation failed after 5 attempts: {last_err}")
    raw = response.text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S)
    article = json.loads(raw)

    # Recalculate exact wordCount
    full_en = " ".join(p["en"] for p in article.get("paragraphs", []))
    article["wordCount"] = len(full_en.split())
    article["id"] = f"{today_str}-day-{day_number}"
    article["dayNumber"] = day_number
    article["date"] = today_str
    return article


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="Generate even if today already exists")
    args = parser.parse_args()

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print("Error: GEMINI_API_KEY environment variable is not set.", file=sys.stderr)
        sys.exit(1)

    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)

    articles = json.loads(DATA_PATH.read_text(encoding="utf-8")) if DATA_PATH.exists() else []
    now_local = datetime.datetime.now(ZoneInfo(TIMEZONE))
    today_str = now_local.strftime("%Y-%m-%d")

    if not args.force and any(a.get("date") == today_str for a in articles):
        print(f"Article for {today_str} already exists. Skipping (use --force to override).")
        return

    day_number = max((int(a.get("dayNumber", 0)) for a in articles), default=0) + 1
    next_category = CATEGORIES[(day_number - 1) % len(CATEGORIES)]
    voice_name, voice_label = VOICES[(day_number - 1) % len(VOICES)]
    recent_titles = [a.get("title", "") for a in articles[:10]]

    client = genai.Client(api_key=api_key)
    tts_client = genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version="v1beta"))

    print(f"Generating Day {day_number} ({today_str}) | {next_category} | Voice: {voice_name}...")
    article = generate_article_json(client, day_number, today_str, next_category, recent_titles)

    # 1. Full article audio
    full_script = article["title"] + ".\n\n" + "\n\n".join(p["en"] for p in article["paragraphs"])
    article_mp3_rel = f"audio/day-{day_number}-article.mp3"
    with tempfile.TemporaryDirectory() as td:
        art_wav = Path(td) / "article.wav"
        print("Synthesizing full article narration...")
        synthesize_tts_wav(
            tts_client,
            "Read the following short essay in a warm, lively, expressive American podcast host style, "
            "with natural intonation, conversational rhythm, and brief pauses between paragraphs. "
            "Read ONLY the exact text below without adding any intro or outro:\n\n"
            + full_script,
            voice_name,
            art_wav,
        )
        wav_to_mp3(art_wav, ROOT / article_mp3_rel, bitrate="48k")

    # 2. Sentence sprite (keyExpression examples + shadowing + phrase examples)
    sentences = []
    for ex in article.get("keyExpressions", []):
        if ex.get("exampleEn"):
            sentences.append(ex["exampleEn"])
    for sh in article.get("shadowing", []):
        if sh.get("plain"):
            sentences.append(sh["plain"])
    for ph in article.get("phrases", []):
        if ph.get("example"):
            sentences.append(ph["example"])

    sent_mp3_rel = f"audio/day-{day_number}-sentences.mp3"
    print(f"Synthesizing sentence sprite ({len(sentences)} items)...")
    sent_map = build_sprite_mp3(
        tts_client,
        sentences,
        voice_name,
        ROOT / sent_mp3_rel,
        style_hint="a natural, expressive American conversational tone",
    )

    # 3. Phrase sprite (keyExpression terms + highlighted phrases)
    phrases = []
    for ex in article.get("keyExpressions", []):
        if ex.get("term"):
            phrases.append(ex["term"])
    for ph in article.get("phrases", []):
        if ph.get("text"):
            phrases.append(ph["text"])

    phrase_mp3_rel = f"audio/day-{day_number}-phrases.mp3"
    print(f"Synthesizing phrase sprite ({len(phrases)} items)...")
    phrase_map = build_sprite_mp3(
        tts_client,
        phrases,
        voice_name,
        ROOT / phrase_mp3_rel,
        style_hint="clear, natural American English pronunciation",
    )

    article["voiceLabel"] = voice_label
    article["audioUrl"] = article_mp3_rel
    article["sentenceSpriteUrl"] = sent_mp3_rel
    article["sentenceSpriteMap"] = sent_map
    article["phraseSpriteUrl"] = phrase_mp3_rel
    article["phraseSpriteMap"] = phrase_map

    articles.insert(0, article)
    DATA_PATH.write_text(json.dumps(articles, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Done! Added Day {day_number}: {article['title']}")


if __name__ == "__main__":
    main()
