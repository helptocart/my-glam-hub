import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from src.excel_tracker import ExcelTracker
from src.intake_and_checker import (
    check_tracker_links,
    choose_model_for_category,
    detect_store_and_pipeline,
    extract_page_status_and_price,
    ingest_manual_product,
    ingest_trending_file,
    prioritize_trending_items,
)


class TestIntakeAndChecker(unittest.TestCase):
    def test_detect_store_and_model_choice(self):
        self.assertEqual(detect_store_and_pipeline("https://www.myntra.com/shirt/1"), ("Myntra", "INDIA"))
        self.assertEqual(detect_store_and_pipeline("https://www.flipkart.com/p/1"), ("Flipkart", "INDIA"))
        self.assertEqual(detect_store_and_pipeline("https://www.meesho.com/s/1"), ("Meesho", "INDIA"))
        self.assertEqual(detect_store_and_pipeline("https://www.temu.com/g/1"), ("Temu", "INTL"))
        self.assertEqual(detect_store_and_pipeline("https://www.amazon.com/dp/1"), ("Amazon US", "INTL"))

        self.assertEqual(choose_model_for_category("Saree"), "F_26_45_01")
        self.assertEqual(choose_model_for_category("Oversized T-Shirt"), "M_18_25_01")
        self.assertEqual(choose_model_for_category("Blazer"), "M_26_45_01")
        self.assertEqual(choose_model_for_category("Kurti"), "F_18_25_01")

    def test_extract_status_and_price(self):
        self.assertEqual(extract_page_status_and_price(404, ""), ("BROKEN_LINK", None))
        self.assertEqual(extract_page_status_and_price(200, "<h1>Sorry, Out of Stock</h1>"), ("OUT_OF_STOCK", None))
        html = '<meta property="product:price:amount" content="899.00" /><div>Buy Now</div>'
        self.assertEqual(extract_page_status_and_price(200, html), ("IN_STOCK", 899.0))

    def test_manual_intake_budget_guard_and_link_checker(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            excel = tmp_path / "tracker.csv"
            docs = tmp_path / "docs"
            jobs = tmp_path / "jobs"

            # Exceeding India ₹3,000 budget cap should raise clearly
            with self.assertRaises(ValueError):
                ingest_manual_product(
                    product_url="https://www.myntra.com/jacket/exp",
                    affiliate_link="https://example.com/aff/exp",
                    product_name="Expensive Coat",
                    category="Blazer",
                    price_current=4500,
                    excel_path=excel,
                    docs_dir=docs,
                    jobs_dir=jobs,
                )

            row = ingest_manual_product(
                product_url="https://www.myntra.com/kurti/ok-1",
                affiliate_link="https://example.com/aff/kurti-1",
                product_name="Cotton Kurti",
                category="Kurti",
                price_current=1400,
                price_original=1500,
                excel_path=excel,
                docs_dir=docs,
                jobs_dir=jobs,
            )
            self.assertEqual(row["Platform_Store"], "Myntra")
            self.assertEqual(row["Pipeline"], "INDIA")
            self.assertEqual(row["Look_Code"], "#LOOK01")
            self.assertEqual(row["Model_ID"], "F_18_25_01")
            self.assertTrue((jobs / f"{row['Video_ID']}.json").is_file())
            self.assertIn("Cotton Kurti", (docs / "index.html").read_text(encoding="utf-8"))

            # Mock fetcher showing a >20% price drop (1500 -> 900 = -40%)
            def fake_drop_fetch(url):
                return 200, '<meta property="product:price:amount" content="900" />'

            summary = check_tracker_links(excel_path=excel, docs_dir=docs, fetcher=fake_drop_fetch)
            self.assertEqual(summary["in_stock"], 1)
            self.assertEqual(len(summary["new_price_drops"]), 1)

            # Mock fetcher marking OUT_OF_STOCK -> hides from link-in-bio
            def fake_oos_fetch(url):
                return 200, "<div>Currently unavailable</div>"

            summary2 = check_tracker_links(excel_path=excel, docs_dir=docs, fetcher=fake_oos_fetch)
            self.assertEqual(summary2["out_of_stock"], 1)
            self.assertNotIn("Cotton Kurti", (docs / "index.html").read_text(encoding="utf-8"))

    def test_trending_import_and_festival_priority(self):
        items = [
            {"category": "T-Shirt", "price_original": 1000, "price_current": 900},
            {"category": "Party Shirt", "price_original": 1500, "price_current": 1200},
        ]
        ordered = prioritize_trending_items(items, today=date(2026, 12, 24))
        self.assertEqual(ordered[0]["category"], "Party Shirt")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            feed = tmp_path / "feed.json"
            feed.write_text(
                json.dumps(
                    [
                        {
                            "product_url": "https://www.temu.com/g/p1",
                            "affiliate_link": "https://example.com/t1",
                            "product_name": "Cozy Hoodie",
                            "category": "Sweatshirt",
                            "price_original": 30,
                            "price_current": 20,
                        }
                    ]
                ),
                encoding="utf-8",
            )
            res = ingest_trending_file(
                feed,
                excel_path=tmp_path / "tracker.csv",
                docs_dir=tmp_path / "docs",
                jobs_dir=tmp_path / "jobs",
            )
            self.assertEqual(res["added_count"], 1)
            self.assertEqual(res["added"][0]["Pipeline"], "INTL")


if __name__ == "__main__":
    unittest.main()
