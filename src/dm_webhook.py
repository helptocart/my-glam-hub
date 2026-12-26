"""Phase 5 — Self-Hosted Instagram Comment-to-DM Webhook (100% Free).

Listens for Meta Graph API Instagram comment webhooks, checks each comment
against `SmartDMGuard` (keywords like "link", "lnk", "pp", "price", "cost",
spam filter, hourly rate limit), looks up ALL unique per-product affiliate
links for that Reel via `data/post_map.json`, then:
  1) Sends a private DM with every exact product link + `#affiliate / #ad` note.
  2) Posts a short public comment reply ("Sent to your DM!").
  3) Increments `DM_Sent` in your tracker so Dashboard stats stay live.

Run locally or on any free host (Render / Railway / Cloudflare Tunnel):
    python3 -m src.dm_webhook --port 8080
    python3 -m src.dm_webhook --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.excel_tracker import DEFAULT_EXCEL_PATH, ExcelTracker
from src.guards import SmartDMGuard, load_settings
from src.instagram_publisher import POST_MAP_PATH, _default_graph_request, load_post_map
from src.intake_and_checker import _save_tracker_rows
from src.security import MAX_JSON_BODY_BYTES, SlidingWindowRateLimiter, redact_secrets_in_text
from src.usage_meter import UsageLimitExceeded, UsageMeter
from telegram_bot import load_env_file


def verify_meta_signature(
    raw_body: bytes,
    signature_header: str,
    app_secret: str,
    require_secret: bool = False,
) -> bool:
    """Validate Meta's X-Hub-Signature-256 HMAC header."""
    if not app_secret:
        return not require_secret
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        app_secret.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def format_product_dm(rows: list[dict]) -> str:
    """Format a friendly DM containing every unique per-product affiliate link."""
    if not rows:
        return ""
    first = rows[0]
    look_code = str(first.get("Look_Code", "#LOOK")).strip()
    pipeline = str(first.get("Pipeline", "INDIA")).upper()
    currency = "₹" if pipeline == "INDIA" else "$"
    lines = [f"Hey! Here are the exact outfit links for {look_code}:", ""]
    for idx, r in enumerate(rows, 1):
        name = str(r.get("Product_Name", "Item")).strip()
        store = str(r.get("Platform_Store", "")).strip()
        price = r.get("Price_Current", "")
        link = str(r.get("Affiliate_Link", "")).strip()
        lines.append(f"{idx}. {name} ({store} — {currency}{price})")
        if link:
            lines.append(f"   {link}")
    lines.extend(["", "Disclosure: Affiliate links (#affiliate #ad). Happy shopping! ✨"])
    return "\n".join(lines)


def increment_dm_counter(video_id: str, excel_path: Path = DEFAULT_EXCEL_PATH) -> int:
    tracker = ExcelTracker(excel_path)
    rows = tracker.read_all()
    updated = 0
    for r in rows:
        if str(r.get("Video_ID", "")) == video_id:
            r["DM_Sent"] = int(float(r.get("DM_Sent") or 0)) + 1
            updated += 1
    if updated > 0:
        _save_tracker_rows(tracker, rows)
    return updated


