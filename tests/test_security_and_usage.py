import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

from dashboard import create_handler
from src.excel_tracker import ExcelTracker
from src.intake_and_checker import check_tracker_links, ingest_trending_file
from src.security import (
    SecurityError,
    SlidingWindowRateLimiter,
    mask_secret,
    neutralize_formula,
    redact_secrets_in_text,
    safe_resolve_child,
    scan_repo_for_secrets,
    validate_file_upload,
    validate_http_url,
    validate_identifier,
    validate_safe_text,
)
from src.usage_meter import UsageLimitExceeded, UsageMeter


class TestSecurityAndUsage(unittest.TestCase):
    def test_secret_masking_redaction_and_repo_scan(self):
        self.assertEqual(mask_secret("abcdefghijkl1234"), "abcd...1234")
        leaked = "Error calling https://api.example.com?access_token=SUPERSECRET999 and ghp_" + ("a" * 36)
        redacted = redact_secrets_in_text(leaked)
        self.assertNotIn("SUPERSECRET999", redacted)
        self.assertNotIn("ghp_" + ("a" * 36), redacted)
        self.assertIn("[REDACTED", redacted)

        # Real repo scan must pass with 0 hardcoded leaks
        report = scan_repo_for_secrets()
        self.assertTrue(report["ok"], f"Unexpected security findings: {report['findings']}")
        self.assertTrue(report["env_status"]["gitignored"])

    def test_sqli_script_and_formula_injection_blocked(self):
        self.assertEqual(validate_safe_text("Men's Slim Linen Shirt", "Title"), "Men's Slim Linen Shirt")
        with self.assertRaises(SecurityError):
            validate_safe_text("shirt'; DROP TABLE users;--", "Title")
        with self.assertRaises(SecurityError):
            validate_safe_text("' OR 1=1 --", "Tags")
        with self.assertRaises(SecurityError):
            validate_safe_text("<script>alert(1)</script>", "Product_Name")
        with self.assertRaises(SecurityError):
            validate_identifier("IND-01; rm -rf /", "Video_ID")

        self.assertEqual(neutralize_formula("=CMD|' /C calc'!A0"), "'=CMD|' /C calc'!A0")
        self.assertEqual(neutralize_formula("+SUM(1,2)"), "'+SUM(1,2)")
        self.assertEqual(neutralize_formula("-25.5"), "-25.5")

    def test_url_ssrf_and_path_traversal_guards(self):
        self.assertEqual(validate_http_url("https://www.myntra.com/shirt/1"), "https://www.myntra.com/shirt/1")
        for bad in (
            "javascript:alert(1)",
            "file:///etc/passwd",
            "http://localhost:8000/api/state",
            "http://127.0.0.1/secret",
            "http://169.254.169.254/latest/meta-data/",
            "http://192.168.1.10/admin",
        ):
            with self.assertRaises(SecurityError, msg=bad):
                validate_http_url(bad, block_private=True)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with self.assertRaises(SecurityError):
                safe_resolve_child(base, "../secret.env")

    def test_file_upload_validation_and_magic_bytes(self):
        # Valid minimal JPEG header
        valid_jpg = b"\xff\xd8\xff\xe0" + b"\x00" * 32
        self.assertEqual(validate_file_upload("photo.jpg", valid_jpg, kind="image"), "photo.jpg")

        # Valid minimal PNG header
        valid_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        self.assertEqual(validate_file_upload("model.png", valid_png, kind="image"), "model.png")

        # Disguised executable renamed to .jpg must fail magic byte check
        with self.assertRaises(SecurityError):
            validate_file_upload("fake.jpg", b"MZ\x90\x00not-a-jpeg", kind="image")

        # Dangerous extension & double extension must fail
        with self.assertRaises(SecurityError):
            validate_file_upload("shell.php", b"<?php", kind="image")
        with self.assertRaises(SecurityError):
            validate_file_upload("evil.exe.png", valid_png, kind="image")
        with self.assertRaises(SecurityError):
            validate_file_upload("bad.bat", b"@echo off", kind="feed")

    def test_rate_limiter_and_usage_meter_flag_and_stop(self):
        limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=60)
        self.assertTrue(limiter.allow("ip1", now_ts=100)[0])
        self.assertTrue(limiter.allow("ip1", now_ts=110)[0])
        self.assertFalse(limiter.allow("ip1", now_ts=120)[0])
        self.assertTrue(limiter.allow("ip1", now_ts=170)[0])

        with tempfile.TemporaryDirectory() as tmp:
            meter = UsageMeter(
                usage_path=Path(tmp) / "usage.json",
                limits={"test_api": {"label": "Test API", "window": "hour", "limit": 5, "warn_pct": 80}},
            )
            now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
            self.assertEqual(meter.consume("test_api", now=now)["status"], "OK")
            meter.consume("test_api", now=now)
            meter.consume("test_api", now=now)
            warn = meter.consume("test_api", now=now)
            self.assertEqual(warn["status"], "WARNING")  # 4/5 = 80%
            stop = meter.consume("test_api", now=now)
            self.assertEqual(stop["status"], "STOPPED")  # 5/5 = 100%

            with self.assertRaises(UsageLimitExceeded):
                meter.consume("test_api", now=now)

            # Next hour resets bucket automatically
            later = datetime(2026, 12, 26, 13, 0, tzinfo=timezone.utc)
            self.assertEqual(meter.consume("test_api", now=later)["status"], "OK")

            # Manual kill-switch blocks immediately
            meter.set_manual_stop("test_api", True)
            with self.assertRaises(UsageLimitExceeded):
                meter.consume("test_api", now=later)

    def test_tracker_checker_and_dashboard_security(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            excel = tmp_path / "tracker.csv"
            docs = tmp_path / "docs"
            videos = tmp_path / "videos"
            videos.mkdir()
            usage_file = tmp_path / "usage.json"
            settings = tmp_path / "settings.json"
            settings.write_text(
                json.dumps(
                    {
                        "auto_post": False,
                        "duplicate_cooldown_days": 30,
                        "price_drop_threshold_pct": 20,
                        "pipelines": {"INDIA": {"disclosure_tags": ["#affiliate", "#ad"]}},
                        "services": {"scraper": False},
                    }
                ),
                encoding="utf-8",
            )

            tracker = ExcelTracker(excel)
            # SQLi rejected cleanly
            with self.assertRaises(SecurityError):
                tracker.add_product_row(
                    video_id="IND-S1",
                    pipeline="INDIA",
                    look_code="#LOOK1",
                    video_title="Valid; DROP TABLE products;--",
                    tags="t",
                    hashtags="#h",
                    product_name="Shirt",
                    category="Shirt",
                    platform_store="Myntra",
                    price_original=1000,
                    price_current=900,
                    affiliate_link="https://example.com/a",
                    product_url="https://www.myntra.com/s/1",
                    model_id="M_18_25_01",
                )

            # Formula injection neutralized cleanly in CSV
            tracker.add_product_row(
                video_id="IND-S2",
                pipeline="INDIA",
                look_code="#LOOK2",
                video_title="=SUM(1,2)",
                tags="safe",
                hashtags="#h",
                product_name="Cotton Shirt",
                category="Shirt",
                platform_store="Myntra",
                price_original=1000,
                price_current=900,
                affiliate_link="https://example.com/a2",
                product_url="https://www.myntra.com/s/2",
                model_id="M_18_25_01",
            )
            self.assertIn("'=SUM(1,2)", excel.read_text(encoding="utf-8"))

            # Usage limit stops link checks gracefully
            tight_meter = UsageMeter(
                usage_path=usage_file,
                limits={"link_checks": {"label": "Checks", "window": "day", "limit": 0, "warn_pct": 80}},
            )
            summary = check_tracker_links(
                excel_path=excel, docs_dir=docs, settings={"price_drop_threshold_pct": 20}, usage_meter=tight_meter
            )
            self.assertTrue(summary["stopped_by_limit"])

            # Bad feed extension rejected
            bad_feed = tmp_path / "feed.exe"
            bad_feed.write_bytes(b"MZ")
            with self.assertRaises(SecurityError):
                ingest_trending_file(bad_feed, excel_path=excel, docs_dir=docs)

            # Dashboard security headers + path traversal block + security/usage APIs
            handler = create_handler(
                excel_path=excel,
                docs_dir=docs,
                videos_dir=videos,
                settings_path=settings,
                usage_path=usage_file,
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state") as resp:
                    self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                    self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("usage", data)
                    self.assertIn("security", data)

                # Encoded traversal blocked
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/videos/..%2Fsecret.mp4")
                self.assertEqual(ctx.exception.code, 400)

                # Reset & scan endpoints work
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/security/scan",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    self.assertTrue(json.loads(resp.read().decode("utf-8"))["report"]["ok"])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
