"""Generates a free, mobile-first GitHub Pages link-in-bio site for My.Glam.Hub.

Reads directly from the Excel tracker, automatically hides OUT_OF_STOCK items,
and outputs:
- docs/products.json
- docs/index.html (searchable by #LOOK code, store, or category)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from src.excel_tracker import DEFAULT_EXCEL_PATH, ExcelTracker

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DOCS_DIR = BASE_DIR / "docs"

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>My.Glam.Hub — Shop Featured Looks</title>
  <style>
    :root {
      --bg: #0f172a;
      --card: #1e293b;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #f43f5e;
      --accent-soft: #fda4af;
      --border: #334155;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: linear-gradient(180deg, #0f172a 0%, #111827 100%);
      color: var(--text);
      min-height: 100vh;
      padding: 24px 16px 48px;
    }
    .wrap { max-width: 560px; margin: 0 auto; }
    header { text-align: center; margin-bottom: 20px; }
    header h1 { font-size: 1.6rem; letter-spacing: 0.02em; }
    header p { color: var(--muted); font-size: 0.9rem; margin-top: 6px; }
    .disclosure {
      background: rgba(244, 63, 94, 0.12);
      border: 1px solid rgba(244, 63, 94, 0.35);
      color: var(--accent-soft);
      font-size: 0.78rem;
      padding: 8px 12px;
      border-radius: 10px;
      text-align: center;
      margin-bottom: 16px;
    }
    .controls { display: flex; gap: 8px; margin-bottom: 16px; flex-wrap: wrap; }
    input[type="search"] {
      flex: 1;
      min-width: 180px;
      padding: 10px 14px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--text);
      font-size: 0.95rem;
    }
    .tabs { display: flex; gap: 6px; }
    .tab {
      padding: 10px 12px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--muted);
      cursor: pointer;
      font-size: 0.85rem;
      font-weight: 600;
    }
    .tab.active { background: var(--accent); color: #fff; border-color: var(--accent); }
    .grid { display: grid; gap: 12px; }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 14px 16px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
    }
    .meta { display: flex; flex-direction: column; gap: 4px; }
    .badge-row { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
    .badge {
      font-size: 0.7rem;
      font-weight: 700;
      padding: 2px 8px;
      border-radius: 999px;
      background: #334155;
      color: #e2e8f0;
    }
    .badge.look { background: rgba(244, 63, 94, 0.22); color: var(--accent-soft); }
    .badge.drop { background: rgba(16, 185, 129, 0.2); color: #6ee7b7; }
    .title { font-size: 0.98rem; font-weight: 600; }
    .sub { font-size: 0.82rem; color: var(--muted); }
    .price { font-weight: 700; color: #f8fafc; }
    .strike { text-decoration: line-through; color: var(--muted); font-size: 0.78rem; margin-left: 4px; }
    .btn {
      background: var(--accent);
      color: #fff;
      text-decoration: none;
      padding: 10px 14px;
      border-radius: 10px;
      font-weight: 700;
      font-size: 0.85rem;
      white-space: nowrap;
    }
    .empty { text-align: center; color: var(--muted); padding: 28px 0; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>My.Glam.Hub</h1>
      <p>Search any #LOOK code to grab the exact outfit links</p>
    </header>
    <div class="disclosure">
      Disclosure: Links below are affiliate links (#ad / #affiliate). We may earn a small commission at no extra cost to you.
    </div>
    <div class="controls">
      <input id="search" type="search" placeholder="Search #LOOK01, kurti, shirt, Myntra..." />
      <div class="tabs">
        <button class="tab active" data-pipe="ALL">All</button>
        <button class="tab" data-pipe="INDIA">India</button>
        <button class="tab" data-pipe="INTL">Global</button>
      </div>
    </div>
    <div id="list" class="grid"></div>
  </div>
  <script>
    const PRODUCTS = __PRODUCTS_JSON__;
    let activePipe = "ALL";
    const listEl = document.getElementById("list");
    const searchEl = document.getElementById("search");

    function render() {
      const q = (searchEl.value || "").trim().toLowerCase();
      const filtered = PRODUCTS.filter(p => {
        if (activePipe !== "ALL" && p.pipeline !== activePipe) return false;
        if (!q) return true;
        return [p.look_code, p.product_name, p.category, p.platform_store, p.video_title]
          .join(" ").toLowerCase().includes(q);
      });
      if (!filtered.length) {
        listEl.innerHTML = '<div class="empty">No matching outfits found. Try another #LOOK code.</div>';
        return;
      }
      listEl.innerHTML = filtered.map(p => {
        const currency = p.pipeline === "INDIA" ? "₹" : "$";
        const dropBadge = p.price_drop_alert && p.price_drop_alert.startsWith("DROP")
          ? `<span class="badge drop">${p.price_drop_alert}</span>` : "";
        const strike = p.price_original > p.price_current
          ? `<span class="strike">${currency}${p.price_original}</span>` : "";
        return `
          <div class="card">
            <div class="meta">
              <div class="badge-row">
                <span class="badge look">${p.look_code}</span>
                <span class="badge">${p.platform_store}</span>
                <span class="badge">${p.category}</span>
                ${dropBadge}
              </div>
              <div class="title">${p.product_name}</div>
              <div class="sub"><span class="price">${currency}${p.price_current}</span>${strike}</div>
            </div>
            <a class="btn" href="${p.affiliate_link}" target="_blank" rel="noopener noreferrer sponsored">Shop</a>
          </div>`;
      }).join("");
    }

    document.querySelectorAll(".tab").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        activePipe = btn.dataset.pipe;
        render();
      });
    });
    searchEl.addEventListener("input", render);
    render();
  </script>
</body>
</html>
"""


def generate_link_bio(
    excel_path: Path = DEFAULT_EXCEL_PATH,
    docs_dir: Path = DEFAULT_DOCS_DIR,
    include_pending: bool = False,
) -> Path:
    """Build static GitHub Pages files (`docs/index.html` & `docs/products.json`)."""
    tracker = ExcelTracker(excel_path)
    rows = tracker.read_all()
    docs_dir = Path(docs_dir)
    docs_dir.mkdir(parents=True, exist_ok=True)

    public_items: list[dict] = []
    for r in rows:
        if str(r.get("Stock_Status", "IN_STOCK")).upper() == "OUT_OF_STOCK":
            continue
        approval = str(r.get("Approval_Status", "")).upper()
        if not include_pending and approval == "REJECTED":
            continue
        link = str(r.get("Affiliate_Link", "")).strip()
        if not link:
            continue
        public_items.append(
            {
                "video_id": str(r.get("Video_ID", "")),
                "pipeline": str(r.get("Pipeline", "INDIA")).upper(),
                "look_code": str(r.get("Look_Code", "")),
                "video_title": str(r.get("Video_Title", "")),
                "product_name": str(r.get("Product_Name", "")),
                "category": str(r.get("Category", "")),
                "platform_store": str(r.get("Platform_Store", "")),
                "price_original": float(r.get("Price_Original") or 0),
                "price_current": float(r.get("Price_Current") or 0),
                "price_drop_alert": str(r.get("Price_Drop_Alert", "NO")),
                "affiliate_link": link,
            }
        )

    json_path = docs_dir / "products.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(public_items, f, indent=2)

    html = HTML_TEMPLATE.replace("__PRODUCTS_JSON__", json.dumps(public_items))
    html_path = docs_dir / "index.html"
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)

    return html_path