class CommentDMProcessor:
    """Processes incoming Instagram comment webhook events safely."""

    def __init__(
        self,
        *,
        excel_path: Path = DEFAULT_EXCEL_PATH,
        post_map_path: Path = POST_MAP_PATH,
        access_token: Optional[str] = None,
        ig_user_id: Optional[str] = None,
        dry_run: bool = False,
        graph_request: Callable[[str, str, Optional[dict]], dict] = _default_graph_request,
        settings: Optional[dict] = None,
        usage_meter: Optional[UsageMeter] = None,
    ) -> None:
        load_env_file()
        self.excel_path = Path(excel_path)
        self.post_map_path = Path(post_map_path)
        self.access_token = (access_token if access_token is not None else os.getenv("META_ACCESS_TOKEN", "")).strip()
        self.ig_user_id = (ig_user_id if ig_user_id is not None else os.getenv("IG_USER_ID", "")).strip()
        self.dry_run = dry_run
        self._raw_graph = graph_request
        self._meter = usage_meter or UsageMeter()
        self.guard = SmartDMGuard(settings or load_settings())

    def _graph(self, method: str, endpoint: str, params: Optional[dict] = None) -> dict:
        self._meter.consume("meta_graph_api", 1)
        return self._raw_graph(method, endpoint, params)

    def _find_rows_for_media(self, media_id: str, comment_text: str) -> tuple[str, list[dict]]:
        tracker = ExcelTracker(self.excel_path)
        rows = tracker.read_all()
        post_map = load_post_map(self.post_map_path)
        mapped_vid = post_map.get(str(media_id), "")
        if mapped_vid:
            matched = [r for r in rows if str(r.get("Video_ID", "")) == mapped_vid]
            if matched:
                return mapped_vid, matched

        # Fallback: if viewer mentioned a #LOOK code directly in their comment
        lower = comment_text.lower()
        for r in rows:
            look = str(r.get("Look_Code", "")).strip().lower()
            if look and look in lower:
                vid = str(r.get("Video_ID", ""))
                return vid, [x for x in rows if str(x.get("Video_ID", "")) == vid]

        return "", []

    def handle_comment(
        self,
        *,
        comment_id: str,
        media_id: str,
        text: str,
        username: str = "",
    ) -> dict:
        if username and username.lower() == os.getenv("IG_USERNAME", "").strip().lower():
            return {"action": "skipped", "reason": "self_comment"}

        should_reply, reason = self.guard.should_reply(text)
        if not should_reply:
            return {"action": "skipped", "reason": reason, "comment_id": comment_id}

        video_id, rows = self._find_rows_for_media(media_id, text)
        if not rows:
            return {"action": "skipped", "reason": "no_matching_video", "comment_id": comment_id}

        try:
            self._meter.consume("dm_replies", 1)
            self._meter.consume("dm_replies_daily", 1)
        except UsageLimitExceeded as exc:
            return {"action": "stopped_by_limit", "reason": str(exc), "comment_id": comment_id}

        look_code = str(rows[0].get("Look_Code", "#LOOK"))
        dm_text = format_product_dm(rows)
        public_reply = f"Sent to your DM! Check your inbox for {look_code} links ✨"

        if not self.dry_run:
            if not self.access_token or not self.ig_user_id:
                raise ValueError("Missing META_ACCESS_TOKEN or IG_USER_ID in .env for live DM replies.")
            # 1) Private reply DM linked to the user's comment
            self._graph(
                "POST",
                f"{self.ig_user_id}/messages",
                {
                    "recipient": json.dumps({"comment_id": comment_id}),
                    "message": json.dumps({"text": dm_text}),
                    "access_token": self.access_token,
                },
            )
            # 2) Public confirmation reply under the comment
            self._graph(
                "POST",
                f"{comment_id}/replies",
                {
                    "message": public_reply,
                    "access_token": self.access_token,
                },
            )

        increment_dm_counter(video_id, excel_path=self.excel_path)
        return {
            "action": "dm_sent" if not self.dry_run else "dry_run_dm",
            "video_id": video_id,
            "look_code": look_code,
            "comment_id": comment_id,
            "dm_text": dm_text,
            "public_reply": public_reply,
        }

    def process_webhook_payload(self, payload: dict) -> list[dict]:
        results: list[dict] = []
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                if change.get("field") != "comments":
                    continue
                val = change.get("value", {})
                comment_id = str(val.get("id", "")).strip()
                media_id = str((val.get("media") or {}).get("id", "")).strip()
                text = str(val.get("text", "")).strip()
                username = str((val.get("from") or {}).get("username", "")).strip()
                if not comment_id or not text:
                    continue
                results.append(
                    self.handle_comment(
                        comment_id=comment_id,
                        media_id=media_id,
                        text=text,
                        username=username,
                    )
                )
        return results

    def poll_recent_comments(
        self,
        state_path: Path = BASE_DIR / "data" / "replied_comments.json",
    ) -> list[dict]:
        """Poll comments on mapped Instagram Reels (for 100% GitHub Actions mode)."""
        post_map = load_post_map(self.post_map_path)
        if not post_map:
            return []
        if not self.dry_run and (not self.access_token or not self.ig_user_id):
            raise ValueError("Missing META_ACCESS_TOKEN or IG_USER_ID for comment polling.")

        state_file = Path(state_path)
        seen: set[str] = set()
        if state_file.is_file():
            try:
                seen = set(json.loads(state_file.read_text(encoding="utf-8")))
            except Exception:
                seen = set()

        results: list[dict] = []
        for media_id in post_map.keys():
            resp = self._graph(
                "GET",
                f"{media_id}/comments",
                {"fields": "id,text,username", "access_token": self.access_token},
            )
            for item in resp.get("data", []):
                cmt_id = str(item.get("id", "")).strip()
                text = str(item.get("text", "")).strip()
                username = str(item.get("username", "")).strip()
                if not cmt_id or cmt_id in seen:
                    continue
                res = self.handle_comment(
                    comment_id=cmt_id,
                    media_id=media_id,
                    text=text,
                    username=username,
                )
                results.append(res)
                if res.get("action") in {"dm_sent", "dry_run_dm"} or res.get("reason") in {
                    "spam_filtered",
                    "no_keyword_match",
                    "self_comment",
                }:
                    seen.add(cmt_id)

        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(sorted(seen), indent=2), encoding="utf-8")
        return results


