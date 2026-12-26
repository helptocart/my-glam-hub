import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from dashboard import build_approval_queue, create_handler
from src.excel_tracker import ExcelTracker


class TestDashboard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.excel = self.tmp / "tracker.csv"
        self.docs = self.tmp / "docs"
        self.videos = self.tmp / "videos"
        self.videos.mkdir()
        self.settings = self.tmp / "settings.json"
        self.settings.write_text(
            json.dumps(
                {
                    "auto_post": False,
                    "duplicate_cooldown_days": 30,
                    "price_drop_threshold_pct": 20,
                    "pipelines": {
                        "INDIA": {"disclosure_tags": ["#affiliate", "#ad"]},
                        "INTL": {"disclosure_tags": ["#affiliate", "#ad"]},
                    },
                    "services": {"scraper": False, "auto_poster": False},
                }
            ),
            encoding="utf-8",
        )
        (self.videos / "IND-100.mp4").write_bytes(b"fake-video-bytes")

        self.jobs = self.tmp / "jobs"
        self.trending = self.tmp / "trending.json"
        self.trending.write_text(
            json.dumps(
                [
                    {
                        "product_url": "https://www.flipkart.com/d/trend-1",
                        "affiliate_link": "https://example.com/aff/trend-1",
                        "product_name": "Trending Party Shirt",
                        "category": "Party Shirt",
                        "price_original": 1600,
                        "price_current": 1100,
                    }
                ]
            ),
            encoding="utf-8",
        )
        handler = create_handler(
            excel_path=self.excel,
            docs_dir=self.docs,
            videos_dir=self.videos,
            settings_path=self.settings,
            trending_csv=self.trending,
            jobs_dir=self.jobs,
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _get(self, path):
        with urllib.request.urlopen(f"{self.base}{path}") as resp:
            return resp.status, resp.read()

    def _post(self, path, payload):
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_dashboard_full_approval_workflow(self):
        status, html = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Approval Queue", html)

        # Add a product via dashboard API
        st, out = self._post(
            "/api/products",
            {
                "video_id": "IND-100",
                "pipeline": "INDIA",
                "look_code": "#LOOK99",
                "video_title": "Test Festive Kurti",
                "tags": "kurti, festive",
                "hashtags": "#kurti",
                "product_name": "Maroon Kurti",
                "category": "Kurti",
                "platform_store": "Myntra",
                "price_original": 1500,
                "price_current": 1000,
                "affiliate_link": "https://example.com/kurti99",
                "product_url": "https://www.myntra.com/kurti/99",
                "model_id": "F_18_25_01",
            },
        )
        self.assertEqual(st, 201)
        self.assertEqual(out["row"]["Approval_Status"], "PENDING")
        self.assertIn("#affiliate", out["row"]["Hashtags"])

        # Check state and approval queue grouping + video preview
        st, raw = self._get("/api/state")
        state = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(state["approval_queue"]), 1)
        self.assertEqual(state["approval_queue"][0]["preview_url"], "/videos/IND-100.mp4")

        # Video preview route works
        st, vbytes = self._get("/videos/IND-100.mp4")
        self.assertEqual(st, 200)
        self.assertEqual(vbytes, b"fake-video-bytes")

        # Approve via dashboard -> updates tracker + rebuilds link-in-bio
        st, dec = self._post("/api/decision", {"video_id": "IND-100", "decision": "APPROVED"})
        self.assertEqual(st, 200)
        self.assertEqual(dec["updated_rows"], 1)
        self.assertTrue((self.docs / "index.html").exists())
        self.assertIn("Maroon Kurti", (self.docs / "index.html").read_text(encoding="utf-8"))

        # Queue is now empty
        _, raw2 = self._get("/api/state")
        self.assertEqual(len(json.loads(raw2.decode("utf-8"))["approval_queue"]), 0)

        # Toggle auto_post & service
        _, ap = self._post("/api/auto-post", {"enabled": True})
        self.assertTrue(ap["auto_post"])
        _, sv = self._post("/api/service", {"name": "scraper", "running": True})
        self.assertTrue(sv["services"]["scraper"])

        # Bulk reject test
        self._post("/api/decision", {"video_id": "IND-100", "decision": "PENDING"})
        _, blk = self._post("/api/decision-bulk", {"video_ids": ["IND-100"], "decision": "REJECTED"})
        self.assertEqual(blk["updated_videos"], 1)

        # Import trending endpoint works cleanly
        st_tr, tr = self._post("/api/import-trending", {"limit": 2})
        self.assertEqual(st_tr, 200)
        self.assertEqual(tr["added_count"], 1)

        # Check links endpoint responds cleanly even offline
        st_ck, ck = self._post("/api/check-links", {})
        self.assertEqual(st_ck, 200)
        self.assertTrue(ck["ok"])
        self.assertIn("checked", ck["summary"])


if __name__ == "__main__":
    unittest.main()
