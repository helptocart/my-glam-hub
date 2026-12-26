# Free Cloud Setup Guide (GitHub + Optional Render)

Everything is already pushed to **`https://github.com/helptocart/my-glam-hub`** — no secrets are stored inside the repo.

## 1. Your Free Link-in-Bio Website (GitHub Pages)
Live at: **`https://helptocart.github.io/my-glam-hub/`**
- Updates automatically every morning (**8:30 AM IST**) via GitHub Actions.
- Also updates whenever you rebuild locally and push.

## 2. 100% GitHub-Only Comment-to-DM (Zero Extra Accounts)
A free workflow (`.github/workflows/ig_comment_poll.yml`) checks new Instagram comments every **30 minutes** and sends DMs with the exact per-product links!
To turn it on:
1. Open your repo on GitHub → **Settings → Secrets and variables → Actions**.
2. Click **New repository secret** and add:
   - `META_ACCESS_TOKEN`
   - `IG_USER_ID`
   - `IG_USERNAME` *(optional)*
3. That's it! It runs automatically every 30 minutes (and you can also click **Actions → Run workflow** anytime).

## 3. Optional: Instant 24/7 Comment-to-DM Webhook (Render.com Free Tier)
If you want **instant** (1-second) DM replies instead of every 30 minutes:
1. Go to **https://render.com/** and click **Get Started → Sign in with GitHub** (`helptocart`).
2. Click **New → Blueprint** and select **`my-glam-hub`**.
3. Render reads `render.yaml` automatically and asks for your private keys (`META_ACCESS_TOKEN`, `IG_USER_ID`, `META_APP_SECRET`).
4. Paste the live Render URL (`https://YOUR-APP.onrender.com/webhook`) into your Meta Developer App → **Webhooks → Instagram (`comments`)** with verify token `my_glam_hub_verify`.
