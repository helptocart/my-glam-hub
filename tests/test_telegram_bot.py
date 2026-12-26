import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.excel_tracker import ExcelTracker
import telegram_bot


class TestTelegramBot(unittest.TestCase):
    def test_save_and_load_env_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("BRAND_NAME=My.Glam.Hub\nTELEGRAM_BOT_TOKEN=\n", encoding="utf-8")
            telegram_bot.save_env_values(
                {"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "999888"},
                env_path=env_path,
            )
            content = env_path.read_text(encoding="utf-8")
            self.assertIn("BRAND_NAME=My.Glam.Hub", content)
            self.assertIn("TELEGRAM_BOT_TOKEN=123:abc", content)
            self.assertIn("TELEGRAM_CHAT_ID=999888", content)

            with patch.dict(os.environ, {}, clear=True):
                telegram_bot.load_env_file(env_path=env_path)
                self.assertEqual(os.environ.get("TELEGRAM_BOT_TOKEN"), "123:abc")
                self.assertEqual(os.environ.get("TELEGRAM_CHAT_ID"), "999888")

    def test_group_pending_and_apply_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            excel_path = tmp_path / "tracker.csv"
            docs_dir = tmp_path / "docs"
            tracker = ExcelTracker(excel_path)

            tracker.add_product_row(
                video_id="IND-T1",
                pipeline="INDIA",
                look_code="#LOOK10",
                video_title="Kurti & Dupatta <Test>",
                tags="kurti",
                hashtags="#ethnic",
                product_name="Maroon Kurti & Set",
                category="Kurti",
                platform_store="Myntra",
                price_original=1500,
                price_current=1000,
                affiliate_link="https://example.com/k?a=1&b=2",
                product_url="https://www.myntra.com/kurti/10",
                model_id="F_18_25_01",
            )
            tracker.add_product_row(
                video_id="IND-T1",
                pipeline="INDIA",
                look_code="#LOOK10",
                video_title="Kurti & Dupatta <Test>",
                tags="dupatta",
                hashtags="#ethnic",
                product_name="Gold Dupatta",
                category="Dupatta",
                platform_store="Flipkart",
                price_original=600,
                price_current=500,
                affiliate_link="https://example.com/d",
                product_url="https://www.flipkart.com/dupatta/10",
                model_id="F_18_25_01",
            )

            grouped = telegram_bot.group_pending_videos(tracker.read_all())
            self.assertEqual(len(grouped), 1)
            self.assertEqual(len(grouped[0]["products"]), 2)

            bot = telegram_bot.TelegramApprovalBot(token="dummy:token", chat_id="12345")
            msg = bot.format_approval_message(**grouped[0])
            self.assertIn("Kurti &amp; Dupatta &lt;Test&gt;", msg)
            self.assertIn("Maroon Kurti &amp; Set", msg)
            self.assertIn("[DROP -33.33%]", msg)

            updated = telegram_bot.apply_approval_decision("IND-T1", "APPROVE", tracker=tracker, docs_dir=docs_dir)
            self.assertEqual(updated, 2)
            self.assertEqual(tracker.get_stats()["approved_videos"], 1)
            self.assertTrue((docs_dir / "index.html").exists())

    def test_send_approval_and_detect_chat_id_mocked(self):
        bot = telegram_bot.TelegramApprovalBot(token="dummy:token", chat_id="12345")
        calls = []

        def fake_post(method, data=None, file_field=None, file_path=None, timeout=35):
            calls.append((method, data))
            if method == "getUpdates":
                return {"ok": True, "result": [{"message": {"chat": {"id": 777666}}}]}
            return {"ok": True, "result": {"message_id": 1}}

        with patch.object(bot, "_post", side_effect=fake_post):
            self.assertEqual(bot.detect_chat_id(), "777666")
            bot.send_approval_request(
                video_id="IND-T2",
                look_code="#LOOK11",
                title="Test Shirt",
                pipeline="INDIA",
                platforms=["Instagram Reels"],
                products=[{"name": "Blue Shirt", "store": "Myntra", "price": "₹999", "affiliate_link": "https://x.co/1"}],
            )
            bot.edit_approval_message(1, "Original <b>caption</b>", "APPROVED ✅", is_caption=True)

        self.assertEqual(calls[0][0], "getUpdates")
        self.assertEqual(calls[1][0], "sendMessage")
        self.assertEqual(calls[2][0], "editMessageCaption")


if __name__ == "__main__":
    unittest.main()
