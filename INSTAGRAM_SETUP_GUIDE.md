# Instagram Auto-Post & Comment-to-DM Setup (Free Official Meta API)

> **Never share your Instagram/Facebook password anywhere.** Everything connects via free official Meta tokens stored only in your laptop's private `.env` file.

## Step 1: Confirm Your Instagram + Facebook Link (Done!)
- Instagram account is set to **Business**
- Linked to your **Facebook Page**

## Step 2: Create a Free Meta Developer App (5 Minutes)
1. Go to **https://developers.facebook.com/** and log in with your Facebook account.
2. Click **My Apps → Create App → Business** (name it `MyGlamHub`).
3. Add the **Instagram Graph API** and **Webhooks** products (both free).
4. In **Graph API Explorer**, select your app, generate a **Page / User Access Token** with these permissions:
   - `instagram_basic`
   - `instagram_content_publish`
   - `instagram_manage_comments`
   - `instagram_manage_messages`
   - `pages_show_list`
   - `pages_read_engagement`
5. Copy these 3 values into your laptop's private **`.env`** file:
   - `META_ACCESS_TOKEN=...`
   - `IG_USER_ID=...` (your Instagram Business account numeric ID)
   - `FB_PAGE_ID=...` (your linked Facebook Page ID)
   - *(Optional)* `META_APP_SECRET=...` and `IG_USERNAME=...`

## Step 3: Test Safely (No Posting Yet!)
Inside your `my_glam_hub` folder on your Acer Aspire 5:
```bash
python -m src.instagram_publisher --check
python -m src.instagram_publisher --preview IND-DEMO-001
```

## Step 4: Publish an Approved Reel
1. First approve the video in your **Dashboard** (`AUTO_POST` stays `OFF` until you trust it!).
2. Meta requires the `.mp4` to be at a **public HTTPS link** (e.g., upload free to GitHub Releases or Cloudflare R2 free tier).
3. Run:
   ```bash
   python -m src.instagram_publisher --publish IND-DEMO-001 --video-url https://YOUR-PUBLIC-MP4-URL
   ```

## Step 5: Turn On Comment-to-DM Auto-Reply
1. Start the free listener:
   ```bash
   python -m src.dm_webhook --port 8080
   ```
   *(Use free **Cloudflare Tunnel**, **ngrok**, or free **Render** hosting to give Meta a public `https://.../webhook` URL.)*
2. In your Meta Developer App → **Webhooks → Instagram**, enter:
   - **Callback URL:** `https://YOUR-PUBLIC-URL/webhook`
   - **Verify Token:** `my_glam_hub_verify` (or whatever you set in `META_VERIFY_TOKEN`)
   - Subscribe to the **`comments`** field!

When someone comments `"link"`, `"lnk"`, `"price"`, or `"pp"`, My.Glam.Hub automatically DMs **every unique product link** from that Reel, replies `"Sent to your DM!"`, and updates **`DM_Sent`** on your Dashboard!
