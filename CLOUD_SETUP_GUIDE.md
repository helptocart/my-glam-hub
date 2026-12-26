# Free Cloud Setup Guide (GitHub + Render.com Instant DM)

Everything is live on **`https://github.com/helptocart/my-glam-hub`** — zero secrets are stored in the repo.

## 1. Live Link-in-Bio Website (Already Live!)
- URL: **`https://helptocart.github.io/my-glam-hub/`**
- Updates automatically daily at **8:30 AM IST** via GitHub Actions.

## 2. One-Click Render.com Setup (Instant Comment-to-DM Webhook)
[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/helptocart/my-glam-hub)

**Simple 4-Step Setup (Takes ~2 Minutes, Free, No Credit Card):**
1. Click the **Deploy to Render** link above:
   `https://render.com/deploy?repo=https://github.com/helptocart/my-glam-hub`
2. Click **Sign in with GitHub** (`helptocart`) and approve access to `my-glam-hub`.
3. Render reads **`render.yaml`** automatically and asks for your private keys:
   - `META_ACCESS_TOKEN` *(from Meta Developer App)*
   - `IG_USER_ID` *(your Instagram Business numeric ID)*
   - `META_APP_SECRET` *(optional — recommended for extra security)*
   - `IG_USERNAME` *(optional — skips replies to your own comments)*
   - *(Leave `META_VERIFY_TOKEN` as `my_glam_hub_verify`.)*
4. Click **Apply** — Render builds your webhook in ~1–2 minutes and gives you a live HTTPS URL like:
   `https://my-glam-hub-dm-webhook.onrender.com`

**Connect to Instagram (Meta Developer App):**
- Open **Webhooks → Instagram → Edit Callback URL**
- **Callback URL:** `https://YOUR-RENDER-APP.onrender.com/webhook`
- **Verify Token:** `my_glam_hub_verify`
- Subscribe to the **`comments`** field!

> **Good to know:** Render's free tier sleeps after 15 minutes of no traffic (first wake-up takes ~30–60s). Your **GitHub Actions 30-min comment poller** acts as a free safety net so no comments are ever missed!

## 3. Backup 100% GitHub-Only Comment-to-DM (Every 30 Min)
To also enable `.github/workflows/ig_comment_poll.yml`:
1. GitHub Repo → **Settings → Secrets and variables → Actions**.
2. Add repository secrets: `META_ACCESS_TOKEN`, `IG_USER_ID`, and *(optional)* `IG_USERNAME`.
