"""Auto-updating Excel master sheet tracker for My.Glam.Hub.

Every product featured in a video gets its own row with a UNIQUE per-product
affiliate link tied to the parent `Video_ID` and `Look_Code`.

Uses `openpyxl` (`.xlsx`) whenever installed, and falls back gracefully to
Excel-compatible UTF-8 CSV (`.csv`) when running in minimal/offline environments.
"""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Optional

try:
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font, PatternFill

    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False

from src.guards import attach_sub_id, check_price_drop, inject_disclosures, is_duplicate_product, load_settings
from src.security import neutralize_formula, validate_http_url, validate_identifier, validate_safe_text

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_EXCEL_PATH = BASE_DIR / "data" / ("my_glam_hub_tracker.xlsx" if HAS_OPENPYXL else "my_glam_hub_tracker.csv")
SHEET_NAME = "Campaign_Products"

COLUMNS = [
    "Video_ID",
    "Pipeline",
    "Look_Code",
    "Video_Title",
    "Tags",
    "Hashtags",
    "Product_Name",
    "Category",
    "Platform_Store",
    "Price_Original",
    "Price_Current",
    "Affiliate_Link",
    "Product_URL",
    "Stock_Status",
    "Model_ID",
    "Approval_Status",
    "Post_IG",
    "Post_YT",
    "Post_FB",
    "Post_TT",
    "Clicks",
    "DM_Sent",
    "Price_Drop_Alert",
    "Created_At",
]