def create_webhook_handler(
    processor: CommentDMProcessor,
    verify_token: str = "",
    app_secret: str = "",
    require_signature: bool = False,
):
    ip_limiter = SlidingWindowRateLimiter(max_requests=60, window_seconds=60)

    class WebhookHandler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: str, content_type: str = "application/json") -> None:
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/health"):
                self._send(200, json.dumps({"ok": True, "service": "My.Glam.Hub Comment-to-DM Webhook"}))
                return
            if parsed.path != "/webhook":
                self._send(404, json.dumps({"error": "Not found"}))
                return
            qs = parse_qs(parsed.query)
            mode = (qs.get("hub.mode") or [""])[0]
            token = (qs.get("hub.verify_token") or [""])[0]
            challenge = (qs.get("hub.challenge") or [""])[0]
            if mode == "subscribe" and verify_token and token == verify_token:
                self._send(200, challenge, content_type="text/plain")
                return
            self._send(403, json.dumps({"error": "Forbidden"}))

        def do_POST(self) -> None:  # noqa: N802
            if urlparse(self.path).path != "/webhook":
                self._send(404, json.dumps({"error": "Not found"}))
                return
            client_ip = self.client_address[0] if self.client_address else "unknown"
            allowed, _ = ip_limiter.allow(client_ip)
            if not allowed:
                self._send(429, json.dumps({"ok": False, "error": "Rate limit exceeded"}))
                return
            try:
                processor._meter.consume("webhook_requests", 1)
            except UsageLimitExceeded as exc:
                self._send(429, json.dumps({"ok": False, "error": str(exc)}))
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length > MAX_JSON_BODY_BYTES:
                self._send(413, json.dumps({"ok": False, "error": "Payload too large"}))
                return
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            sig = self.headers.get("X-Hub-Signature-256", "")
            if not verify_meta_signature(raw_body, sig, app_secret, require_secret=require_signature):
                self._send(403, json.dumps({"error": "Invalid signature"}))
                return
            try:
                payload = json.loads(raw_body.decode("utf-8"))
                results = processor.process_webhook_payload(payload)
                self._send(200, json.dumps({"ok": True, "results": results}))
            except Exception as exc:
                self._send(400, json.dumps({"ok": False, "error": redact_secrets_in_text(str(exc))}))

        def log_message(self, format: str, *args) -> None:
            return

    return WebhookHandler


def main() -> None:
    load_env_file()
    default_port = int(os.getenv("PORT", os.getenv("WEBHOOK_PORT", "8080")))
    parser = argparse.ArgumentParser(description="My.Glam.Hub Instagram Comment-to-DM Webhook")
    parser.add_argument("--port", type=int, default=default_port)
    parser.add_argument("--dry-run", action="store_true", help="Log replies without calling Meta API")
    parser.add_argument("--poll-once", action="store_true", help="Poll comments once & exit (GitHub Actions mode)")
    args = parser.parse_args()

    processor = CommentDMProcessor(dry_run=args.dry_run)
    if args.poll_once:
        res = processor.poll_recent_comments()
        print(json.dumps({"ok": True, "processed": len(res), "results": res}, indent=2))
        return

    verify_token = os.getenv("META_VERIFY_TOKEN", "my_glam_hub_verify").strip()
    app_secret = os.getenv("META_APP_SECRET", "").strip()
    require_sig = os.getenv("REQUIRE_META_SIGNATURE", "false").strip().lower() in ("1", "true", "yes")
    server = ThreadingHTTPServer(
        ("0.0.0.0", args.port),
        create_webhook_handler(
            processor,
            verify_token=verify_token,
            app_secret=app_secret,
            require_signature=require_sig,
        ),
    )
    print(f"My.Glam.Hub Comment-to-DM Webhook listening on http://0.0.0.0:{args.port}/webhook (dry_run={args.dry_run})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nWebhook stopped.")


if __name__ == "__main__":
    main()
