"""Phase 5 — Instagram Reels Auto-Publisher (Official Free Meta Graph API).

Uses only Python's standard library (`urllib.request`) — zero raw passwords,
only official OAuth tokens stored in your local `.env` file:
    META_ACCESS_TOKEN=...
    IG_USER_ID=...
    FB_PAGE_ID=...

Safety defaults:
- Only publishes videos whose `Approval_Status` is `APPROVED` (never `PENDING`
  or `REJECTED`).
- Always injects `#affiliate` / `#ad` disclosures and `#LOOK` code in captions.
- Updates `Post_IG` in the tracker and records `ig_media_id -> Video_ID` inside
  `data/post_map.json` so the Comment-to-DM webhook sends the exact product links.

CLI usage:
    python3 -m src.instagram_publisher --check
    python3 -m src.instagram_publisher --preview IND-DEMO-001
    python3 -m src.instagram_publisher --publish IND-DEMO-001 --video-url https://.../IND-DEMO-001.mp4
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.excel_tracker import DEFAULT_EXCEL_PATH, ExcelTracker
from src.guards import inject_disclosures, load_settings
from src.intake_and_checker import _save_tracker_rows
from src.security import redact_secrets_in_text, validate_http_url
from src.usage_meter import UsageMeter
from telegram_bot import load_env_file

GRAPH_VERSION = "v21.0"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_VERSION}"
POST_MAP_PATH = BASE_DIR / "data" / "post_map.json"


def load_post_map(path: Path = POST_MAP_PATH) -> dict[str, str]:
    p = Path(path)
    if not p.is_file():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def save_post_mapping(media_id: str, video_id: str, path: Path = POST_MAP_PATH) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = load_post_map(p)
    data[str(media_id)] = str(video_id)
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def build_reel_caption(rows: list[dict], settings: Optional[dict] = None) -> str:
    """Build an Instagram Reels caption with CTA, #LOOK code, products, and disclosures."""
    if not rows:
        raise ValueError("Cannot build caption with empty product rows.")
    first = rows[0]
    pipeline = str(first.get("Pipeline", "INDIA")).upper()
    currency = "₹" if pipeline == "INDIA" else "$"
    look_code = str(first.get("Look_Code", "#LOOK")).strip()
    title = str(first.get("Video_Title", "Featured Outfit Try-On")).strip()
    raw_hashtags = " ".join(str(r.get("Hashtags", "")) for r in rows)
    safe_hashtags = inject_disclosures(raw_hashtags, pipeline=pipeline, settings=settings)

    item_lines = [
        f"• {r.get('Product_Name', 'Item')} ({r.get('Platform_Store', '')}) — {currency}{r.get('Price_Current', '')}"
        for r in rows
    ]

    caption = "\n".join(
        [
            f"{title} ({look_code})",
            "",
            *item_lines,
            "",
            f'Comment "LINK" to get every exact product link in your DM! (Or search {look_code} in bio)',
            "",
            safe_hashtags,
        ]
    )
    # Instagram caption limit is 2200 characters
    return caption[:2200]


def _default_graph_request(
    method: str,
    endpoint: str,
    params: Optional[dict] = None,
    timeout: int = 30,
) -> dict:
    url = f"{GRAPH_BASE}/{endpoint.lstrip('/')}"
    clean_params = {k: str(v) for k, v in (params or {}).items() if v is not None}

    if method.upper() == "GET":
        if clean_params:
            url = f"{url}?{urllib.parse.urlencode(clean_params)}"
        req = urllib.request.Request(url, method="GET")
    else:
        body = urllib.parse.urlencode(clean_params).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method=method.upper(),
        )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = redact_secrets_in_text(exc.read().decode("utf-8", errors="replace"))
        raise RuntimeError(f"Meta Graph API HTTP {exc.code} on {endpoint}: {detail}") from exc


