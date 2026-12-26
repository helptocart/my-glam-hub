# My.Glam.Hub — Automated Fashion Affiliate Platform

100% free-first dual-pipeline affiliate marketing system built to run smoothly on an **Acer Aspire 5 (i5, 8 GB RAM, integrated graphics)**.

## Pipelines
- **India:** Instagram Reels, YouTube Shorts, Facebook Reels (`Myntra`, `Flipkart`, `Amazon India`, `Meesho`) — Scheduled **12:00, 18:00, 21:00 IST**
- **International:** TikTok (`Amazon US`, `Temu`, `AliExpress`)

## Quick Start

```bash
pip install -r requirements.txt
cp .env.example .env

# 1) Create demo Excel tracker (per-product affiliate links)
python3 -m src.cli --seed-demo

# 2) Build the free GitHub Pages link-in-bio site (docs/index.html)
python3 -m src.cli --build-bio

# 3) Check campaign stats & upcoming festival priorities
python3 -m src.cli --stats --festivals

# 4) Start the Control & Approval Dashboard
python3 dashboard.py           # Laptop only: http://localhost:8000
python3 dashboard.py --lan     # Laptop + Android phone on same Wi-Fi
```

## Built-In Approval Queue (No Bot Required)
Everything runs inside [dashboard.py](dashboard.py):
- **Approval Queue:** Review grouped `PENDING` videos (with optional `.mp4` preview from `data/videos/<Video_ID>.mp4`), all per-product affiliate links, and one-tap **Approve & Queue** / **Reject** (plus **Approve All Pending**).
- **Auto-Sync:** Every decision automatically updates your tracker and rebuilds `docs/index.html` (link-in-bio page).
- **Manual Outfit Form:** Paste a new product URL + affiliate link straight from your laptop or phone.
- **Toggles & Filters:** `AUTO_POST` toggle, 6 service start/stop buttons, search, and status/pipeline filters.

## Phase 3: Free Try-On & 360° Video Studio
1. **Generate 4 locked model portraits once** using [`character_sheets/REFERENCE_SHEET_PROMPTS.md`](character_sheets/REFERENCE_SHEET_PROMPTS.md) and save them to `character_sheets/refs/`.
2. **Build job manifests** from your tracker (pairs locked model + 5–6 product photo slots + overlay metadata + 360° prompts):
   ```bash
   python3 -m src.video_studio --build-jobs
   ```
3. **Run free cloud AI generation** by opening [`notebooks/MyGlamHub_Free_TryOn_Studio.ipynb`](notebooks/MyGlamHub_Free_TryOn_Studio.ipynb) in **Google Colab (T4 GPU)** or **Kaggle** (includes automatic FFmpeg multi-frame Ken Burns fallback).
4. **Or render locally with free FFmpeg** (`winget install Gyan.FFmpeg` on Windows / `sudo apt install ffmpeg` on Linux):
   ```bash
   # Stitch 5–6 try-on frames into a 9:16 vertical reel with price/store/#LOOK overlays
   python3 -m src.video_studio --render IND-DEMO-001 --frames-dir data/tryon_frames/IND-DEMO-001

   # Or add overlays to an AI 360° clip
   python3 -m src.video_studio --render IND-DEMO-001 --input-video raw_360.mp4
   ```
   Finished videos save straight to `data/videos/<Video_ID>.mp4` and automatically appear with an inline player in your **Dashboard Approval Queue**!

## Optional: Telegram Approval Bot (Affybot)
If you ever want remote notifications outside Wi-Fi, run `python3 telegram_bot.py --setup` on your laptop after pasting your `@BotFather` token into the hidden prompt.

## Folder Layout
- `config/settings.json` — `auto_post` toggle (defaults to `false`), schedules, keywords, service flags
- `config/festival_calendar.json` — Proactive festival/seasonal fashion priorities
- `character_sheets/` — 4 locked consistent AI model profiles + `REFERENCE_SHEET_PROMPTS.md`
- `notebooks/MyGlamHub_Free_TryOn_Studio.ipynb` — Free Colab/Kaggle virtual try-on & 360° video notebook
- `src/video_studio.py` — Job manifest builder + 9:16 FFmpeg overlay & Ken Burns stitcher
- `src/excel_tracker.py` — Auto-updating per-product `.xlsx` tracker
- `src/guards.py` — Duplicate guard, `#affiliate`/`#ad` disclosures, Sub-ID URL tracker, 20% price-drop alerts, smart DM filter/rate-limiter, festival calendar
- `src/link_bio_generator.py` — Generates `docs/index.html` + `docs/products.json` for free GitHub Pages hosting
- `dashboard.py` — Lightweight local control dashboard with start/stop toggles and built-in Approval Queue
- `telegram_bot.py` — Optional free Telegram Bot API approval notifications
