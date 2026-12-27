# 每日英语交互阅读器 · 在线自动更新版

开箱即用的个人英语听说学习网站：内置你已有的 **Day 1 – Day 4** 全部文章与真人感美式播客配音，部署到 **GitHub Pages** 后，每天早上 **9:00（日本时间）** 由 GitHub Actions 自动生成新文章和真人感配音并上线。

## 文件结构

```text
daily_english_site/
├── index.html                        # 轻量级交互阅读器前端（约 30 KB，手机秒开）
├── data/articles.json                # 全部文章结构化数据（已含 Day 1–4）
├── audio/                            # 独立 MP3 音频文件夹（已含 Day 1–4 全部配音）
├── scripts/generate_daily.py         # 每日自动生成文章 + Gemini 真人感 TTS 配音脚本
├── requirements.txt                  # Python 依赖（google-genai）
└── .github/workflows/daily-update.yml # GitHub Actions 每天 9:00 定时更新任务
```

## 5 分钟上线步骤

### 第 1 步：创建 GitHub 仓库并上传文件
1. 登录 [GitHub](https://github.com/)，点击右上角 **+** → **New repository**，仓库名填 `daily-english`（选 **Public** 即可免费开启 GitHub Pages），点击 **Create repository**。
2. 解压本压缩包，将里面的全部文件（注意包含隐藏文件夹 `.github/`）推送或上传到仓库根目录。

> 命令行一键推送参考（在解压后的文件夹里运行）：
> ```bash
> git init -b main
> git add .
> git commit -m "Initial daily English reader"
> git remote add origin https://github.com/你的用户名/daily-english.git
> git push -u origin main
> ```

### 第 2 步：开启 GitHub Pages（获取你的专属网址）
1. 进入仓库的 **Settings** → 左侧 **Pages**。
2. **Build and deployment** → **Source** 选 **Deploy from a branch**。
3. **Branch** 选 `main`，目录选 `/ (root)`，点 **Save**。
4. 等 1 分钟刷新页面，顶部会出现你的固定网址：`https://你的用户名.github.io/daily-english/`。

### 第 3 步：配置 Gemini API Key（开启每日自动更新）
1. 前往 [Google AI Studio](https://aistudio.google.com/apikey) 创建一个免费的 Gemini API Key 并复制。
2. 回到 GitHub 仓库 → **Settings** → 左侧 **Secrets and variables** → **Actions** → 点击 **New repository secret**。
3. **Name** 填 `GEMINI_API_KEY`，**Secret** 粘贴你的 Key，点 **Add secret**。

### 第 4 步：手动测试一次自动更新
1. 点击仓库顶部的 **Actions** → 左侧选中 **Daily English Article Auto-Update**。
2. 点击右侧 **Run workflow**（如果要当天强制多生成一篇测试，把 `force` 改成 `true`）。
3. 约 1–2 分钟跑完后，刷新你的网站就能看到新一天文章和真人感配音自动上线。

### 第 5 步：添加到 iPhone 主屏幕
在 iPhone Safari 打开你的网站地址 → 点击底部分享按钮 → **添加到主屏幕**，以后就像独立 App 一样一点即开。
