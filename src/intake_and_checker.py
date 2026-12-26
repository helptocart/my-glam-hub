"""Phase 4 — Product Intake + Daily Out-of-Stock & Price-Drop Checker.

Zero-extra-dependency (Python standard library) module designed for
non-technical users on an Acer Aspire 5:
- Auto-detects store (`Myntra`, `Flipkart`, `Amazon India`, `Meesho`,
  `Amazon US`, `Temu`, `AliExpress`) & pipeline (`INDIA` / `INTL`) from URL.
- Auto-assigns next `Video_ID`, `#LOOK` code, and best matching consistent model.
- Enforces price cap (under ₹3,000 for India) + Duplicate Guard + `#affiliate/#ad`.
- Imports trending lists from a simple CSV/JSON file (`data/trending_feed.csv`).
- Checks live URLs for **Out-of-Stock / Broken Link / 20%+ Price Drop** and
  immediately rebuilds `docs/index.html` (auto-hiding dead/OOS items).
- Rebuilds job manifests (`data/jobs/<Video_ID>.json`) automatically.

CLI usage:
    python3 -m src.intake_and_checker --check-links
    python3 -m src.intake_and_checker --import-trending data/trending_feed.csv
    python3 -m src.intake_and_checker --add-url "https://www.myntra.com/..." --aff-link "https://earnkaro.com/..." --title "Cool Shirt" --name "Cotton Shirt" --category "Shirt" --price 999
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.excel_tracker import COLUMNS, DEFAULT_EXCEL_PATH, ExcelTracker
from src.guards import check_price_drop, get_upcoming_festivals, load_settings
from src.link_bio_generator import DEFAULT_DOCS_DIR, generate_link_bio
from src.security import neutralize_formula, validate_file_upload, validate_http_url
from src.usage_meter import UsageLimitExceeded, UsageMeter
from src.video_studio import JOBS_DIR, export_job_manifests

STORE_RULES: list[tuple[str, str, str]] = [
    ("myntra.", "Myntra", "INDIA"),
    ("flipkart.", "Flipkart", "INDIA"),
    ("meesho.", "Meesho", "INDIA"),
    ("amazon.in", "Amazon India", "INDIA"),
    ("amzn.in", "Amazon India", "INDIA"),
    ("amazon.com", "Amazon US", "INTL"),
    ("amzn.to", "Amazon US", "INTL"),
    ("temu.", "Temu", "INTL"),
    ("aliexpress.", "AliExpress", "INTL"),
]

OOS_PATTERNS = (
    "currently unavailable",
    "out of stock",
    "sold out",
    "this item is no longer available",
    "product unavailable",
    "not available for purchase",
)

PRICE_META_PATTERNS = (
    re.compile(r'property=["\']product:price:amount["\'][^>]*content=["\']([0-9]+(?:\.[0-9]{1,2})?)["\']', re.I),
    re.compile(r'content=["\']([0-9]+(?:\.[0-9]{1,2})?)["\'][^>]*property=["\']product:price:amount["\']', re.I),
    re.compile(r'"price"\s*:\s*"?([0-9]+(?:\.[0-9]{1,2})?)"?', re.I),
)


def detect_store_and_pipeline(url: str) -> tuple[str, str]:
    """Infer store display name and pipeline (INDIA / INTL) from a product URL."""
    host = urlparse(url.strip()).netloc.lower()
    for needle, store, pipeline in STORE_RULES:
        if needle in host:
            return store, pipeline
    return "Other Store", "INDIA"


def choose_model_for_category(category: str, audience: str = "") -> str:
    """Pick one of the 4 locked consistent AI models based on garment category."""
    cat = (category or "").lower()
    aud = (audience or "").lower()
    if any(w in cat for w in ("saree", "anarkali", "festive suit", "midi")):
        return "F_26_45_01"
    if any(w in cat for w in ("kurti", "dress", "co-ord", "top", "skirt", "lehenga")):
        return "F_26_45_01" if "26" in aud or "women" in aud else "F_18_25_01"
    if any(w in cat for w in ("blazer", "formal", "kurta", "sherwani", "jacket", "linen")):
        return "M_26_45_01"
    if any(w in cat for w in ("t-shirt", "tee", "sweatshirt", "hoodie", "cargo", "jeans", "shirt", "pant")):
        return "M_26_45_01" if "26" in aud or "men" in aud else "M_18_25_01"
    return "F_18_25_01"


def next_ids(existing_rows: list[dict], pipeline: str) -> tuple[str, str]:
    """Generate the next unique Video_ID and #LOOK code."""
    today_tag = datetime.now().strftime("%Y%m%d")
    prefix = "IND" if pipeline.upper() == "INDIA" else "INTL"
    max_look = 0
    same_day_count = 0
    seen_vids: set[str] = set()
    for r in existing_rows:
        vid = str(r.get("Video_ID", ""))
        if vid and vid not in seen_vids:
            seen_vids.add(vid)
            if vid.startswith(f"{prefix}-{today_tag}-"):
                same_day_count += 1
        look = str(r.get("Look_Code", "")).lstrip("#")
        m = re.search(r"(\d+)$", look)
        if m:
            max_look = max(max_look, int(m.group(1)))
    video_id = f"{prefix}-{today_tag}-{same_day_count + 1:02d}"
    look_code = f"#LOOK{max_look + 1:02d}"
    return video_id, look_code


