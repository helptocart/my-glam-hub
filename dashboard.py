"""Lightweight Control & Approval Dashboard for My.Glam.Hub.

Built with Python's standard library (`http.server`) so it runs smoothly on an
Acer Aspire 5 (8 GB RAM) with zero extra dependencies — replacing Telegram with
a built-in mobile-friendly Approval Queue right inside the dashboard.

Run on laptop only:
    python3 dashboard.py
    # Open http://localhost:8000

Run with Android phone access (same Wi-Fi):
    python3 dashboard.py --lan
    # Open the printed http://<laptop-ip>:8000 link on your phone
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

from src.excel_tracker import DEFAULT_EXCEL_PATH, ExcelTracker
from src.guards import get_upcoming_festivals, load_settings
from src.intake_and_checker import check_tracker_links, ingest_manual_product, ingest_trending_file
from src.kaggle_renderer import load_kaggle_credentials, prepare_kaggle_bundle
from src.link_bio_generator import DEFAULT_DOCS_DIR, generate_link_bio
from src.security import (
    ALLOWED_VIDEO_EXTS,
    MAX_JSON_BODY_BYTES,
    SecurityError,
    SlidingWindowRateLimiter,
    redact_secrets_in_text,
    safe_resolve_child,
    scan_repo_for_secrets,
)
from src.service_manager import ServiceManager
from src.usage_meter import UsageLimitExceeded, UsageMeter

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_VIDEOS_DIR = BASE_DIR / "data" / "videos"
DEFAULT_CHARACTER_DIR = BASE_DIR / "character_sheets"
DEFAULT_TRENDING_CSV = BASE_DIR / "data" / "trending_feed.csv"


def get_lan_ip() -> str:
    """Best-effort detection of local Wi-Fi IP address for phone access."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("192.0.2.1", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except OSError:
        return "127.0.0.1"


