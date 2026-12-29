import json
import tempfile
import unittest
from pathlib import Path

from src.excel_tracker import ExcelTracker
from src.kaggle_renderer import KaggleRenderBridge, prepare_kaggle_bundle
from src.security import SecurityError
from src.usage_meter import UsageLimitExceeded, UsageMeter

VALID_JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
VALID_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class TestKaggleRenderer(unittest.TestCase):
    def _seed_tracker(self, tmp: Path) -> tuple[Path, Path, Path, Path]:
        excel = tmp / "tracker.csv"
        jobs = tmp / "jobs"
        refs = tmp / "refs"
        prod_root = tmp / "product_images"
        refs.mkdir()
        (refs / "M_18_25_01_front.jpg").write_bytes(VALID_JPG)
        pdir = prod_root / "IND-KAG-01"
        pdir.mkdir(parents=True)
        (pdir / "01_front.jpg").write_bytes(VALID_JPG)
        (pdir / "02_back.jpg").write_bytes(VALID_JPG)

        tracker = ExcelTracker(excel)
        tracker.add_product_row(
            video_id="IND-KAG-01",
            pipeline="INDIA",
            look_code="#LOOK77",
            video_title="Linen Shirt Try-On",
            tags="mens, linen",
            hashtags="#mensfashion",
            product_name="Olive Linen Shirt",
            category="Shirt",
            platform_store="Myntra",
            price_original=1500,
            price_current=1100,
            affiliate_link="https://example.com/aff/kag77",
            product_url="https://www.myntra.com/shirt/kag77",
            model_id="M_18_25_01",
        )
        return excel, jobs, refs, prod_root

    def test_prepare_bundle_and_security_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            excel, jobs, refs, prod_root = self._seed_tracker(tmp_path)
            stage = tmp_path / "staging"

            # Path traversal / bad ID blocked
            with self.assertRaises(SecurityError):
                prepare_kaggle_bundle("../evil", excel_path=excel, jobs_dir=jobs, refs_dir=refs, product_images_dir=prod_root, staging_root=stage)

            # Disguised executable renamed to .jpg blocked
            bad_img = prod_root / "IND-KAG-01" / "03_bad.jpg"
            bad_img.write_bytes(b"MZ\x90\x00fake")
            with self.assertRaises(SecurityError):
                prepare_kaggle_bundle("IND-KAG-01", kaggle_username="helptocart", excel_path=excel, jobs_dir=jobs, refs_dir=refs, product_images_dir=prod_root, staging_root=stage)
            bad_img.unlink()

            bundle = prepare_kaggle_bundle(
                "IND-KAG-01",
                kaggle_username="helptocart",
                excel_path=excel,
                jobs_dir=jobs,
                refs_dir=refs,
                product_images_dir=prod_root,
                staging_root=stage,
            )
            self.assertEqual(bundle["dataset_id"], "helptocart/myglamhub-job-ind-kag-01")
            self.assertEqual(len(bundle["staged_product_images"]), 2)
            self.assertTrue(Path(bundle["staged_model_ref"]).is_file())

            km = json.loads((Path(bundle["kernel_dir"]) / "kernel-metadata.json").read_text(encoding="utf-8"))
            self.assertTrue(km["enable_gpu"])
            self.assertTrue(km["is_private"])
            self.assertEqual(km["dataset_sources"], [bundle["dataset_id"]])

            # Patched notebook compiles cleanly & targets the right VIDEO_ID
            nb = json.loads((Path(bundle["kernel_dir"]) / "MyGlamHub_Free_TryOn_Studio.ipynb").read_text(encoding="utf-8"))
            joined = "\n".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")
            self.assertIn('VIDEO_ID = "IND-KAG-01"', joined)
            self.assertIn("USE_DRIVE = False", joined)

    def test_mocked_push_wait_download_and_quota(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            excel, jobs, refs, prod_root = self._seed_tracker(tmp_path)
            stage = tmp_path / "staging"
            videos = tmp_path / "videos"
            meter = UsageMeter(
                usage_path=tmp_path / "usage.json",
                limits={"kaggle_gpu_jobs": {"label": "Kaggle GPU", "window": "day", "limit": 1, "warn_pct": 80}},
            )
            calls = []
            polls = {"n": 0}

            def fake_cli(args, env):
                calls.append(args[:3])
                if args[:3] == ["kaggle", "datasets", "create"]:
                    return 0, "Dataset created"
                if args[:3] == ["kaggle", "kernels", "push"]:
                    return 0, "Kernel pushed"
                if args[:3] == ["kaggle", "kernels", "status"]:
                    polls["n"] += 1
                    return 0, ("running" if polls["n"] == 1 else "complete")
                if args[:3] == ["kaggle", "kernels", "output"]:
                    out_dir = Path(args[args.index("-p") + 1])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "IND-KAG-01.mp4").write_bytes(VALID_MP4)
                    return 0, "Downloaded"
                raise AssertionError(f"Unexpected command: {args}")

            bridge = KaggleRenderBridge(
                username="helptocart",
                api_key="super_secret_kaggle_key_1234",
                email="helptocart@gmail.com",
                usage_meter=meter,
                cli_runner=fake_cli,
                videos_dir=videos,
            )

            # Secret must be masked in check_setup
            info = bridge.check_setup()
            self.assertEqual(info["account_email"], "helptocart@gmail.com")
            self.assertNotIn("super_secret_kaggle_key_1234", info["api_key_status"])

            # Dry-run produces commands without consuming quota
            dry = bridge.push_and_wait("IND-KAG-01", excel_path=excel, jobs_dir=jobs, refs_dir=refs, product_images_dir=prod_root, staging_root=stage, dry_run=True)
            self.assertTrue(dry["dry_run"])
            self.assertEqual(len(dry["commands"]), 4)

            # Real mocked run validates MP4 & saves to data/videos/<Video_ID>.mp4
            res = bridge.push_and_wait(
                "IND-KAG-01",
                excel_path=excel,
                jobs_dir=jobs,
                refs_dir=refs,
                product_images_dir=prod_root,
                staging_root=stage,
                poll_interval=0,
            )
            self.assertTrue(res["ok"])
            self.assertTrue((videos / "IND-KAG-01.mp4").is_file())
            self.assertEqual(polls["n"], 2)

            # Second run trips daily UsageMeter circuit breaker
            with self.assertRaises(UsageLimitExceeded):
                bridge.push_and_wait("IND-KAG-01", excel_path=excel, jobs_dir=jobs, refs_dir=refs, product_images_dir=prod_root, staging_root=stage, poll_interval=0)

    def test_fake_mp4_output_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            excel, jobs, refs, prod_root = self._seed_tracker(tmp_path)
            stage = tmp_path / "staging"
            videos = tmp_path / "videos"
            meter = UsageMeter(usage_path=tmp_path / "usage.json")

            def fake_bad_cli(args, env):
                if args[:3] == ["kaggle", "kernels", "status"]:
                    return 0, "complete"
                if args[:3] == ["kaggle", "kernels", "output"]:
                    out_dir = Path(args[args.index("-p") + 1])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "IND-KAG-01.mp4").write_bytes(b"NOT_A_REAL_MP4_FILE")
                    return 0, "Downloaded"
                return 0, "OK"

            bridge = KaggleRenderBridge(
                username="helptocart",
                api_key="k1234567890",
                usage_meter=meter,
                cli_runner=fake_bad_cli,
                videos_dir=videos,
            )
            with self.assertRaises(SecurityError):
                bridge.push_and_wait("IND-KAG-01", excel_path=excel, jobs_dir=jobs, refs_dir=refs, product_images_dir=prod_root, staging_root=stage, poll_interval=0)
            self.assertFalse((videos / "IND-KAG-01.mp4").exists())

    def test_status_and_download_without_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            stage = tmp_path / "staging"
            videos = tmp_path / "videos"
            seen = []

            def fake_cli(args, env):
                seen.append(args[:3])
                if args[:3] == ["kaggle", "kernels", "status"]:
                    return 0, 'helptocart/myglamhub-render-ind-kag-01 has status "complete"'
                if args[:3] == ["kaggle", "kernels", "output"]:
                    out_dir = Path(args[args.index("-p") + 1])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "IND-KAG-01.mp4").write_bytes(VALID_MP4)
                    return 0, "Output downloaded"
                raise AssertionError(f"Unexpected call: {args}")

            bridge = KaggleRenderBridge(
                username="helptocart",
                api_key="k_secret_987654321",
                cli_runner=fake_cli,
                videos_dir=videos,
            )
            st = bridge.check_kernel_status("IND-KAG-01")
            self.assertTrue(st["ok"])
            self.assertIn("complete", st["status_output"])
            dl = bridge.download_output("IND-KAG-01", staging_root=stage)
            self.assertTrue(dl["ok"])
            self.assertTrue((videos / "IND-KAG-01.mp4").is_file())
            self.assertEqual(seen, [["kaggle", "kernels", "status"], ["kaggle", "kernels", "output"]])


if __name__ == "__main__":
    unittest.main()