def default_fetch_page(url: str, timeout: int = 12) -> tuple[int, str]:
    """Fetch a URL using stdlib urllib. Returns (status_code, html_text)."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            ),
            "Accept-Language": "en-IN,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read(250_000).decode("utf-8", errors="replace")
            return int(status), body
    except urllib.error.HTTPError as exc:
        return int(exc.code), ""


def extract_page_status_and_price(status_code: int, body: str) -> tuple[str, Optional[float]]:
    """Inspect HTTP code & HTML text for stock status and current price."""
    if status_code in (404, 410):
        return "BROKEN_LINK", None
    if status_code >= 400 or status_code == 0:
        return "UNKNOWN", None

    lower = (body or "").lower()
    if any(phrase in lower for phrase in OOS_PATTERNS):
        return "OUT_OF_STOCK", None

    price: Optional[float] = None
    for pat in PRICE_META_PATTERNS:
        m = pat.search(body or "")
        if m:
            try:
                val = float(m.group(1))
                if val > 0:
                    price = val
                    break
            except ValueError:
                continue
    return "IN_STOCK", price


def extract_page_title(body: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", body or "", flags=re.I | re.S)
    if not m:
        return ""
    return re.sub(r"\s+", " ", html.unescape(m.group(1))).strip()[:120]


def _save_tracker_rows(tracker: ExcelTracker, rows: list[dict]) -> None:
    """Persist updated rows back to either CSV or XLSX tracker."""
    if tracker._use_xlsx:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill

        wb = Workbook()
        ws = wb.active
        ws.title = "Campaign_Products"
        ws.append(COLUMNS)
        fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
        font = Font(color="FFFFFF", bold=True)
        for idx in range(1, len(COLUMNS) + 1):
            c = ws.cell(row=1, column=idx)
            c.fill = fill
            c.font = font
        ws.freeze_panes = "A2"
        for r in rows:
            ws.append([neutralize_formula(r.get(col, "")) for col in COLUMNS])
        wb.save(tracker.excel_path)
    else:
        tracker._write_all_csv(rows)


def check_tracker_links(
    excel_path: Path = DEFAULT_EXCEL_PATH,
    docs_dir: Path = DEFAULT_DOCS_DIR,
    settings: Optional[dict] = None,
    fetcher: Callable[[str], tuple[int, str]] = default_fetch_page,
    usage_meter: Optional[UsageMeter] = None,
) -> dict:
    """Check every product URL in the tracker for stock, broken links, and 20%+ price drops."""
    cfg = settings or load_settings()
    threshold = float(cfg.get("price_drop_threshold_pct", 20.0))
    tracker = ExcelTracker(excel_path)
    rows = tracker.read_all()
    meter = usage_meter or UsageMeter()

    summary = {
        "checked": 0,
        "in_stock": 0,
        "out_of_stock": 0,
        "broken_links": 0,
        "unreachable": 0,
        "blocked_urls": 0,
        "stopped_by_limit": False,
        "new_price_drops": [],
    }

    changed = False
    for r in rows:
        url = str(r.get("Product_URL", "")).strip()
        if not url:
            continue
        try:
            url = validate_http_url(url, "Product_URL", block_private=True)
        except ValueError:
            summary["blocked_urls"] += 1
            continue
        try:
            meter.consume("link_checks", 1)
        except UsageLimitExceeded:
            summary["stopped_by_limit"] = True
            break
        summary["checked"] += 1
        try:
            code, body = fetcher(url)
        except Exception:
            summary["unreachable"] += 1
            continue

        status, detected_price = extract_page_status_and_price(code, body)
        if status == "UNKNOWN":
            summary["unreachable"] += 1
            continue

        if str(r.get("Stock_Status", "")) != status:
            r["Stock_Status"] = status
            changed = True

        if status == "IN_STOCK":
            summary["in_stock"] += 1
        elif status == "OUT_OF_STOCK":
            summary["out_of_stock"] += 1
        elif status == "BROKEN_LINK":
            summary["broken_links"] += 1

        if detected_price is not None and detected_price > 0:
            orig = float(r.get("Price_Original") or detected_price)
            old_alert = str(r.get("Price_Drop_Alert", "NO"))
            r["Price_Current"] = detected_price
            is_drop, pct = check_price_drop(orig, detected_price, threshold)
            new_alert = f"DROP -{pct}%" if is_drop else "NO"
            r["Price_Drop_Alert"] = new_alert
            changed = True
            if is_drop and not old_alert.startswith("DROP"):
                summary["new_price_drops"].append(
                    {
                        "video_id": str(r.get("Video_ID", "")),
                        "product_name": str(r.get("Product_Name", "")),
                        "old_price": orig,
                        "new_price": detected_price,
                        "alert": new_alert,
                    }
                )

    if changed:
        _save_tracker_rows(tracker, rows)
    generate_link_bio(tracker.excel_path, docs_dir)
    return summary


def ingest_manual_product(
    *,
    product_url: str,
    affiliate_link: str,
    product_name: str,
    category: str,
    price_current: float,
    price_original: Optional[float] = None,
    video_title: str = "",
    tags: str = "",
    hashtags: str = "",
    video_id: str = "",
    look_code: str = "",
    model_id: str = "",
    excel_path: Path = DEFAULT_EXCEL_PATH,
    docs_dir: Path = DEFAULT_DOCS_DIR,
    jobs_dir: Path = JOBS_DIR,
    settings: Optional[dict] = None,
    build_manifest: bool = True,
) -> dict:
    """One-step manual intake: detect store, enforce price cap & guards, save, rebuild bio & job."""
    cfg = settings or load_settings()
    store, pipeline = detect_store_and_pipeline(product_url)
    cap_inr = float(cfg.get("price_cap_inr", 3000))
    if pipeline == "INDIA" and float(price_current) > cap_inr:
        raise ValueError(
            f"Price ₹{price_current:.0f} exceeds your configured ₹{cap_inr:.0f} budget cap."
        )

    tracker = ExcelTracker(excel_path)
    existing = tracker.read_all()
    gen_vid, gen_look = next_ids(existing, pipeline)
    final_vid = video_id.strip() or gen_vid
    final_look = look_code.strip() or gen_look
    final_model = model_id.strip() or choose_model_for_category(category)
    orig = float(price_original) if price_original and float(price_original) > 0 else float(price_current)
    title = video_title.strip() or f"{product_name} Try-On ({store})"
    auto_tags = tags.strip() or f"{category.lower()}, {store.lower()} finds, budget fashion"
    auto_hashtags = hashtags.strip() or f"#{category.lower().replace(' ', '')} #{store.lower().replace(' ', '')}finds"

    row = tracker.add_product_row(
        video_id=final_vid,
        pipeline=pipeline,
        look_code=final_look,
        video_title=title,
        tags=auto_tags,
        hashtags=auto_hashtags,
        product_name=product_name,
        category=category,
        platform_store=store,
        price_original=orig,
        price_current=float(price_current),
        affiliate_link=affiliate_link,
        product_url=product_url,
        model_id=final_model,
        settings=cfg,
    )

    generate_link_bio(tracker.excel_path, docs_dir)
    if build_manifest:
        export_job_manifests(excel_path=tracker.excel_path, jobs_dir=jobs_dir, video_id=final_vid)
    return row


def prioritize_trending_items(items: list[dict], today=None) -> list[dict]:
    """Boost trending items whose category matches an active festival/season lead window."""
    active_events = get_upcoming_festivals(today=today)
    boosted_cats = {
        cat.lower()
        for ev in active_events
        for cat in ev.get("categories", [])
    }

    def score(item: dict) -> tuple[int, float]:
        cat = str(item.get("category", "")).lower()
        match = 1 if any(b in cat or cat in b for b in boosted_cats if b) else 0
        orig = float(item.get("price_original") or 0)
        cur = float(item.get("price_current") or 0)
        discount = ((orig - cur) / orig) if orig > cur > 0 else 0.0
        return (match, discount)

    return sorted(items, key=score, reverse=True)


def ingest_trending_file(
    feed_path: Path,
    excel_path: Path = DEFAULT_EXCEL_PATH,
    docs_dir: Path = DEFAULT_DOCS_DIR,
    jobs_dir: Path = JOBS_DIR,
    limit: int = 3,
    settings: Optional[dict] = None,
    usage_meter: Optional[UsageMeter] = None,
) -> dict:
    """Import top trending products from a simple CSV or JSON file into the tracker."""
    path = Path(feed_path)
    if not path.is_file():
        raise FileNotFoundError(f"Trending feed file not found: {path}")

    raw_bytes = path.read_bytes()
    validate_file_upload(path.name, raw_bytes, kind="feed")
    meter = usage_meter or UsageMeter()
    meter.consume("trending_imports", 1)

    if path.suffix.lower() == ".json":
        items = json.loads(raw_bytes.decode("utf-8"))
    else:
        with open(path, "r", encoding="utf-8", newline="") as f:
            items = list(csv.DictReader(f))

    ordered = prioritize_trending_items(items)
    added: list[dict] = []
    skipped: list[str] = []

    for item in ordered:
        if len(added) >= limit:
            break
        try:
            row = ingest_manual_product(
                product_url=str(item.get("product_url", "")).strip(),
                affiliate_link=str(item.get("affiliate_link", "")).strip(),
                product_name=str(item.get("product_name", "")).strip(),
                category=str(item.get("category", "Fashion")).strip(),
                price_current=float(item.get("price_current") or 0),
                price_original=float(item.get("price_original") or 0) or None,
                video_title=str(item.get("video_title", "")).strip(),
                tags=str(item.get("tags", "")).strip(),
                hashtags=str(item.get("hashtags", "")).strip(),
                excel_path=excel_path,
                docs_dir=docs_dir,
                jobs_dir=jobs_dir,
                settings=settings,
            )
            added.append(row)
        except Exception as exc:
            skipped.append(f"{item.get('product_name', 'item')}: {exc}")

    return {"added_count": len(added), "added": added, "skipped": skipped}


def main() -> None:
    parser = argparse.ArgumentParser(description="My.Glam.Hub Phase 4 Intake & Link Checker")
    parser.add_argument("--check-links", action="store_true", help="Check stock, broken links & 20% price drops")
    parser.add_argument("--import-trending", metavar="FILE", help="Import top trending rows from CSV/JSON")
    parser.add_argument("--limit", type=int, default=3, help="Max trending items to import per run")
    parser.add_argument("--add-url", help="Manual product URL to add")
    parser.add_argument("--aff-link", help="Unique per-product affiliate link")
    parser.add_argument("--name", help="Product name")
    parser.add_argument("--category", default="Fashion", help="Product category")
    parser.add_argument("--price", type=float, help="Current price")
    parser.add_argument("--orig-price", type=float, help="Original price (for drop alerts)")
    parser.add_argument("--title", default="", help="Optional video title")
    args = parser.parse_args()

    if args.check_links:
        print(json.dumps(check_tracker_links(), indent=2))
        return

    if args.import_trending:
        res = ingest_trending_file(Path(args.import_trending), limit=args.limit)
        print(json.dumps({"added_count": res["added_count"], "skipped": res["skipped"]}, indent=2))
        return

    if args.add_url and args.aff_link and args.name and args.price is not None:
        row = ingest_manual_product(
            product_url=args.add_url,
            affiliate_link=args.aff_link,
            product_name=args.name,
            category=args.category,
            price_current=args.price,
            price_original=args.orig_price,
            video_title=args.title,
        )
        print(json.dumps(row, indent=2))
        return

    parser.print_help()


if __name__ == "__main__":
    main()
