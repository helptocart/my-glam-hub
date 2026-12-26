import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from src.excel_tracker import ExcelTracker
from src.guards import (
    SmartDMGuard,
    attach_sub_id,
    check_price_drop,
    get_upcoming_festivals,
    inject_disclosures,
    is_duplicate_product,
    normalize_product_url,
)
from src.link_bio_generator import generate_link_bio


class TestMyGlamHubCore(unittest.TestCase):
    def test_normalize_and_duplicate_guard(self):
        u1 = "https://www.myntra.com/shirts/12345/?utm_source=ig&ref=abc"
        u2 = "https://www.myntra.com/shirts/12345"
        self.assertEqual(normalize_product_url(u1), normalize_product_url(u2))

        recent_row = {"Product_URL": u1, "Created_At": datetime.now().isoformat(timespec="seconds")}
        self.assertTrue(is_duplicate_product(u2, [recent_row], cooldown_days=30))

        old_time = (datetime.now() - timedelta(days=45)).isoformat(timespec="seconds")
        old_row = {"Product_URL": u1, "Created_At": old_time}
        self.assertFalse(is_duplicate_product(u2, [old_row], cooldown_days=30))

    def test_inject_disclosures_and_sub_id(self):
        tags = inject_disclosures("#mensfashion", pipeline="INDIA")
        self.assertIn("#affiliate", tags.lower())
        self.assertIn("#ad", tags.lower())

        tracked = attach_sub_id("https://example.com/item?k=1", "IND-01", "IG", "#LOOK01")
        self.assertIn("subid=IND-01_ig_look01", tracked)
        self.assertIn("utm_source=ig", tracked)

    def test_price_drop_alert(self):
        alert, pct = check_price_drop(1000, 750, threshold_pct=20)
        self.assertTrue(alert)
        self.assertEqual(pct, 25.0)

        no_alert, pct2 = check_price_drop(1000, 900, threshold_pct=20)
        self.assertFalse(no_alert)
        self.assertEqual(pct2, 10.0)

    def test_smart_dm_guard(self):
        guard = SmartDMGuard({"dm_keywords": ["link", "lnk", "pp"], "dm_spam_terms": ["crypto"], "dm_rate_limit_per_hour": 2})
        self.assertEqual(guard.should_reply("Lnk please!", now_ts=1000.0), (True, "ok"))
        self.assertEqual(guard.should_reply("pp?", now_ts=1010.0), (True, "ok"))
        self.assertEqual(guard.should_reply("buy link", now_ts=1020.0), (False, "rate_limited"))
        self.assertEqual(guard.should_reply("earn crypto fast link", now_ts=1030.0), (False, "spam_filtered"))

    def test_festival_calendar(self):
        active = get_upcoming_festivals(today=date(2026, 12, 23))
        self.assertTrue(any("New Year" in ev["name"] for ev in active))

    def test_excel_tracker_and_link_bio(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            excel_path = tmp_path / "tracker.xlsx"
            docs_dir = tmp_path / "docs"
            tracker = ExcelTracker(excel_path)

            tracker.add_product_row(
                video_id="IND-001",
                pipeline="INDIA",
                look_code="#LOOK01",
                video_title="Budget Shirt + Pant",
                tags="shirt, pant",
                hashtags="#fashion",
                product_name="Olive Shirt",
                category="Shirt",
                platform_store="Myntra",
                price_original=1500,
                price_current=1050,
                affiliate_link="https://example.com/aff/shirt",
                product_url="https://www.myntra.com/shirts/1",
                model_id="M_18_25_01",
            )
            tracker.add_product_row(
                video_id="IND-001",
                pipeline="INDIA",
                look_code="#LOOK01",
                video_title="Budget Shirt + Pant",
                tags="shirt, pant",
                hashtags="#fashion",
                product_name="Dead OOS Pant",
                category="Pant",
                platform_store="Flipkart",
                price_original=1200,
                price_current=999,
                affiliate_link="https://example.com/aff/pant",
                product_url="https://www.flipkart.com/pants/2",
                model_id="M_18_25_01",
                stock_status="OUT_OF_STOCK",
            )

            with self.assertRaises(ValueError):
                tracker.add_product_row(
                    video_id="IND-002",
                    pipeline="INDIA",
                    look_code="#LOOK02",
                    video_title="Dup",
                    tags="shirt",
                    hashtags="#fashion",
                    product_name="Olive Shirt Again",
                    category="Shirt",
                    platform_store="Myntra",
                    price_original=1500,
                    price_current=1050,
                    affiliate_link="https://example.com/aff/shirt",
                    product_url="https://www.myntra.com/shirts/1?utm_source=ig",
                    model_id="M_18_25_01",
                )

            stats = tracker.get_stats()
            self.assertEqual(stats["total_videos"], 1)
            self.assertEqual(stats["total_products"], 2)
            self.assertEqual(stats["price_drop_alerts"], 1)
            self.assertEqual(stats["out_of_stock_items"], 1)

            updated = tracker.update_approval_status("IND-001", "APPROVED")
            self.assertEqual(updated, 2)

            html_path = generate_link_bio(excel_path, docs_dir)
            html = html_path.read_text(encoding="utf-8")
            self.assertIn("Olive Shirt", html)
            self.assertNotIn("Dead OOS Pant", html)


if __name__ == "__main__":
    unittest.main()
