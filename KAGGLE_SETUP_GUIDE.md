# Kaggle Free GPU Render Setup (`helptocart@gmail.com`)

Offload **all heavy AI image try-on & 9:16 vertical video rendering** to Kaggle's free GPU (~30 hrs/week free) so your **Acer Aspire 5** stays fast.

> **Security Rule:** Never paste your `kaggle.json` or `KAGGLE_KEY` in chat or GitHub. Keep it only in your private local `.env` file on your laptop.

---

## Step 1: Create Your Free Kaggle Account (2 Minutes)
1. Go to **https://www.kaggle.com/** and click **Register → Register with Google**.
2. Sign in using **`helptocart@gmail.com`**.
3. Verify your **phone number** in Kaggle settings (required once to unlock free **GPU** + **Internet** inside notebooks).

---

## Step 2: Grab Your Free Kaggle API Token
1. In Kaggle, click your profile photo (top-right) → **Settings**.
2. Scroll to **API** → click **Create New Token** (downloads a tiny file called `kaggle.json`).
3. Open `kaggle.json` in Notepad — you'll see two fields:
   - `"username"` → paste into your laptop's private `.env` as `KAGGLE_USERNAME=...`
   - `"key"` → paste into your laptop's private `.env` as `KAGGLE_KEY=...`
   *(Alternatively, place `kaggle.json` directly inside `C:\Users\<YourName>\.kaggle\kaggle.json`.)*

---

## Step 3: Verify Setup (1 Command or Double-Click)
Inside your `my_glam_hub` folder:
```bash
pip install kaggle
python -m src.kaggle_renderer --check
```
You should see `"credentials_ready": true` and `"daily_quota": { "limit": 10 }`.

---

## Step 4: Render Videos on Free Kaggle GPU (Double-Click!)
1. Put 1–6 product photos inside `data\product_images\<Video_ID>\` (e.g., `01_front.jpg`, `02_back.jpg`, `03_side.jpg`, `04_texture.jpg`).
2. **Double-click `RENDER_ON_KAGGLE.bat`** (or click **🚀 Prepare Free Kaggle GPU Job** inside your Dashboard).
3. It automatically:
   - Validates every image (no unsafe/disguised files)
   - Checks your daily **Usage Meter** cap (10 jobs/day, warns at 80%, stops at 100%)
   - Uploads a **private** dataset (manifest + locked model portrait + product photos)
   - Runs [MyGlamHub_Free_TryOn_Studio.ipynb](notebooks/MyGlamHub_Free_TryOn_Studio.ipynb) on **Kaggle's free T4/P100 GPU**
   - Falls back cleanly to smooth **FFmpeg Ken Burns** motion if Hugging Face try-on queues are busy
   - Downloads & validates the finished **`1080×1920` `.mp4`** straight into **`data\videos\<Video_ID>.mp4`**
4. Open your **Dashboard** — the video plays directly inside your **Approval Queue** ready to Approve or Reject!

---

## Headless Wan 2.2 5B Video Generation (Built In!)
Step 5 of [MyGlamHub_Free_TryOn_Studio.ipynb](notebooks/MyGlamHub_Free_TryOn_Studio.ipynb) runs **`Wan-AI/Wan2.2-TI2V-5B-Diffusers`** (Apache 2.0) **directly inside the notebook cells — zero public tunnels, zero ngrok/cloudflared** (safe with Kaggle's Dec 2026 rules):
- **T4-safe defaults:** `FP16`, `enable_sequential_cpu_offload()`, `vae.enable_tiling()`, `480×832` vertical 9:16, `49 frames @ 16 fps` (~3s AI clip, ~6–10 min including model download).
- **Faster 3-step option:** Set `WAN2_MODEL_ID = 'FastVideo/FastWan2.2-TI2V-5B-FullAttn-Diffusers'` inside Step 5.
- **Instant non-AI mode:** Set `ENABLE_WAN2 = False` to skip Wan 2.2 and render the smooth FFmpeg Ken Burns reel immediately.
- **Phone-only run:** Import `notebooks/MyGlamHub_Free_TryOn_Studio.ipynb` from `helptocart/my-glam-hub` in Kaggle, pick **Accelerator → GPU T4 x2** + **Internet → On**, and tap **Run All**.

---

## Built-In Safety Limits
- **Private by default:** Datasets and render notebooks on Kaggle are created with `is_private: true`.
- **Policy-safe:** Runs 100% headless inside Kaggle cells (no public tunnels/proxies/web UIs) and keeps volume low (2–3 videos/day).
- **Daily Quota Guard:** Tracked live in your Dashboard's **Dependency Usage Meter** (`Kaggle Free GPU Renders`: 10/day max, amber flag at 80%, automatic stop at 100%).
- **Manual Kill-Switch:** Click **Stop** on `Kaggle Free GPU Renders` inside your Dashboard anytime.
