"""Lightweight Telegram Approval Bot for My.Glam.Hub (Affybot).

Uses the free official Telegram Bot API. Automatically uses `requests` and
`python-dotenv` when installed, and falls back to Python's standard library
(`urllib.request`) so it runs anywhere with zero extra setup — ideal for an
Acer Aspire 5 (8 GB RAM).

Quick one-command setup on your laptop:
    python3 telegram_bot.py --setup

Manual commands:
    python3 telegram_bot.py --verify         # Check token via getMe
    python3 telegram_bot.py --get-chat-id    # Auto-detect your TELEGRAM_CHAT_ID
    python3 telegram_bot.py --test           # Send a test Approve/Reject card
    python3 telegram_bot.py --send-pending   # Send all PENDING videos from tracker
    python3 telegram_bot.py --listen         # Listen for Approve/Reject taps & update tracker
"""

from __future__ import annotations

import argparse
import getpass
import html
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Callable, Optional

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.excel_tracker import DEFAULT_EXCEL_PATH, ExcelTracker
from src.link_bio_generator import DEFAULT_DOCS_DIR, generate_link_bio

try:
    import requests  # type: ignore

    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False

ENV_PATH = BASE_DIR / ".env"
API_BASE = "https://api.telegram.org"


def load_env_file(env_path: Path = ENV_PATH) -> None:
    """Load KEY=VALUE pairs from `.env` without overriding existing env vars."""
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(dotenv_path=env_path, override=False)
        return
    except ImportError:
        pass

    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def save_env_values(updates: dict[str, str], env_path: Path = ENV_PATH) -> None:
    """Write or update keys in `.env` while preserving unrelated settings."""
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    elif (BASE_DIR / ".env.example").exists():
        lines = (BASE_DIR / ".env.example").read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                new_lines.append(f"{key}={remaining.pop(key)}")
                continue
        new_lines.append(line)

    for key, value in remaining.items():
        new_lines.append(f"{key}={value}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass


def _encode_multipart(data: dict[str, str], file_field: str, file_path: Path) -> tuple[bytes, str]:
    boundary = f"----MyGlamHub{uuid.uuid4().hex}"
    chunks: list[bytes] = []

    for key, value in data.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(value).encode("utf-8"))
        chunks.append(b"\r\n")

    mime_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        (
            f'Content-Disposition: form-data; name="{file_field}"; filename="{file_path.name}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8")
    )
    chunks.append(file_path.read_bytes())
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def group_pending_videos(rows: list[dict]) -> list[dict]:
    """Group PENDING tracker rows by Video_ID for one approval card per video."""
    grouped: dict[str, dict] = {}
    for r in rows:
        if str(r.get("Approval_Status", "")).upper() != "PENDING":
            continue
        vid = str(r.get("Video_ID", "")).strip()
        if not vid:
            continue
        pipeline = str(r.get("Pipeline", "INDIA")).upper()
        currency = "₹" if pipeline == "INDIA" else "$"
        if vid not in grouped:
            platforms = []
            if str(r.get("Post_IG", "SKIP")).upper() != "SKIP":
                platforms.append("Instagram Reels")
            if str(r.get("Post_YT", "SKIP")).upper() != "SKIP":
                platforms.append("YouTube Shorts")
            if str(r.get("Post_FB", "SKIP")).upper() != "SKIP":
                platforms.append("Facebook Reels")
            if str(r.get("Post_TT", "SKIP")).upper() != "SKIP":
                platforms.append("TikTok")
            grouped[vid] = {
                "video_id": vid,
                "look_code": str(r.get("Look_Code", "")),
                "title": str(r.get("Video_Title", "")),
                "pipeline": pipeline,
                "platforms": platforms or (["IG", "YT", "FB"] if pipeline == "INDIA" else ["TikTok"]),
                "products": [],
            }
        grouped[vid]["products"].append(
            {
                "name": str(r.get("Product_Name", "Item")),
                "store": str(r.get("Platform_Store", "")),
                "price": f"{currency}{r.get('Price_Current', '')}",
                "affiliate_link": str(r.get("Affiliate_Link", "")),
                "price_drop_alert": str(r.get("Price_Drop_Alert", "NO")),
            }
        )
    return list(grouped.values())