class InstagramPublisher:
    """Publishes APPROVED Reels to your linked Instagram Business account."""

    def __init__(
        self,
        access_token: Optional[str] = None,
        ig_user_id: Optional[str] = None,
        graph_request: Callable[[str, str, Optional[dict]], dict] = _default_graph_request,
        usage_meter: Optional[UsageMeter] = None,
    ) -> None:
        load_env_file()
        self.access_token = (access_token if access_token is not None else os.getenv("META_ACCESS_TOKEN", "")).strip()
        self.ig_user_id = (ig_user_id if ig_user_id is not None else os.getenv("IG_USER_ID", "")).strip()
        self._raw_graph = graph_request
        self._meter = usage_meter or UsageMeter()

    def _graph(self, method: str, endpoint: str, params: Optional[dict] = None) -> dict:
        self._meter.consume("meta_graph_api", 1)
        return self._raw_graph(method, endpoint, params)

    def _require_creds(self) -> None:
        if not self.access_token or not self.ig_user_id:
            raise ValueError(
                "Missing META_ACCESS_TOKEN or IG_USER_ID in your local .env file. "
                "Add them privately (never share passwords in chat)."
            )

    def check_connection(self) -> dict:
        self._require_creds()
        return self._graph(
            "GET",
            self.ig_user_id,
            {"fields": "id,username,media_count", "access_token": self.access_token},
        )

    def wait_until_ready(self, creation_id: str, max_attempts: int = 12, delay_seconds: int = 5) -> str:
        last_status = "IN_PROGRESS"
        for _ in range(max_attempts):
            res = self._graph(
                "GET",
                creation_id,
                {"fields": "status_code", "access_token": self.access_token},
            )
            last_status = str(res.get("status_code", "IN_PROGRESS")).upper()
            if last_status == "FINISHED":
                return last_status
            if last_status in {"ERROR", "EXPIRED"}:
                raise RuntimeError(f"Instagram media container failed with status={last_status}")
            if delay_seconds > 0:
                time.sleep(delay_seconds)
        raise TimeoutError(f"Instagram media container timed out (last status={last_status})")

    def publish_reel_from_tracker(
        self,
        video_id: str,
        video_url: str,
        *,
        excel_path: Path = DEFAULT_EXCEL_PATH,
        post_map_path: Path = POST_MAP_PATH,
        share_to_feed: bool = True,
        dry_run: bool = False,
        poll_delay: int = 5,
    ) -> dict:
        video_url = validate_http_url(video_url, "video_url", block_private=True)
        tracker = ExcelTracker(excel_path)
        all_rows = tracker.read_all()
        matching = [r for r in all_rows if str(r.get("Video_ID", "")) == video_id]
        if not matching:
            raise ValueError(f"Video_ID not found in tracker: {video_id}")

        status = str(matching[0].get("Approval_Status", "")).upper()
        if status != "APPROVED":
            raise PermissionError(
                f"Blocked: {video_id} has Approval_Status={status}. "
                "Approve it in the Dashboard first before publishing!"
            )

        caption = build_reel_caption(matching, settings=load_settings())
        if dry_run:
            return {
                "dry_run": True,
                "video_id": video_id,
                "video_url": video_url,
                "caption": caption,
            }

        self._require_creds()
        self._meter.consume("ig_reels_publish", 1)
        container = self._graph(
            "POST",
            f"{self.ig_user_id}/media",
            {
                "media_type": "REELS",
                "video_url": video_url,
                "caption": caption,
                "share_to_feed": "true" if share_to_feed else "false",
                "access_token": self.access_token,
            },
        )
        creation_id = str(container.get("id", ""))
        if not creation_id:
            raise RuntimeError(f"Meta API did not return creation_id: {redact_secrets_in_text(str(container))}")

        self.wait_until_ready(creation_id, delay_seconds=poll_delay)

        published = self._graph(
            "POST",
            f"{self.ig_user_id}/media_publish",
            {"creation_id": creation_id, "access_token": self.access_token},
        )
        media_id = str(published.get("id", ""))
        if not media_id:
            raise RuntimeError(f"Meta API publish failed: {redact_secrets_in_text(str(published))}")

        save_post_mapping(media_id, video_id, path=post_map_path)
        for r in all_rows:
            if str(r.get("Video_ID", "")) == video_id:
                r["Post_IG"] = "POSTED"
        _save_tracker_rows(tracker, all_rows)

        return {
            "dry_run": False,
            "video_id": video_id,
            "ig_media_id": media_id,
            "caption": caption,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="My.Glam.Hub Instagram Reels Publisher")
    parser.add_argument("--check", action="store_true", help="Verify META_ACCESS_TOKEN & IG_USER_ID")
    parser.add_argument("--preview", metavar="VIDEO_ID", help="Preview Reels caption (no API call)")
    parser.add_argument("--publish", metavar="VIDEO_ID", help="Publish an APPROVED Reel to Instagram")
    parser.add_argument("--video-url", help="Public HTTPS URL of the rendered MP4 video")
    parser.add_argument("--dry-run", action="store_true", help="Validate without posting live")
    args = parser.parse_args()

    pub = InstagramPublisher()

    if args.check:
        print(json.dumps(pub.check_connection(), indent=2))
        return

    if args.preview:
        tracker = ExcelTracker(DEFAULT_EXCEL_PATH)
        rows = [r for r in tracker.read_all() if str(r.get("Video_ID", "")) == args.preview]
        print(build_reel_caption(rows))
        return

    if args.publish:
        if not args.video_url and not args.dry_run:
            parser.error("--video-url (public HTTPS MP4 link) is required for live publish.")
        result = pub.publish_reel_from_tracker(
            args.publish,
            video_url=args.video_url or "https://example.com/preview.mp4",
            dry_run=args.dry_run,
        )
        print(json.dumps(result, indent=2))
        return

    parser.print_help()


if __name__ == "__main__":
    main()