class ExcelTracker:
    """Manages the campaign's per-product tracking sheet (.xlsx or .csv fallback)."""

    def __init__(self, excel_path: Optional[Path] = None) -> None:
        target = Path(excel_path) if excel_path is not None else DEFAULT_EXCEL_PATH
        if not HAS_OPENPYXL and target.suffix.lower() == ".xlsx":
            target = target.with_suffix(".csv")
        self.excel_path = target
        self.excel_path.parent.mkdir(parents=True, exist_ok=True)
        self._use_xlsx = HAS_OPENPYXL and self.excel_path.suffix.lower() == ".xlsx"
        if not self.excel_path.exists():
            self._init_storage()

    def _init_storage(self) -> None:
        if self._use_xlsx:
            wb = Workbook()
            ws = wb.active
            ws.title = SHEET_NAME
            ws.append(COLUMNS)
            header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
            header_font = Font(color="FFFFFF", bold=True)
            for col_idx in range(1, len(COLUMNS) + 1):
                cell = ws.cell(row=1, column=col_idx)
                cell.fill = header_fill
                cell.font = header_font
            ws.freeze_panes = "A2"
            wb.save(self.excel_path)
        else:
            with open(self.excel_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(COLUMNS)

    def read_all(self) -> list[dict]:
        if self._use_xlsx:
            wb = load_workbook(self.excel_path, data_only=True)
            ws = wb[SHEET_NAME]
            rows = list(ws.iter_rows(values_only=True))
            if len(rows) <= 1:
                return []
            headers = [str(h) for h in rows[0]]
            result: list[dict] = []
            for r in rows[1:]:
                if not any(v is not None and str(v).strip() != "" for v in r):
                    continue
                result.append({headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers))})
            return result

        with open(self.excel_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            return [row for row in reader if any(str(v or "").strip() for v in row.values())]

    def _write_all_csv(self, rows: list[dict]) -> None:
        with open(self.excel_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            writer.writeheader()
            for row in rows:
                writer.writerow({c: neutralize_formula(row.get(c, "")) for c in COLUMNS})

    def add_product_row(
        self,
        *,
        video_id: str,
        pipeline: str,
        look_code: str,
        video_title: str,
        tags: str,
        hashtags: str,
        product_name: str,
        category: str,
        platform_store: str,
        price_original: float,
        price_current: float,
        affiliate_link: str,
        product_url: str,
        model_id: str,
        stock_status: str = "IN_STOCK",
        skip_duplicate_check: bool = False,
        settings: Optional[dict] = None,
    ) -> dict:
        """Append a single per-product row with security checks, compliance tags, Sub-ID, and price-drop check."""
        video_id = validate_identifier(video_id, "Video_ID")
        look_code = validate_identifier(look_code, "Look_Code", allow_hash=True)
        model_id = validate_identifier(model_id, "Model_ID")
        pipe = pipeline.strip().upper()
        if pipe not in {"INDIA", "INTL"}:
            raise ValueError(f"Invalid pipeline: {pipeline}")
        video_title = validate_safe_text(video_title, "Video_Title", max_len=200, allow_empty=False)
        tags = validate_safe_text(tags, "Tags", max_len=400)
        hashtags = validate_safe_text(hashtags, "Hashtags", max_len=400)
        product_name = validate_safe_text(product_name, "Product_Name", max_len=200, allow_empty=False)
        category = validate_safe_text(category, "Category", max_len=80, allow_empty=False)
        platform_store = validate_safe_text(platform_store, "Platform_Store", max_len=80, allow_empty=False)
        affiliate_link = validate_http_url(affiliate_link, "Affiliate_Link")
        product_url = validate_http_url(product_url, "Product_URL")
        price_orig_val = float(price_original)
        price_cur_val = float(price_current)
        if price_orig_val < 0 or price_cur_val < 0:
            raise ValueError("Prices cannot be negative.")

        cfg = settings or load_settings()
        existing = self.read_all()
        cooldown = int(cfg.get("duplicate_cooldown_days", 30))
        if not skip_duplicate_check and is_duplicate_product(product_url, existing, cooldown_days=cooldown):
            raise ValueError(f"Duplicate product blocked (seen within {cooldown} days): {product_url}")

        auto_post = bool(cfg.get("auto_post", False))
        approval_status = "APPROVED" if auto_post else "PENDING"
        safe_hashtags = inject_disclosures(hashtags, pipeline=pipe, settings=cfg)
        tracked_link = attach_sub_id(affiliate_link, video_id=video_id, platform=pipe, look_code=look_code)
        threshold = float(cfg.get("price_drop_threshold_pct", 20.0))
        is_drop, drop_pct = check_price_drop(price_orig_val, price_cur_val, threshold)

        post_state = "QUEUED" if auto_post else "WAITING"
        row_data = {
            "Video_ID": video_id,
            "Pipeline": pipe,
            "Look_Code": look_code if look_code.startswith("#") else f"#{look_code}",
            "Video_Title": video_title,
            "Tags": tags,
            "Hashtags": safe_hashtags,
            "Product_Name": product_name,
            "Category": category,
            "Platform_Store": platform_store,
            "Price_Original": price_orig_val,
            "Price_Current": price_cur_val,
            "Affiliate_Link": tracked_link,
            "Product_URL": product_url,
            "Stock_Status": stock_status,
            "Model_ID": model_id,
            "Approval_Status": approval_status,
            "Post_IG": post_state if pipe == "INDIA" else "SKIP",
            "Post_YT": post_state if pipe == "INDIA" else "SKIP",
            "Post_FB": post_state if pipe == "INDIA" else "SKIP",
            "Post_TT": post_state if pipe == "INTL" else "SKIP",
            "Clicks": 0,
            "DM_Sent": 0,
            "Price_Drop_Alert": f"DROP -{drop_pct}%" if is_drop else "NO",
            "Created_At": datetime.now().isoformat(timespec="seconds"),
        }

        safe_row = {c: neutralize_formula(row_data[c]) for c in COLUMNS}
        if self._use_xlsx:
            wb = load_workbook(self.excel_path)
            ws = wb[SHEET_NAME]
            ws.append([safe_row[c] for c in COLUMNS])
            wb.save(self.excel_path)
        else:
            with open(self.excel_path, "a", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=COLUMNS)
                writer.writerow(safe_row)

        return row_data

    def update_approval_status(self, video_id: str, decision: str) -> int:
        """Update all product rows matching `video_id` to APPROVED or REJECTED."""
        norm = decision.upper()
        if norm not in {"APPROVED", "REJECTED", "PENDING"}:
            raise ValueError(f"Invalid approval status: {decision}")

        if self._use_xlsx:
            wb = load_workbook(self.excel_path)
            ws = wb[SHEET_NAME]
            headers = [str(c.value) for c in ws[1]]
            vid_col = headers.index("Video_ID") + 1
            app_col = headers.index("Approval_Status") + 1
            pipe_col = headers.index("Pipeline") + 1
            ig_col = headers.index("Post_IG") + 1
            yt_col = headers.index("Post_YT") + 1
            fb_col = headers.index("Post_FB") + 1
            tt_col = headers.index("Post_TT") + 1

            updated = 0
            for row_idx in range(2, ws.max_row + 1):
                if str(ws.cell(row=row_idx, column=vid_col).value) != video_id:
                    continue
                ws.cell(row=row_idx, column=app_col, value=norm)
                pipe = str(ws.cell(row=row_idx, column=pipe_col).value or "").upper()
                next_state = "QUEUED" if norm == "APPROVED" else ("HOLD" if norm == "REJECTED" else "WAITING")
                if pipe == "INDIA":
                    ws.cell(row=row_idx, column=ig_col, value=next_state)
                    ws.cell(row=row_idx, column=yt_col, value=next_state)
                    ws.cell(row=row_idx, column=fb_col, value=next_state)
                elif pipe == "INTL":
                    ws.cell(row=row_idx, column=tt_col, value=next_state)
                updated += 1
            wb.save(self.excel_path)
            return updated

        rows = self.read_all()
        updated = 0
        for r in rows:
            if str(r.get("Video_ID", "")) != video_id:
                continue
            r["Approval_Status"] = norm
            pipe = str(r.get("Pipeline", "")).upper()
            next_state = "QUEUED" if norm == "APPROVED" else ("HOLD" if norm == "REJECTED" else "WAITING")
            if pipe == "INDIA":
                r["Post_IG"] = next_state
                r["Post_YT"] = next_state
                r["Post_FB"] = next_state
            elif pipe == "INTL":
                r["Post_TT"] = next_state
            updated += 1
        self._write_all_csv(rows)
        return updated

    def get_stats(self) -> dict:
        rows = self.read_all()
        video_ids = {str(r.get("Video_ID", "")) for r in rows if r.get("Video_ID")}
        india_vids = {str(r.get("Video_ID", "")) for r in rows if str(r.get("Pipeline", "")).upper() == "INDIA"}
        intl_vids = {str(r.get("Video_ID", "")) for r in rows if str(r.get("Pipeline", "")).upper() == "INTL"}
        pending = {str(r.get("Video_ID", "")) for r in rows if str(r.get("Approval_Status", "")).upper() == "PENDING"}
        approved = {str(r.get("Video_ID", "")) for r in rows if str(r.get("Approval_Status", "")).upper() == "APPROVED"}
        price_drops = [r for r in rows if str(r.get("Price_Drop_Alert", "")).startswith("DROP")]
        oos_count = sum(1 for r in rows if str(r.get("Stock_Status", "")).upper() == "OUT_OF_STOCK")
        total_clicks = sum(int(float(r.get("Clicks") or 0)) for r in rows)
        total_dms = sum(int(float(r.get("DM_Sent") or 0)) for r in rows)
        return {
            "total_products": len(rows),
            "total_videos": len(video_ids),
            "india_videos": len(india_vids),
            "intl_videos": len(intl_vids),
            "pending_approvals": len(pending),
            "approved_videos": len(approved),
            "price_drop_alerts": len(price_drops),
            "out_of_stock_items": oos_count,
            "total_clicks": total_clicks,
            "total_dms": total_dms,
        }
