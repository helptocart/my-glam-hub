"""Core automation guards for My.Glam.Hub.

Includes:
- Duplicate Product Guard (cooldown window by normalized URL / product key)
- Auto-Disclosure Compliance Injector (#affiliate / #ad for ASCI India & FTC US)
- Sub-ID / Click Tracker URL builder
- Price-Drop Alert calculator (20%+ threshold)
- Smart DM Keyword Matcher + Spam Filter + Hourly Rate Limiter
- Festival & Season Calendar prioritizer
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

BASE_DIR = Path(__file__).resolve().parent.parent
SETTINGS_PATH = BASE_DIR / "config" / "settings.json"
CALENDAR_PATH = BASE_DIR / "config" / "festival_calendar.json"


def load_settings(path: Path = SETTINGS_PATH) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def normalize_product_url(url: str) -> str:
    """Strip tracking query params and fragments so duplicate checks are reliable."""
    if not url:
        return ""
    parsed = urlparse(url.strip())
    kept = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith(("utm_", "ref", "tag", "aff", "subid", "pid"))
    ]
    clean_path = parsed.path.rstrip("/")
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), clean_path, "", urlencode(sorted(kept)), ""))


def is_duplicate_product(
    product_url: str,
    existing_rows: list[dict],
    cooldown_days: int = 30,
    now: Optional[datetime] = None,
) -> bool:
    """Return True if the normalized product URL appeared within `cooldown_days`."""
    target = normalize_product_url(product_url)
    if not target:
        return False
    ref_time = now or datetime.now()
    cutoff = ref_time - timedelta(days=cooldown_days)

    for row in existing_rows:
        row_url = normalize_product_url(str(row.get("Product_URL", "")))
        if row_url != target:
            continue
        created_raw = str(row.get("Created_At", "")).strip()
        if not created_raw:
            return True
        try:
            created_dt = datetime.fromisoformat(created_raw)
        except ValueError:
            return True
        if created_dt >= cutoff:
            return True
    return False


def inject_disclosures(hashtags: str, pipeline: str = "INDIA", settings: Optional[dict] = None) -> str:
    """Ensure required #affiliate / #ad disclosures are always present in hashtags."""
    cfg = settings or load_settings()
    required = cfg.get("pipelines", {}).get(pipeline.upper(), {}).get("disclosure_tags", ["#affiliate", "#ad"])
    existing_tokens = [t.strip() for t in hashtags.replace(",", " ").split() if t.strip()]
    lower_set = {t.lower() for t in existing_tokens}
    for tag in required:
        if tag.lower() not in lower_set:
            existing_tokens.append(tag)
            lower_set.add(tag.lower())
    return " ".join(existing_tokens)


def attach_sub_id(affiliate_link: str, video_id: str, platform: str, look_code: str) -> str:
    """Append UTM / Sub-ID tracking parameters to a per-product affiliate link."""
    if not affiliate_link:
        return ""
    parsed = urlparse(affiliate_link.strip())
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    sub_id = f"{video_id}_{platform.lower()}_{look_code.lstrip('#').lower()}"
    params.setdefault("subid", sub_id)
    params.setdefault("utm_source", platform.lower())
    params.setdefault("utm_medium", "short_video")
    params.setdefault("utm_campaign", video_id.lower())
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, urlencode(params), parsed.fragment))


def check_price_drop(original_price: float, current_price: float, threshold_pct: float = 20.0) -> tuple[bool, float]:
    """Return (is_alert, drop_percentage)."""
    if original_price <= 0 or current_price <= 0 or current_price >= original_price:
        return False, 0.0
    drop_pct = round(((original_price - current_price) / original_price) * 100.0, 2)
    return drop_pct >= threshold_pct, drop_pct


class SmartDMGuard:
    """Matches link-request keywords (incl. typos), blocks spam, and rate-limits replies."""

    def __init__(self, settings: Optional[dict] = None) -> None:
        cfg = settings or load_settings()
        self.keywords = [k.lower() for k in cfg.get("dm_keywords", ["link", "lnk", "price", "pp", "cost", "buy"])]
        self.spam_terms = [s.lower() for s in cfg.get("dm_spam_terms", [])]
        self.rate_limit_per_hour = int(cfg.get("dm_rate_limit_per_hour", 30))
        self._sent_timestamps: list[float] = []

    def should_reply(self, comment_text: str, now_ts: Optional[float] = None) -> tuple[bool, str]:
        text = (comment_text or "").strip().lower()
        if not text:
            return False, "empty"

        for spam in self.spam_terms:
            if spam in text:
                return False, "spam_filtered"

        tokens = set(re.findall(r"[a-z0-9#]+", text))
        matched = any(kw in tokens or (len(kw) >= 4 and kw in text) for kw in self.keywords)
        if not matched:
            return False, "no_keyword_match"

        ts = now_ts if now_ts is not None else datetime.now().timestamp()
        window_start = ts - 3600.0
        self._sent_timestamps = [t for t in self._sent_timestamps if t >= window_start]
        if len(self._sent_timestamps) >= self.rate_limit_per_hour:
            return False, "rate_limited"

        self._sent_timestamps.append(ts)
        return True, "ok"


def get_upcoming_festivals(
    today: Optional[date] = None,
    pipeline: Optional[str] = None,
    calendar_path: Path = CALENDAR_PATH,
) -> list[dict]:
    """Return festival/season events whose lead window is active today."""
    if not calendar_path.exists():
        return []
    with open(calendar_path, "r", encoding="utf-8") as f:
        events = json.load(f).get("events", [])
    ref = today or date.today()
    active: list[dict] = []
    for ev in events:
        if pipeline and ev.get("pipeline") not in ("BOTH", pipeline.upper()):
            continue
        event_date = date(ref.year, int(ev["month"]), int(ev["day"]))
        if event_date < ref:
            event_date = date(ref.year + 1, int(ev["month"]), int(ev["day"]))
        days_away = (event_date - ref).days
        if 0 <= days_away <= int(ev.get("lead_days", 14)):
            item = dict(ev)
            item["days_away"] = days_away
            item["event_date"] = event_date.isoformat()
            active.append(item)
    return sorted(active, key=lambda x: x["days_away"])