def list_models(character_dir: Path = DEFAULT_CHARACTER_DIR) -> list[dict]:
    models: list[dict] = []
    if not character_dir.exists():
        return models
    for path in sorted(character_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            models.append(
                {
                    "model_id": data.get("model_id", path.stem),
                    "display_name": data.get("display_name", path.stem),
                }
            )
        except Exception:
            continue
    return models


def build_approval_queue(rows: list[dict], videos_dir: Path = DEFAULT_VIDEOS_DIR) -> list[dict]:
    """Group PENDING rows by Video_ID into ready-to-approve cards."""
    grouped: dict[str, dict] = {}
    for r in rows:
        if str(r.get("Approval_Status", "")).upper() != "PENDING":
            continue
        vid = str(r.get("Video_ID", "")).strip()
        if not vid:
            continue
        pipe = str(r.get("Pipeline", "INDIA")).upper()
        if vid not in grouped:
            platforms = [
                label
                for key, label in (
                    ("Post_IG", "IG"),
                    ("Post_YT", "YT"),
                    ("Post_FB", "FB"),
                    ("Post_TT", "TT"),
                )
                if str(r.get(key, "SKIP")).upper() != "SKIP"
            ]
            preview_file = ""
            if videos_dir.exists():
                for ext in (".mp4", ".webm", ".mov"):
                    candidate = videos_dir / f"{vid}{ext}"
                    if candidate.is_file():
                        preview_file = f"/videos/{candidate.name}"
                        break
            grouped[vid] = {
                "video_id": vid,
                "look_code": str(r.get("Look_Code", "")),
                "pipeline": pipe,
                "video_title": str(r.get("Video_Title", "")),
                "tags": str(r.get("Tags", "")),
                "hashtags": str(r.get("Hashtags", "")),
                "model_id": str(r.get("Model_ID", "")),
                "platforms": platforms,
                "preview_url": preview_file,
                "products": [],
            }
        grouped[vid]["products"].append(
            {
                "product_name": str(r.get("Product_Name", "")),
                "category": str(r.get("Category", "")),
                "platform_store": str(r.get("Platform_Store", "")),
                "price_original": float(r.get("Price_Original") or 0),
                "price_current": float(r.get("Price_Current") or 0),
                "affiliate_link": str(r.get("Affiliate_Link", "")),
                "price_drop_alert": str(r.get("Price_Drop_Alert", "NO")),
                "stock_status": str(r.get("Stock_Status", "IN_STOCK")),
            }
        )
    return list(grouped.values())


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>My.Glam.Hub — Control &amp; Approval Dashboard</title>
  <style>
    :root {
      --bg: #0b1120;
      --panel: #111827;
      --card: #1f2937;
      --text: #f8fafc;
      --muted: #94a3b8;
      --border: #334155;
      --accent: #f43f5e;
      --green: #10b981;
      --amber: #f59e0b;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 16px;
      line-height: 1.4;
    }
    .wrap { max-width: 1220px; margin: 0 auto; display: grid; gap: 16px; }
    header {
      display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
      background: var(--panel); padding: 16px 20px; border-radius: 14px; border: 1px solid var(--border);
    }
    header h1 { font-size: 1.35rem; }
    header p { font-size: 0.84rem; color: var(--muted); margin-top: 2px; }
    .actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    button {
      padding: 9px 14px; border-radius: 9px; border: 1px solid var(--border);
      background: var(--card); color: var(--text); cursor: pointer; font-weight: 600; font-size: 0.84rem;
    }
    button:active { transform: translateY(1px); }
    button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
    button.approve { background: rgba(16, 185, 129, 0.22); border-color: var(--green); color: #6ee7b7; }
    button.reject { background: rgba(244, 63, 94, 0.18); border-color: var(--accent); color: #fda4af; }
    button.on { background: rgba(16, 185, 129, 0.2); border-color: var(--green); color: #6ee7b7; }
    button.off { background: rgba(244, 63, 94, 0.14); border-color: rgba(244, 63, 94, 0.45); color: #fda4af; }
    .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 10px; }
    .stat {
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px;
    }
    .stat .label { color: var(--muted); font-size: 0.76rem; }
    .stat .value { font-size: 1.4rem; font-weight: 700; margin-top: 3px; }
    .panel {
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 16px 18px;
    }
    .panel-head {
      display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
      margin-bottom: 12px;
    }
    .panel h2 { font-size: 1.02rem; }
    .queue-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 12px; }
    .q-card {
      background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px;
      display: grid; gap: 10px;
    }
    .q-card video { width: 100%; border-radius: 10px; background: #000; max-height: 280px; }
    .q-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; flex-wrap: wrap; }
    .q-meta { font-size: 0.8rem; color: var(--muted); }
    .q-products { display: grid; gap: 6px; border-top: 1px solid var(--border); padding-top: 8px; font-size: 0.83rem; }
    .q-prod { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .q-btns { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .services { display: grid; grid-template-columns: repeat(auto-fit, minmax(215px, 1fr)); gap: 10px; }
    .svc {
      display: flex; justify-content: space-between; align-items: center;
      background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px;
      font-size: 0.86rem;
    }
    .form-grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px;
    }
    input, select {
      width: 100%; padding: 9px 11px; border-radius: 8px; border: 1px solid var(--border);
      background: var(--card); color: var(--text); font-size: 0.86rem;
    }
    label.field { display: grid; gap: 4px; font-size: 0.76rem; color: var(--muted); }
    .filters { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
    .chip {
      padding: 6px 11px; border-radius: 999px; font-size: 0.78rem;
      border: 1px solid var(--border); background: var(--card); color: var(--muted); cursor: pointer;
    }
    .chip.active { background: var(--accent); border-color: var(--accent); color: #fff; }
    table { width: 100%; border-collapse: collapse; font-size: 0.83rem; }
    th, td { text-align: left; padding: 10px 8px; border-bottom: 1px solid var(--border); vertical-align: top; }
    th { color: var(--muted); font-weight: 600; font-size: 0.74rem; text-transform: uppercase; }
    a { color: #fda4af; text-decoration: none; }
    .badge {
      display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.71rem; font-weight: 700;
      background: #334155; color: #e2e8f0;
    }
    .badge.pending { background: rgba(245, 158, 11, 0.2); color: #fcd34d; }
    .badge.approved { background: rgba(16, 185, 129, 0.2); color: #6ee7b7; }
    .badge.rejected { background: rgba(244, 63, 94, 0.2); color: #fda4af; }
    .badge.look { background: rgba(244, 63, 94, 0.22); color: #fda4af; }
    .table-wrap { overflow-x: auto; }
    .fest { font-size: 0.84rem; color: var(--muted); }
    .empty { color: var(--muted); font-size: 0.88rem; padding: 8px 0; }
    #toast { font-size: 0.84rem; color: #6ee7b7; min-height: 20px; font-weight: 600; }
    #toast.err { color: #fda4af; }
    details summary { cursor: pointer; font-weight: 600; font-size: 0.96rem; }
    @media (max-width: 640px) {
      body { padding: 10px; }
      header { padding: 14px; }
      .panel { padding: 14px; }
    }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>My.Glam.Hub</h1>
        <p>Built-in Approval Queue &amp; Control Dashboard · India (IG/YT/FB) &amp; Global (TikTok)</p>
      </div>
      <div class="actions">
        <button id="autoPostBtn">AUTO_POST: ...</button>
        <button id="refreshBtn">Refresh</button>
        <button class="primary" id="rebuildBioBtn">Rebuild Link-in-Bio</button>
      </div>
    </header>

    <div id="toast"></div>

    <section class="stats" id="stats"></section>

    <section class="panel" id="queuePanel">
      <div class="panel-head">
        <h2 id="queueHeading">Approval Queue (0 pending)</h2>
        <div class="actions">
          <button class="approve" id="approveAllBtn" style="display:none">Approve All Pending</button>
        </div>
      </div>
      <div id="queue" class="queue-grid"></div>
    </section>

    <section class="panel">
      <details id="addProductDetails">
        <summary>+ Add Manual Outfit / Product Link</summary>
        <form id="addForm" style="margin-top:12px; display:grid; gap:10px;">
          <div class="form-grid">
            <label class="field">Product URL *<input name="product_url" type="url" placeholder="https://www.myntra.com/..." required /></label>
            <label class="field">Affiliate Link *<input name="affiliate_link" type="url" placeholder="https://earnkaro.com/..." required /></label>
            <label class="field">Product Name *<input name="product_name" placeholder="Maroon Anarkali Kurti" required /></label>
            <label class="field">Current Price *<input name="price_current" type="number" step="0.01" min="0" required /></label>
            <label class="field">Category<input name="category" placeholder="Kurti / Shirt / Saree (auto)" /></label>
            <label class="field">Original Price (optional)<input name="price_original" type="number" step="0.01" min="0" placeholder="Auto = Current Price" /></label>
            <label class="field">Video Title (optional)<input name="video_title" placeholder="Auto-generated if blank" /></label>
            <label class="field">Video ID (optional)<input name="video_id" placeholder="Auto-generated if blank" /></label>
            <label class="field">Look Code (optional)<input name="look_code" placeholder="Auto #LOOK next" /></label>
            <label class="field">Model (optional)<select name="model_id" id="modelSelect"><option value="">Auto-pick best model</option></select></label>
            <label class="field">Tags (optional)<input name="tags" placeholder="Auto-generated if blank" /></label>
            <label class="field">Hashtags (optional)<input name="hashtags" placeholder="Auto + #affiliate #ad" /></label>
          </div>
          <div>
            <button type="submit" class="primary">Add Product to Tracker</button>
          </div>
        </form>
      </details>
    </section>

    <section class="panel">
      <h2>Pipeline Services (Start / Stop)</h2>
      <div class="services" id="services"></div>
    </section>

    <section class="panel">
      <div class="panel-head">
        <h2>Dependency Usage Meter &amp; Safety Guard <span id="usageOverallBadge" class="badge">OK</span></h2>
        <div class="actions">
          <button id="scanSecBtn">Run Security Scan</button>
          <button id="resetUsageBtn">Reset Counters</button>
        </div>
      </div>
      <div id="securitySummary" class="fest" style="margin-bottom:10px">Checking secret hygiene...</div>
      <div class="services" id="usageMeters"></div>
      <div id="usageAlerts" class="fest" style="margin-top:10px"></div>
    </section>

    <section class="panel">
      <h2>Upcoming Festival &amp; Season Priorities</h2>
      <div class="fest" id="festivals">Loading...</div>
    </section>

    <section class="panel">
      <div class="panel-head">
        <h2>Campaign Videos &amp; Per-Product Affiliate Links</h2>
        <div class="filters">
          <input id="searchBox" type="search" placeholder="Search title, #LOOK, store..." style="width:200px" />
          <button class="chip active" data-filter="ALL">All</button>
          <button class="chip" data-filter="PENDING">Pending</button>
          <button class="chip" data-filter="APPROVED">Approved</button>
          <button class="chip" data-filter="REJECTED">Rejected</button>
          <button class="chip" data-filter="INDIA">India</button>
          <button class="chip" data-filter="INTL">Global</button>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Video / Look</th>
              <th>Pipeline</th>
              <th>Title &amp; Tags</th>
              <th>Product &amp; Price</th>
              <th>Affiliate Link</th>
              <th>Platforms</th>
              <th>Status</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody id="rows"></tbody>
        </table>
      </div>
    </section>
  </div>

  <script>
    const SERVICE_LABELS = {
      scraper: "Trend Scraper",
      video_queue: "Video Queue Builder",
      auto_poster: "Auto-Poster",
      dm_listener: "Comment-to-DM Listener",
      link_checker: "OOS & Price-Drop Checker",
      cloud_backup: "Cloud Backup Sync"
    };

    let lastData = null;
    let activeFilter = "ALL";

    function esc(v) {
      return String(v ?? "").replace(/[&<>"']/g, c => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }[c]));
    }

    function safeHref(url) {
      const s = String(url || "").trim();
      return /^https?:\\/\\//i.test(s) ? esc(s) : "#";
    }

    function toast(msg, isErr = false) {
      const el = document.getElementById("toast");
      el.textContent = msg;
      el.className = isErr ? "err" : "";
      setTimeout(() => { if (el.textContent === msg) el.textContent = ""; }, 3500);
    }

    function renderRows() {
      if (!lastData) return;
      const q = (document.getElementById("searchBox").value || "").trim().toLowerCase();
      const filtered = (lastData.rows || []).filter(r => {
        if (activeFilter === "INDIA" || activeFilter === "INTL") {
          if (String(r.Pipeline || "").toUpperCase() !== activeFilter) return false;
        } else if (activeFilter !== "ALL") {
          if (String(r.Approval_Status || "").toUpperCase() !== activeFilter) return false;
        }
        if (!q) return true;
        return [r.Video_ID, r.Look_Code, r.Video_Title, r.Tags, r.Product_Name, r.Platform_Store, r.Category]
          .join(" ").toLowerCase().includes(q);
      });

      const tbody = document.getElementById("rows");
      tbody.innerHTML = filtered.map(r => {
        const cur = r.Pipeline === "INDIA" ? "₹" : "$";
        const st = String(r.Approval_Status || "PENDING").toLowerCase();
        const plats = [
          r.Post_IG !== "SKIP" ? `IG:${r.Post_IG}` : "",
          r.Post_YT !== "SKIP" ? `YT:${r.Post_YT}` : "",
          r.Post_FB !== "SKIP" ? `FB:${r.Post_FB}` : "",
          r.Post_TT !== "SKIP" ? `TT:${r.Post_TT}` : ""
        ].filter(Boolean).join(" · ");
        const vid = esc(r.Video_ID);
        return `<tr>
          <td><strong>${vid}</strong><br/><span class="badge look">${esc(r.Look_Code)}</span></td>
          <td>${esc(r.Pipeline)}</td>
          <td><strong>${esc(r.Video_Title)}</strong><br/><span style="color:var(--muted)">${esc(r.Tags)}</span></td>
          <td>${esc(r.Product_Name)} (${esc(r.Platform_Store)})<br/><strong>${cur}${esc(r.Price_Current)}</strong> ${String(r.Price_Drop_Alert || "").startsWith("DROP") ? `<span class="badge approved">${esc(r.Price_Drop_Alert)}</span>` : ""}</td>
          <td><a href="${safeHref(r.Affiliate_Link)}" target="_blank" rel="noopener noreferrer">Open Link</a></td>
          <td>${esc(plats)}</td>
          <td><span class="badge ${esc(st)}">${esc(r.Approval_Status)}</span></td>
          <td>
            <div style="display:flex;gap:4px;flex-wrap:wrap">
              <button class="approve" onclick="decide('${vid}', 'APPROVED')">Approve</button>
              <button class="reject" onclick="decide('${vid}', 'REJECTED')">Reject</button>
              ${st !== "pending" ? `<button onclick="decide('${vid}', 'PENDING')">Reset</button>` : ""}
            </div>
          </td>
        </tr>`;
      }).join("") || '<tr><td colspan="8" class="empty">No matching rows.</td></tr>';
    }

    async function loadState() {
      const res = await fetch("/api/state");
      const data = await res.json();
      lastData = data;

      const autoBtn = document.getElementById("autoPostBtn");
      const on = Boolean(data.settings.auto_post);
      autoBtn.textContent = on ? "AUTO_POST: ON" : "AUTO_POST: OFF (Approval)";
      autoBtn.className = on ? "on" : "off";
      autoBtn.onclick = async () => {
        await fetch("/api/auto-post", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({enabled: !on})
        });
        toast(`AUTO_POST switched ${!on ? "ON" : "OFF"}`);
        loadState();
      };

      const modelSelect = document.getElementById("modelSelect");
      if (modelSelect.options.length <= 1 && (data.models || []).length) {
        modelSelect.innerHTML = '<option value="">Auto-pick best model</option>' + data.models.map(m =>
          `<option value="${esc(m.model_id)}">${esc(m.display_name)}</option>`
        ).join("");
      }

      const s = data.stats;
      const cards = [
        ["Pending Approvals", s.pending_approvals],
        ["Approved Videos", s.approved_videos],
        ["Total Videos", s.total_videos],
        ["Per-Product Links", s.total_products],
        ["India / Global", `${s.india_videos} / ${s.intl_videos}`],
        ["Price-Drop Alerts", s.price_drop_alerts],
        ["Out-of-Stock", s.out_of_stock_items],
        ["Clicks / DMs", `${s.total_clicks} / ${s.total_dms}`]
      ];
      document.getElementById("stats").innerHTML = cards.map(([l, v]) =>
        `<div class="stat"><div class="label">${esc(l)}</div><div class="value">${esc(v)}</div></div>`
      ).join("");

      const queue = data.approval_queue || [];
      document.getElementById("queueHeading").textContent = `Approval Queue (${queue.length} pending)`;
      const approveAllBtn = document.getElementById("approveAllBtn");
      approveAllBtn.style.display = queue.length > 1 ? "inline-block" : "none";
      approveAllBtn.onclick = async () => {
        const res = await fetch("/api/decision-bulk", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({video_ids: queue.map(q => q.video_id), decision: "APPROVED"})
        });
        const out = await res.json();
        toast(`Approved ${out.updated_videos} video(s) & updated link-in-bio`);
        loadState();
      };

      document.getElementById("queue").innerHTML = queue.length ? queue.map(item => {
        const cur = item.pipeline === "INDIA" ? "₹" : "$";
        const preview = item.preview_url
          ? `<video src="${esc(item.preview_url)}" controls playsinline preload="metadata"></video>`
          : "";
        const productsHtml = item.products.map(p => `
          <div class="q-prod">
            <span><strong>${esc(p.product_name)}</strong> (${esc(p.platform_store)}) — ${cur}${esc(p.price_current)}
              ${String(p.price_drop_alert || "").startsWith("DROP") ? `<span class="badge approved">${esc(p.price_drop_alert)}</span>` : ""}
            </span>
            <a href="${safeHref(p.affiliate_link)}" target="_blank" rel="noopener noreferrer">Link</a>
          </div>
        `).join("");
        const vid = esc(item.video_id);
        return `
          <div class="q-card">
            ${preview}
            <div class="q-top">
              <div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:4px">
                  <span class="badge look">${esc(item.look_code)}</span>
                  <span class="badge">${esc(item.pipeline)}</span>
                  <span class="badge">${esc(item.platforms.join(" · "))}</span>
                </div>
                <strong>${esc(item.video_title)}</strong>
              </div>
              <span class="q-meta">${vid}</span>
            </div>
            <div class="q-meta">${esc(item.hashtags)}</div>
            <div class="q-products">${productsHtml}</div>
            <div class="q-btns">
              <button class="approve" onclick="decide('${vid}', 'APPROVED')">✅ Approve &amp; Queue</button>
              <button class="reject" onclick="decide('${vid}', 'REJECTED')">❌ Reject</button>
            </div>
            <button onclick="stageKaggle('${vid}')">🚀 Prepare Free Kaggle GPU Job</button>
          </div>`;
      }).join("") : '<div class="empty">All caught up — no videos waiting for approval.</div>';

      const svcEl = document.getElementById("services");
      svcEl.innerHTML = Object.entries(data.settings.services || {}).map(([key, running]) =>
        `<div class="svc">
          <span>${esc(SERVICE_LABELS[key] || key)}</span>
          <button class="${running ? "on" : "off"}" onclick="toggleSvc('${esc(key)}', ${!running})">
            ${running ? "Running" : "Stopped"}
          </button>
        </div>`
      ).join("");

      const festEl = document.getElementById("festivals");
      festEl.innerHTML = (data.festivals || []).length
        ? data.festivals.map(f => `• <strong>${esc(f.name)}</strong> (${esc(f.pipeline)}, in ${esc(f.days_away)}d) — ${esc(f.categories.join(", "))}`).join("<br/>")
        : "No festival lead windows active today.";

      const sec = data.security || {};
      const secEl = document.getElementById("securitySummary");
      if (sec.ok) {
        const permNote = sec.env_status && sec.env_status.permissions_safe === false ? " (⚠️ tighten .env permissions)" : "";
        secEl.innerHTML = `<span class="badge approved">SECRETS SAFE</span> .gitignore protects .env · 0 hardcoded leaks found${esc(permNote)}`;
      } else {
        secEl.innerHTML = `<span class="badge rejected">SECURITY ALERT</span> ${esc(sec.finding_count || 0)} finding(s) detected — click Run Security Scan for details.`;
      }

      const usage = data.usage || {overall_status: "OK", services: [], alerts: []};
      const overallBadge = document.getElementById("usageOverallBadge");
      const oStatus = String(usage.overall_status || "OK").toUpperCase();
      overallBadge.textContent = oStatus;
      overallBadge.className = "badge " + (oStatus === "STOPPED" ? "rejected" : (oStatus === "WARNING" ? "pending" : "approved"));

      document.getElementById("usageMeters").innerHTML = (usage.services || []).map(u => {
        const barColor = u.status === "STOPPED" ? "#f43f5e" : (u.status === "WARNING" ? "#f59e0b" : "#10b981");
        const w = Math.min(100, Number(u.pct || 0));
        return `<div class="svc" style="display:grid;gap:6px;align-items:stretch">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
            <strong>${esc(u.label)}</strong>
            <span class="badge ${u.status === "STOPPED" ? "rejected" : (u.status === "WARNING" ? "pending" : "approved")}">${esc(u.status)}</span>
          </div>
          <div style="background:#0f172a;border-radius:999px;height:7px;overflow:hidden">
            <div style="width:${w}%;height:100%;background:${barColor}"></div>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.78rem;color:var(--muted)">
            <span>${esc(u.count)} / ${esc(u.limit)} per ${esc(u.window)} (${esc(u.pct)}%)</span>
            <button class="${u.manual_stop ? "on" : "off"}" style="padding:4px 9px;font-size:0.74rem" onclick="toggleMeterStop('${esc(u.service)}', ${!u.manual_stop})">
              ${u.manual_stop ? "Resume" : "Stop"}
            </button>
          </div>
        </div>`;
      }).join("");

      const alertsEl = document.getElementById("usageAlerts");
      alertsEl.innerHTML = (usage.alerts || []).length
        ? "<strong>Recent Usage Alerts:</strong><br/>" + usage.alerts.slice(0, 5).map(a =>
            `• [${esc(a.status)}] ${esc(a.message)} <span style="opacity:0.65">(${esc(a.time)})</span>`
          ).join("<br/>")
        : "No usage warnings or auto-stops triggered.";

      renderRows();
    }

    async function toggleMeterStop(service, stopped) {
      const res = await fetch("/api/usage/stop", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({service, stopped})
      });
      const out = await res.json();
      if (!out.ok) { toast(out.error || "Could not update safety stop", true); return; }
      toast(`${service}: ${stopped ? "Manually STOPPED" : "Resumed"}`);
      loadState();
    }

    async function toggleSvc(name, running) {
      await fetch("/api/service", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({name, running})
      });
      toast(`${SERVICE_LABELS[name] || name}: ${running ? "Started" : "Stopped"}`);
      loadState();
    }

    async function decide(video_id, decision) {
      const res = await fetch("/api/decision", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({video_id, decision})
      });
      const out = await res.json();
      if (!out.ok) { toast(out.error || "Update failed", true); return; }
      toast(`${video_id} → ${decision} (link-in-bio synced)`);
      loadState();
    }

    async function stageKaggle(video_id) {
      toast(`Preparing Kaggle GPU bundle for ${video_id}...`);
      const res = await fetch("/api/kaggle-stage", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({video_id})
      });
      const out = await res.json();
      if (!out.ok) { toast(out.error || "Kaggle staging failed", true); return; }
      toast(`Kaggle GPU bundle ready for ${video_id}! Double-click RENDER_ON_KAGGLE.bat to render.`);
    }

    document.getElementById("addForm").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const payload = Object.fromEntries(fd.entries());
      const res = await fetch("/api/products", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload)
      });
      const out = await res.json();
      if (!out.ok) { toast(out.error || "Could not add product", true); return; }
      toast(`Added ${out.row.Product_Name} (${out.row.Look_Code}) → ${out.row.Approval_Status}`);
      e.target.reset();
      loadState();
    };

    document.querySelectorAll(".chip").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".chip").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        activeFilter = btn.dataset.filter;
        renderRows();
      });
    });

    document.getElementById("searchBox").addEventListener("input", renderRows);
    document.getElementById("refreshBtn").onclick = () => { loadState(); toast("Refreshed"); };
    document.getElementById("scanSecBtn").onclick = async () => {
      const res = await fetch("/api/security/scan", {method: "POST"});
      const d = await res.json();
      if (!d.ok) { toast(d.error || "Scan failed", true); return; }
      const r = d.report;
      toast(r.ok ? "Security scan passed: 0 secret leaks!" : `Found ${r.finding_count} security issue(s)!`, !r.ok);
      loadState();
    };
    document.getElementById("resetUsageBtn").onclick = async () => {
      const res = await fetch("/api/usage/reset", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
      const d = await res.json();
      if (!d.ok) { toast(d.error || "Reset failed", true); return; }
      toast("Usage counters reset");
      loadState();
    };
    document.getElementById("checkLinksBtn").onclick = async () => {
      toast("Checking stock & prices...");
      const res = await fetch("/api/check-links", {method: "POST"});
      const d = await res.json();
      if (!d.ok) { toast(d.error || "Link check failed", true); return; }
      const s = d.summary;
      toast(`Checked ${s.checked}: ${s.in_stock} in stock, ${s.out_of_stock} OOS, ${s.broken_links} broken, ${s.blocked_urls || 0} blocked${s.stopped_by_limit ? " (STOPPED at limit)" : ""}`);
      loadState();
    };
    document.getElementById("importTrendingBtn").onclick = async () => {
      toast("Importing trending outfits...");
      const res = await fetch("/api/import-trending", {method: "POST"});
      const d = await res.json();
      if (!d.ok) { toast(d.error || "Import failed", true); return; }
      toast(`Imported ${d.added_count} trending outfit(s) (${d.skipped.length} skipped)`);
      loadState();
    };
    document.getElementById("rebuildBioBtn").onclick = async () => {
      const res = await fetch("/api/rebuild-bio", {method: "POST"});
      const d = await res.json();
      toast(`Link-in-bio rebuilt: ${d.path}`);
    };

    loadState();
    setInterval(loadState, 15000);
  </script>
</body>
</html>
"""


def create_handler(
    excel_path: Path = DEFAULT_EXCEL_PATH,
    docs_dir: Path = DEFAULT_DOCS_DIR,
    videos_dir: Path = DEFAULT_VIDEOS_DIR,
    settings_path: Optional[Path] = None,
    trending_csv: Path = DEFAULT_TRENDING_CSV,
    jobs_dir: Optional[Path] = None,
    usage_path: Optional[Path] = None,
):
    meter = UsageMeter(usage_path) if usage_path else UsageMeter()
    write_limiter = SlidingWindowRateLimiter(max_requests=60, window_seconds=60)

    class DashboardHandler(BaseHTTPRequestHandler):
        def _apply_security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: https:; media-src 'self'; frame-ancestors 'none'; base-uri 'self'",
            )

        def _send_json(self, payload: dict, status: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self._apply_security_headers()
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if length > MAX_JSON_BODY_BYTES:
                raise SecurityError("Request body too large (max 1 MB).")
            if length <= 0:
                return {}
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON payload must be an object.")
            return data

        def _mgr(self) -> ServiceManager:
            return ServiceManager(settings_path) if settings_path else ServiceManager()

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/":
                raw = DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self._apply_security_headers()
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/api/state":
                tracker = ExcelTracker(excel_path)
                rows = tracker.read_all()
                self._send_json(
                    {
                        "settings": self._mgr().load(),
                        "stats": tracker.get_stats(),
                        "approval_queue": build_approval_queue(rows, videos_dir=videos_dir),
                        "rows": rows,
                        "festivals": get_upcoming_festivals(),
                        "models": list_models(),
                        "usage": meter.get_snapshot(),
                        "security": scan_repo_for_secrets(BASE_DIR),
                    }
                )
                return

            if path.startswith("/videos/"):
                raw_name = unquote(path[len("/videos/"):])
                try:
                    target = safe_resolve_child(videos_dir, raw_name)
                except SecurityError as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                if target.suffix.lower() not in ALLOWED_VIDEO_EXTS or not target.is_file():
                    self._send_json({"error": "Video not found"}, status=404)
                    return
                data = target.read_bytes()
                mime = mimetypes.guess_type(str(target))[0] or "video/mp4"
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self._apply_security_headers()
                self.end_headers()
                self.wfile.write(data)
                return

            self._send_json({"error": "Not found"}, status=404)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            client_ip = self.client_address[0] if self.client_address else "unknown"
            allowed, _ = write_limiter.allow(client_ip)
            if not allowed:
                self._send_json({"ok": False, "error": "Too many requests — please slow down."}, status=429)
                return
            try:
                body = self._read_json()
            except SecurityError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=413)
                return
            except (json.JSONDecodeError, ValueError) as exc:
                self._send_json({"ok": False, "error": f"Invalid JSON: {exc}"}, status=400)
                return

            # Allow resetting/resuming usage guards even if dashboard_writes hit limit
            if path == "/api/usage/reset":
                service = str(body.get("service", "")).strip() or None
                try:
                    snap = meter.reset(service)
                    self._send_json({"ok": True, "usage": snap})
                except KeyError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                return

            if path == "/api/usage/stop":
                service = str(body.get("service", "")).strip()
                stopped = bool(body.get("stopped", True))
                try:
                    snap = meter.set_manual_stop(service, stopped)
                    self._send_json({"ok": True, "usage": snap})
                except KeyError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                return

            if path == "/api/security/scan":
                report = scan_repo_for_secrets(BASE_DIR)
                self._send_json({"ok": True, "report": report})
                return

            try:
                meter.consume("dashboard_writes", 1)
            except UsageLimitExceeded as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=429)
                return

            if path == "/api/auto-post":
                updated = self._mgr().set_auto_post(bool(body.get("enabled", False)))
                self._send_json({"ok": True, "auto_post": updated["auto_post"]})
                return

            if path == "/api/service":
                name = str(body.get("name", ""))
                running = bool(body.get("running", False))
                try:
                    updated = self._mgr().set_service(name, running)
                    self._send_json({"ok": True, "services": updated["services"]})
                except KeyError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                return

            if path == "/api/decision":
                tracker = ExcelTracker(excel_path)
                video_id = str(body.get("video_id", "")).strip()
                decision = str(body.get("decision", "")).strip()
                try:
                    count = tracker.update_approval_status(video_id, decision)
                    if count > 0:
                        generate_link_bio(tracker.excel_path, docs_dir)
                    self._send_json({"ok": True, "updated_rows": count})
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                return

            if path == "/api/decision-bulk":
                tracker = ExcelTracker(excel_path)
                video_ids = [str(v).strip() for v in body.get("video_ids", []) if str(v).strip()]
                decision = str(body.get("decision", "APPROVED")).strip()
                try:
                    updated_videos = 0
                    updated_rows = 0
                    for vid in video_ids:
                        cnt = tracker.update_approval_status(vid, decision)
                        if cnt > 0:
                            updated_videos += 1
                            updated_rows += cnt
                    if updated_rows > 0:
                        generate_link_bio(tracker.excel_path, docs_dir)
                    self._send_json({"ok": True, "updated_videos": updated_videos, "updated_rows": updated_rows})
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                return

            if path == "/api/products":
                cfg = load_settings(settings_path) if settings_path else self._mgr().load()
                try:
                    kwargs = dict(
                        product_url=str(body.get("product_url", "")).strip(),
                        affiliate_link=str(body.get("affiliate_link", "")).strip(),
                        product_name=str(body.get("product_name", "")).strip(),
                        category=str(body.get("category", "")).strip() or "Fashion",
                        price_current=float(body.get("price_current") or 0),
                        price_original=float(body.get("price_original") or 0) or None,
                        video_title=str(body.get("video_title", "")).strip(),
                        tags=str(body.get("tags", "")).strip(),
                        hashtags=str(body.get("hashtags", "")).strip(),
                        video_id=str(body.get("video_id", "")).strip(),
                        look_code=str(body.get("look_code", "")).strip(),
                        model_id=str(body.get("model_id", "")).strip(),
                        excel_path=excel_path,
                        docs_dir=docs_dir,
                        settings=cfg,
                        build_manifest=bool(jobs_dir is not None or excel_path == DEFAULT_EXCEL_PATH),
                    )
                    if jobs_dir is not None:
                        kwargs["jobs_dir"] = jobs_dir
                    row = ingest_manual_product(**kwargs)
                    self._send_json({"ok": True, "row": row}, status=201)
                except (ValueError, TypeError) as exc:
                    self._send_json({"ok": False, "error": redact_secrets_in_text(str(exc))}, status=400)
                return

            if path == "/api/check-links":
                cfg = load_settings(settings_path) if settings_path else self._mgr().load()
                try:
                    summary = check_tracker_links(
                        excel_path=excel_path, docs_dir=docs_dir, settings=cfg, usage_meter=meter
                    )
                    self._send_json({"ok": True, "summary": summary})
                except Exception as exc:
                    self._send_json({"ok": False, "error": redact_secrets_in_text(str(exc))}, status=400)
                return

            if path == "/api/import-trending":
                cfg = load_settings(settings_path) if settings_path else self._mgr().load()
                try:
                    kwargs = dict(
                        feed_path=trending_csv,
                        excel_path=excel_path,
                        docs_dir=docs_dir,
                        limit=min(20, max(1, int(body.get("limit", 3)))),
                        settings=cfg,
                        usage_meter=meter,
                    )
                    if jobs_dir is not None:
                        kwargs["jobs_dir"] = jobs_dir
                    res = ingest_trending_file(**kwargs)
                    self._send_json(
                        {"ok": True, "added_count": res["added_count"], "skipped": res["skipped"]}
                    )
                except UsageLimitExceeded as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=429)
                except Exception as exc:
                    self._send_json({"ok": False, "error": redact_secrets_in_text(str(exc))}, status=400)
                return

            if path == "/api/kaggle-stage":
                video_id = str(body.get("video_id", "")).strip()
                try:
                    k_user, _, _ = load_kaggle_credentials()
                    kwargs = dict(
                        video_id=video_id,
                        kaggle_username=k_user,
                        excel_path=excel_path,
                    )
                    if jobs_dir is not None:
                        kwargs["jobs_dir"] = jobs_dir
                    bundle = prepare_kaggle_bundle(**kwargs)
                    self._send_json({"ok": True, "bundle": bundle})
                except Exception as exc:
                    self._send_json({"ok": False, "error": redact_secrets_in_text(str(exc))}, status=400)
                return

            if path == "/api/rebuild-bio":
                out = generate_link_bio(excel_path, docs_dir)
                self._send_json({"ok": True, "path": str(out)})
                return

            self._send_json({"error": "Not found"}, status=404)

        def log_message(self, format: str, *args) -> None:
            return  # Keep terminal clean

    return DashboardHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="My.Glam.Hub Control & Approval Dashboard")
    parser.add_argument("--lan", action="store_true", help="Allow Android phone access on the same Wi-Fi")
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")), help="Port number (default 8000)")
    args = parser.parse_args()

    host = "0.0.0.0" if args.lan else "127.0.0.1"
    server = ThreadingHTTPServer((host, args.port), create_handler())
    print(f"My.Glam.Hub Dashboard running at http://localhost:{args.port}")
    if args.lan:
        print(f"Open on your Android phone (same Wi-Fi): http://{get_lan_ip()}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")


if __name__ == "__main__":
    main()