def apply_approval_decision(
    video_id: str,
    action: str,
    tracker: Optional[ExcelTracker] = None,
    docs_dir: Path = DEFAULT_DOCS_DIR,
) -> int:
    """Persist APPROVE/REJECT decision to Excel/CSV tracker and rebuild link-in-bio."""
    norm_action = action.upper()
    if norm_action == "APPROVE":
        decision = "APPROVED"
    elif norm_action == "REJECT":
        decision = "REJECTED"
    else:
        raise ValueError(f"Unsupported Telegram action: {action}")

    active_tracker = tracker or ExcelTracker(DEFAULT_EXCEL_PATH)
    updated = active_tracker.update_approval_status(video_id, decision)
    if updated > 0:
        generate_link_bio(active_tracker.excel_path, docs_dir)
    return updated


class TelegramApprovalBot:
    """Handles sending video approval cards and listening for Approve/Reject taps."""

    def __init__(self, token: Optional[str] = None, chat_id: Optional[str] = None) -> None:
        load_env_file()
        self.token = (token if token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = str(chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")).strip()
        if not self.token:
            raise ValueError(
                "TELEGRAM_BOT_TOKEN is missing. Run `python3 telegram_bot.py --setup` "
                "or set it in your .env file."
            )
        self.base_url = f"{API_BASE}/bot{self.token}"

    def _post(
        self,
        method: str,
        data: Optional[dict] = None,
        file_field: Optional[str] = None,
        file_path: Optional[Path] = None,
        timeout: int = 35,
    ) -> dict:
        url = f"{self.base_url}/{method}"
        str_data = {k: str(v) for k, v in (data or {}).items()}

        if HAS_REQUESTS:
            if file_field and file_path:
                with open(file_path, "rb") as fh:
                    resp = requests.post(url, data=str_data, files={file_field: fh}, timeout=timeout)
            else:
                resp = requests.post(url, data=str_data, timeout=timeout)
            resp.raise_for_status()
            payload = resp.json()
        else:
            if file_field and file_path:
                body, content_type = _encode_multipart(str_data, file_field, file_path)
            else:
                body = urllib.parse.urlencode(str_data).encode("utf-8")
                content_type = "application/x-www-form-urlencoded"
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": content_type},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"Telegram HTTP {exc.code} on {method}: {detail}") from exc

        if not payload.get("ok"):
            raise RuntimeError(f"Telegram API error on {method}: {payload}")
        return payload

    def get_me(self) -> dict:
        return self._post("getMe")["result"]

    def detect_chat_id(self, timeout: int = 5) -> Optional[str]:
        """Return the chat_id of the most recent user message sent to the bot."""
        updates = self._post("getUpdates", data={"timeout": timeout}, timeout=timeout + 10).get("result", [])
        for item in reversed(updates):
            msg = item.get("message") or item.get("edited_message")
            if msg and "chat" in msg and "id" in msg["chat"]:
                return str(msg["chat"]["id"])
        return None

    def send_text(self, text: str, reply_markup: Optional[dict] = None) -> dict:
        if not self.chat_id:
            raise ValueError("TELEGRAM_CHAT_ID is missing. Run --setup or --get-chat-id first.")
        data: dict = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)
        return self._post("sendMessage", data=data)

    def format_approval_message(
        self,
        video_id: str,
        look_code: str,
        title: str,
        pipeline: str,
        platforms: list[str],
        products: list[dict],
    ) -> str:
        lines = [
            "<b>My.Glam.Hub — Approval Needed</b>",
            f"<b>ID:</b> <code>{html.escape(video_id)}</code> ({html.escape(look_code)})",
            f"<b>Pipeline:</b> {html.escape(pipeline)}",
            f"<b>Platforms:</b> {html.escape(', '.join(platforms))}",
            f"<b>Title:</b> {html.escape(title)}",
            "",
            "<b>Products &amp; Affiliate Links:</b>",
        ]
        for idx, p in enumerate(products, 1):
            name = html.escape(str(p.get("name", "Item")))
            store = html.escape(str(p.get("store", "")))
            price = html.escape(str(p.get("price", "")))
            drop = str(p.get("price_drop_alert", "NO"))
            drop_tag = f" [{html.escape(drop)}]" if drop.startswith("DROP") else ""
            lines.append(f"{idx}. {name} ({store} — {price}){drop_tag}")
            link = str(p.get("affiliate_link", "")).strip()
            if link:
                safe_url = html.escape(link, quote=True)
                lines.append(f'   <a href="{safe_url}">Affiliate Link</a>')
        return "\n".join(lines)

    def send_approval_request(
        self,
        video_id: str,
        look_code: str,
        title: str,
        pipeline: str,
        platforms: list[str],
        products: list[dict],
        video_path: Optional[str] = None,
    ) -> dict:
        """Send an approval card with inline Approve / Reject buttons."""
        if not self.chat_id:
            raise ValueError("TELEGRAM_CHAT_ID is missing. Run --setup or --get-chat-id first.")
        caption = self.format_approval_message(
            video_id=video_id,
            look_code=look_code,
            title=title,
            pipeline=pipeline,
            platforms=platforms,
            products=products,
        )
        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "✅ Approve & Queue", "callback_data": f"APPROVE:{video_id}"},
                    {"text": "❌ Reject", "callback_data": f"REJECT:{video_id}"},
                ]
            ]
        }

        if video_path and os.path.isfile(video_path):
            return self._post(
                "sendVideo",
                data={
                    "chat_id": self.chat_id,
                    "caption": caption[:1024],
                    "parse_mode": "HTML",
                    "reply_markup": json.dumps(keyboard),
                },
                file_field="video",
                file_path=Path(video_path),
                timeout=90,
            )

        return self.send_text(caption, reply_markup=keyboard)

    def send_pending_approvals(self, tracker: Optional[ExcelTracker] = None) -> int:
        """Send approval cards for all currently PENDING videos in the tracker."""
        active_tracker = tracker or ExcelTracker(DEFAULT_EXCEL_PATH)
        pending_videos = group_pending_videos(active_tracker.read_all())
        for video in pending_videos:
            self.send_approval_request(**video)
        return len(pending_videos)

    def answer_callback(self, callback_query_id: str, text: str) -> None:
        self._post(
            "answerCallbackQuery",
            data={"callback_query_id": callback_query_id, "text": text, "show_alert": "false"},
        )

    def edit_approval_message(
        self,
        message_id: int,
        original_text: str,
        status_label: str,
        is_caption: bool = False,
    ) -> None:
        safe_orig = html.escape(original_text)
        updated = f"{safe_orig}\n\n<b>Status: {html.escape(status_label)}</b>"
        if is_caption:
            self._post(
                "editMessageCaption",
                data={
                    "chat_id": self.chat_id,
                    "message_id": message_id,
                    "caption": updated[:1024],
                    "parse_mode": "HTML",
                },
            )
            return
        self._post(
            "editMessageText",
            data={
                "chat_id": self.chat_id,
                "message_id": message_id,
                "text": updated,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            },
        )

    def listen_for_approvals(
        self,
        on_decision: Optional[Callable[[str, str], None]] = None,
        poll_interval: int = 2,
        tracker: Optional[ExcelTracker] = None,
        docs_dir: Path = DEFAULT_DOCS_DIR,
    ) -> None:
        """Long-poll Telegram for Approve/Reject taps from the owner chat."""
        if not self.chat_id:
            raise ValueError("TELEGRAM_CHAT_ID is missing. Run --setup or --get-chat-id first.")
        active_tracker = tracker or ExcelTracker(DEFAULT_EXCEL_PATH)
        offset: Optional[int] = None
        print(f"Listening for approvals from chat_id={self.chat_id}... (Ctrl+C to stop)")

        while True:
            try:
                params: dict = {"timeout": 20}
                if offset is not None:
                    params["offset"] = offset
                updates = self._post("getUpdates", data=params, timeout=30).get("result", [])
                for upd in updates:
                    offset = upd["update_id"] + 1
                    cb = upd.get("callback_query")
                    if not cb:
                        continue
                    msg = cb.get("message", {})
                    sender_chat_id = str(msg.get("chat", {}).get("id", ""))
                    if sender_chat_id != self.chat_id:
                        continue  # Ignore anyone else

                    data = cb.get("data", "")
                    if ":" not in data:
                        continue
                    action, video_id = data.split(":", 1)
                    if action not in {"APPROVE", "REJECT"}:
                        continue

                    updated_rows = apply_approval_decision(
                        video_id=video_id,
                        action=action,
                        tracker=active_tracker,
                        docs_dir=docs_dir,
                    )
                    status_label = "APPROVED ✅" if action == "APPROVE" else "REJECTED ❌"
                    note = f"{video_id} → {status_label}"
                    if updated_rows:
                        note += f" ({updated_rows} rows updated)"
                    self.answer_callback(cb["id"], note)

                    msg_id = msg.get("message_id")
                    is_caption = "caption" in msg and "text" not in msg
                    orig_text = msg.get("caption", "") if is_caption else msg.get("text", "")
                    if msg_id and orig_text:
                        self.edit_approval_message(
                            msg_id,
                            orig_text,
                            f"{status_label} ({updated_rows} product row(s) synced)",
                            is_caption=is_caption,
                        )
                    print(f"[DECISION] {note}")
                    if on_decision:
                        on_decision(video_id, action)
            except KeyboardInterrupt:
                print("\nStopped Telegram approval listener.")
                break
            except Exception as exc:
                print(f"[WARN] Telegram polling error: {exc}", file=sys.stderr)
                time.sleep(poll_interval)


