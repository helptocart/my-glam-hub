import hashlib
import hmac
import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from src.dm_webhook import CommentDMProcessor, create_webhook_handler, format_product_dm, verify_meta_signature
from src.excel_tracker import ExcelTracker
from src.instagram_publisher import InstagramPublisher, build_reel_caption, load_post_map


class TestPhase5Instagram(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.excel = self.tmp / "tracker.csv"
        self.post_map = self.tmp / "post_map.json"
        self.tracker = ExcelTracker(self.excel)

        self.tracker.add_product_row(
            video_id="IND-IG-1",
            pipeline="INDIA",
            look_code="#LOOK55",
            video_title="Smart Casual Linen Outfit Under Rs 2400",
            tags="mens, linen",
            hashtags="#mensfashion",
            product_name="Olive Linen Shirt",
            category="Shirt",
            platform_store="Myntra",
            price_original=1500,
            price_current=1099,
            affiliate_link="https://example.com/aff/shirt55",
            product_url="https://www.myntra.com/shirt/55",
            model_id="M_18_25_01",
        )
        self.tracker.add_product_row(
            video_id="IND-IG-1",
            pipeline="INDIA",
            look_code="#LOOK55",
            video_title="Smart Casual Linen Outfit Under Rs 2400",
            tags="mens, chino",
            hashtags="#mensfashion",
            product_name="Beige Chino Pant",
            category="Pant",
            platform_store="Flipkart",
            price_original=1500,
            price_current=1199,
            affiliate_link="https://example.com/aff/pant55",
            product_url="https://www.flipkart.com/pant/55",
            model_id="M_18_25_01",
        )

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_caption_and_approval_safety_gate(self):
        rows = self.tracker.read_all()
        caption = build_reel_caption(rows)
        self.assertIn("#LOOK55", caption)
        self.assertIn("Olive Linen Shirt", caption)
        self.assertIn("Beige Chino Pant", caption)
        self.assertIn("#affiliate", caption.lower())
        self.assertIn("#ad", caption.lower())
        self.assertIn('Comment "LINK"', caption)

        # PENDING video MUST be blocked from publishing
        pub = InstagramPublisher(access_token="tok", ig_user_id="123")
        with self.assertRaises(PermissionError):
            pub.publish_reel_from_tracker(
                "IND-IG-1",
                video_url="https://cdn.example.com/IND-IG-1.mp4",
                excel_path=self.excel,
                post_map_path=self.post_map,
            )

    def test_mocked_publish_reel_flow(self):
        self.tracker.update_approval_status("IND-IG-1", "APPROVED")
        calls = []

        def fake_graph(method, endpoint, params=None):
            calls.append((method, endpoint, params))
            if endpoint.endswith("/media"):
                return {"id": "creation_999"}
            if endpoint == "creation_999":
                return {"status_code": "FINISHED"}
            if endpoint.endswith("/media_publish"):
                return {"id": "media_777"}
            raise AssertionError(f"Unexpected call: {method} {endpoint}")

        pub = InstagramPublisher(access_token="tok", ig_user_id="ig_123", graph_request=fake_graph)
        res = pub.publish_reel_from_tracker(
            "IND-IG-1",
            video_url="https://cdn.example.com/IND-IG-1.mp4",
            excel_path=self.excel,
            post_map_path=self.post_map,
            poll_delay=0,
        )
        self.assertEqual(res["ig_media_id"], "media_777")
        self.assertEqual(load_post_map(self.post_map)["media_777"], "IND-IG-1")
        for r in ExcelTracker(self.excel).read_all():
            self.assertEqual(r["Post_IG"], "POSTED")

    def test_webhook_verify_hmac_and_comment_dm(self):
        # Publish mapping first
        self.post_map.write_text(json.dumps({"media_777": "IND-IG-1"}), encoding="utf-8")
        dm_calls = []

        def fake_graph(method, endpoint, params=None):
            dm_calls.append((method, endpoint, params))
            return {"id": "ok"}

        processor = CommentDMProcessor(
            excel_path=self.excel,
            post_map_path=self.post_map,
            access_token="tok",
            ig_user_id="ig_123",
            dry_run=False,
            graph_request=fake_graph,
        )

        # Confirm per-product multi-link DM format
        dm_text = format_product_dm(self.tracker.read_all())
        self.assertIn("shirt55", dm_text)
        self.assertIn("pant55", dm_text)
        self.assertIn("#affiliate", dm_text)

        secret = "test_secret_123"
        handler = create_webhook_handler(processor, verify_token="verify_ok", app_secret=secret)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # 1) GET verification challenge
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/webhook?hub.mode=subscribe&hub.verify_token=verify_ok&hub.challenge=CHALLENGE99"
            ) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.read().decode("utf-8"), "CHALLENGE99")

            # 2) POST with valid HMAC signature
            payload = {
                "entry": [
                    {
                        "changes": [
                            {
                                "field": "comments",
                                "value": {
                                    "id": "cmt_1",
                                    "text": "Lnk please!",
                                    "media": {"id": "media_777"},
                                    "from": {"username": "shopper1"},
                                },
                            },
                            {
                                "field": "comments",
                                "value": {
                                    "id": "cmt_2",
                                    "text": "earn crypto fast link",
                                    "media": {"id": "media_777"},
                                    "from": {"username": "spammer"},
                                },
                            },
                        ]
                    }
                ]
            }
            raw = json.dumps(payload).encode("utf-8")
            sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()

            # Invalid signature must return 403
            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/webhook",
                data=raw,
                headers={"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=bad"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req)
            self.assertEqual(ctx.exception.code, 403)

            # Valid signature processes keyword comment & skips spam
            good_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/webhook",
                data=raw,
                headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
                method="POST",
            )
            with urllib.request.urlopen(good_req) as resp:
                self.assertEqual(resp.status, 200)
                out = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(out["results"][0]["action"], "dm_sent")
                self.assertEqual(out["results"][1]["reason"], "spam_filtered")

            # Verify both private DM and public reply were triggered + DM_Sent incremented
            self.assertEqual(len(dm_calls), 2)
            self.assertEqual(dm_calls[0][1], "ig_123/messages")
            self.assertEqual(dm_calls[1][1], "cmt_1/replies")
            self.assertEqual(ExcelTracker(self.excel).get_stats()["total_dms"], 2)  # 2 product rows in video

            # 3) GET /health works for Render.com free tier health checks
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health") as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])
        finally:
            server.shutdown()
            server.server_close()

    def test_poll_recent_comments_deduplicates(self):
        self.post_map.write_text(json.dumps({"media_777": "IND-IG-1"}), encoding="utf-8")
        state_file = self.tmp / "replied_comments.json"
        calls = []

        def fake_graph(method, endpoint, params=None):
            calls.append((method, endpoint))
            if endpoint.endswith("/comments"):
                return {
                    "data": [
                        {"id": "c_poll_1", "text": "link please", "username": "u1"},
                        {"id": "c_poll_2", "text": "nice outfit", "username": "u2"},
                    ]
                }
            return {"id": "ok"}

        processor = CommentDMProcessor(
            excel_path=self.excel,
            post_map_path=self.post_map,
            access_token="tok",
            ig_user_id="ig_123",
            dry_run=False,
            graph_request=fake_graph,
        )
        first = processor.poll_recent_comments(state_path=state_file)
        self.assertEqual(len(first), 2)
        self.assertEqual(first[0]["action"], "dm_sent")
        self.assertEqual(first[1]["reason"], "no_keyword_match")

        # Second run skips already-processed comments
        second = processor.poll_recent_comments(state_path=state_file)
        self.assertEqual(second, [])


if __name__ == "__main__":
    unittest.main()
