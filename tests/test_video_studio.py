import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.excel_tracker import ExcelTracker
from src.video_studio import (
    BASE_DIR,
    build_ffmpeg_overlay_command,
    build_ffmpeg_stitch_command,
    escape_drawtext,
    export_job_manifests,
    load_character_sheet,
    run_ffmpeg_command,
)


class TestVideoStudio(unittest.TestCase):
    def test_all_four_character_sheets_load(self):
        for model_id in ("M_18_25_01", "M_26_45_01", "F_18_25_01", "F_26_45_01"):
            sheet = load_character_sheet(model_id)
            self.assertEqual(sheet["model_id"], model_id)
            self.assertTrue(sheet["consistency_prompt"])

    def test_escape_drawtext(self):
        raw = "Myntra: 50% off 'Kurti'\nNow"
        esc = escape_drawtext(raw)
        self.assertIn("\\:", esc)
        self.assertIn("\\%", esc)
        self.assertIn("\\'", esc)
        self.assertNotIn("\n", esc)

    def test_export_job_manifests_and_ffmpeg_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            excel = tmp_path / "tracker.csv"
            jobs_dir = tmp_path / "jobs"
            tracker = ExcelTracker(excel)

            tracker.add_product_row(
                video_id="IND-P3-01",
                pipeline="INDIA",
                look_code="#LOOK21",
                video_title="Men's Linen Outfit Under Rs 2500",
                tags="mens, linen",
                hashtags="#mensfashion",
                product_name="Olive Linen Shirt",
                category="Shirt",
                platform_store="Myntra",
                price_original=1500,
                price_current=1050,
                affiliate_link="https://example.com/s1",
                product_url="https://www.myntra.com/shirts/p3-1",
                model_id="M_18_25_01",
            )
            tracker.add_product_row(
                video_id="IND-P3-01",
                pipeline="INDIA",
                look_code="#LOOK21",
                video_title="Men's Linen Outfit Under Rs 2500",
                tags="mens, chino",
                hashtags="#mensfashion",
                product_name="Beige Chino Pant",
                category="Pant",
                platform_store="Flipkart",
                price_original=1400,
                price_current=1100,
                affiliate_link="https://example.com/p1",
                product_url="https://www.flipkart.com/pants/p3-2",
                model_id="M_18_25_01",
            )

            paths = export_job_manifests(excel_path=excel, jobs_dir=jobs_dir)
            self.assertEqual(len(paths), 1)
            manifest = json.loads(paths[0].read_text(encoding="utf-8"))
            self.assertEqual(manifest["video_id"], "IND-P3-01")
            self.assertEqual(len(manifest["products"]), 2)
            self.assertEqual(len(manifest["expected_product_images"]), 6)
            self.assertIn("MYNTRA & FLIPKART", manifest["overlay"]["top_badge"])
            self.assertTrue(manifest["overlay"]["price_drop_badge"].startswith("DROP"))
            self.assertIn("360-degree turn", manifest["prompts"]["video_360_prompt"])

            # Overlay mode command
            ov_cmd = build_ffmpeg_overlay_command(
                manifest,
                input_video=tmp_path / "raw_360.mp4",
                output_video=tmp_path / "out_ov.mp4",
                music_path=tmp_path / "loop.mp3",
            )
            self.assertEqual(ov_cmd[0], "ffmpeg")
            self.assertIn("1080:1920", " ".join(ov_cmd))
            self.assertIn("DROP", " ".join(ov_cmd))
            self.assertIn("#affiliate #ad", " ".join(ov_cmd))
            self.assertIn("aac", ov_cmd)

            # Multi-frame Ken Burns stitch fallback command
            frames = [tmp_path / f"0{i}.png" for i in range(1, 6)]
            st_cmd = build_ffmpeg_stitch_command(
                manifest,
                frames=frames,
                output_video=tmp_path / "out_st.mp4",
            )
            self.assertIn("concat=n=5:v=1:a=0", " ".join(st_cmd))
            self.assertIn("zoompan", " ".join(st_cmd))
            self.assertNotIn("-loop", st_cmd)
            self.assertTrue(run_ffmpeg_command(st_cmd, dry_run=True))

            # Clear error if ffmpeg missing
            with patch("src.video_studio.shutil.which", return_value=None):
                with self.assertRaises(RuntimeError):
                    run_ffmpeg_command(st_cmd, dry_run=False)

    def test_colab_notebook_is_valid_json(self):
        nb_path = BASE_DIR / "notebooks" / "MyGlamHub_Free_TryOn_Studio.ipynb"
        self.assertTrue(nb_path.is_file())
        nb = json.loads(nb_path.read_text(encoding="utf-8"))
        self.assertEqual(nb.get("nbformat"), 4)
        self.assertGreaterEqual(len(nb.get("cells", [])), 6)
        # Ensure all code cells compile cleanly as Python (excluding IPython ! magic lines)
        all_code = []
        for idx, cell in enumerate(nb["cells"]):
            if cell["cell_type"] == "code":
                cleaned = "\n".join(
                    line for line in cell["source"] if not line.lstrip().startswith("!")
                )
                compile(cleaned, f"notebook_cell_{idx}", "exec")
                all_code.append(cleaned)
        joined = "\n".join(all_code)
        self.assertIn("hunyuanvideo-community/HunyuanVideo-1.5-Diffusers-480p_i2v_step_distilled", joined)
        self.assertIn("HunyuanVideo15ImageToVideoPipeline", joined)
        self.assertNotIn("Wan-AI", joined)
        self.assertIn("apply_group_offloading", joined)
        self.assertNotIn("enable_sequential_cpu_offload()", joined)
        self.assertNotIn("'-loop'", joined)
        self.assertNotIn("ngrok", joined.lower())
        self.assertNotIn("cloudflared", joined.lower())


if __name__ == "__main__":
    unittest.main()