def run_setup_wizard() -> None:
    """Interactive one-command setup for Affybot on your laptop."""
    load_env_file()
    print("=== My.Glam.Hub Telegram Setup (Affybot) ===")

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("1) Open @BotFather in Telegram → copy the token for Affybot.")
        token = getpass.getpass("2) Paste TELEGRAM_BOT_TOKEN (hidden while typing): ").strip()
        if not token:
            print("Aborted: no token entered.")
            sys.exit(1)

    bot = TelegramApprovalBot(token=token, chat_id="")
    info = bot.get_me()
    username = info.get("username", "your_bot")
    print(f"Verified bot: @{username} (id={info.get('id')})")
    save_env_values({"TELEGRAM_BOT_TOKEN": token})
    print(f"Saved TELEGRAM_BOT_TOKEN to {ENV_PATH}")

    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not chat_id:
        print(f"\n3) Open https://t.me/{username} on your phone and tap START (send /start).")
        print("Waiting up to 90 seconds to auto-detect your TELEGRAM_CHAT_ID...")
        deadline = time.time() + 90
        while time.time() < deadline and not chat_id:
            chat_id = bot.detect_chat_id(timeout=5) or ""
            if not chat_id:
                time.sleep(1)
        if not chat_id:
            print("Timed out waiting for /start. Re-run `python3 telegram_bot.py --setup` after tapping Start.")
            sys.exit(1)

    save_env_values({"TELEGRAM_CHAT_ID": chat_id})
    bot.chat_id = chat_id
    print(f"Detected & saved TELEGRAM_CHAT_ID={chat_id}")

    sent = bot.send_pending_approvals()
    if sent > 0:
        print(f"Sent {sent} pending video approval card(s) to Telegram!")
    else:
        bot.send_approval_request(
            video_id="IND-TEST-001",
            look_code="#LOOK00",
            title="Test: Under ₹1,499 Festive Kurti Try-On",
            pipeline="INDIA",
            platforms=["Instagram Reels", "YouTube Shorts", "Facebook Reels"],
            products=[
                {
                    "name": "Sample Festive Kurti",
                    "store": "Myntra",
                    "price": "₹1,299",
                    "affiliate_link": "https://example.com/look00",
                }
            ],
        )
        print("Sent test approval card to Telegram!")

    print("\nSetup complete! Run `python3 telegram_bot.py --listen` anytime to handle Approve/Reject taps.")


def main() -> None:
    parser = argparse.ArgumentParser(description="My.Glam.Hub Telegram Approval Bot")
    parser.add_argument("--setup", action="store_true", help="Interactive setup wizard (saves .env + tests)")
    parser.add_argument("--verify", action="store_true", help="Verify bot token with getMe")
    parser.add_argument("--get-chat-id", action="store_true", help="Auto-detect your TELEGRAM_CHAT_ID")
    parser.add_argument("--test", action="store_true", help="Send a test approval card")
    parser.add_argument("--send-pending", action="store_true", help="Send all PENDING videos from tracker")
    parser.add_argument("--listen", action="store_true", help="Listen for Approve/Reject taps & sync tracker")
    args = parser.parse_args()

    if args.setup:
        run_setup_wizard()
        return

    bot = TelegramApprovalBot()

    if args.verify:
        info = bot.get_me()
        print(f"Bot verified: @{info.get('username')} (id={info.get('id')})")
        return

    if args.get_chat_id:
        cid = bot.detect_chat_id()
        if cid:
            print(f"Detected TELEGRAM_CHAT_ID={cid}")
        else:
            print("No messages found yet. Open your bot on Telegram, send /start, then re-run.")
        return

    if args.test:
        bot.send_approval_request(
            video_id="IND-TEST-001",
            look_code="#LOOK00",
            title="Test: Under ₹1,499 Festive Kurti Try-On",
            pipeline="INDIA",
            platforms=["Instagram Reels", "YouTube Shorts", "Facebook Reels"],
            products=[
                {
                    "name": "Sample Festive Kurti",
                    "store": "Myntra",
                    "price": "₹1,299",
                    "affiliate_link": "https://example.com/look00",
                }
            ],
        )
        print("Test approval card sent! Check Telegram.")
        return

    if args.send_pending:
        count = bot.send_pending_approvals()
        print(f"Sent {count} pending video approval card(s).")
        return

    if args.listen:
        bot.listen_for_approvals()
        return

    parser.print_help()


if __name__ == "__main__":
    main()
