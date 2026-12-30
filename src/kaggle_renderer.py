"""Production-Ready Kaggle Free GPU Render Bridge for My.Glam.Hub.

Offloads AI virtual try-on & 9:16 vertical video rendering to Kaggle's free GPU
tier (~30 hrs/week) so your Acer Aspire 5 stays fast.

Account target: `helptocart@gmail.com` (configure `KAGGLE_USERNAME` and
`KAGGLE_KEY` privately in `.env` or `~/.kaggle/kaggle.json` — never in chat or Git).

Security & Safety built-in:
- Strict `Video_ID` validation (no path traversal / shell injection).
- Magic-byte, extension, and size validation on every staged image AND every
  downloaded `.mp4` output before it enters `data/videos/`.
- `UsageMeter` tracks `kaggle_gpu_jobs` (default 10/day, warns at 80%, stops at 100%).
- Secrets are masked in status output and redacted from every error message.
- Clean staging directory per job (`data/kaggle_staging/<Video_ID>/`) + atomic
  promotion of finished videos straight into `data/videos/<Video_ID>.mp4` for
  your Dashboard Approval Queue.

CLI usage:
    python3 -m src.kaggle_renderer --check
    python3 -m src.kaggle_renderer --stage IND-DEMO-001
    python3 -m src.kaggle_renderer --render IND-DEMO-001 --dry-run
    python3 -m src.kaggle_renderer --render IND-DEMO-001
    python3 -m src.kaggle_renderer --render-pending
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.excel_tracker import DEFAULT_EXCEL_PATH, ExcelTracker
from src.security import (
    SecurityError,
    mask_secret,
    redact_secrets_in_text,
    validate_file_upload,
    validate_identifier,
)
from src.usage_meter import UsageMeter
from src.video_studio import (
    CHARACTER_DIR,
    JOBS_DIR,
    PRODUCT_IMAGES_DIR,
    REFS_DIR,
    VIDEOS_DIR,
    export_job_manifests,
)
from telegram_bot import load_env_file

DEFAULT_KAGGLE_EMAIL = "helptocart@gmail.com"
DEFAULT_NOTEBOOK_PATH = BASE_DIR / "notebooks" / "MyGlamHub_Free_TryOn_Studio.ipynb"
DEFAULT_STAGING_DIR = BASE_DIR / "data" / "kaggle_staging"
DEFAULT_DATASET_PREFIX = "myglamhub-job"
DEFAULT_KERNEL_PREFIX = "myglamhub-render"

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", value.strip().lower()).strip("-")
    return slug[:40] or "job"


def load_kaggle_credentials(kaggle_json: Optional[Path] = None) -> tuple[str, str, str]:
    """Load Kaggle username & API key from env/.env or ~/.kaggle/kaggle.json."""
    load_env_file()
    email = os.getenv("KAGGLE_EMAIL", DEFAULT_KAGGLE_EMAIL).strip() or DEFAULT_KAGGLE_EMAIL
    username = os.getenv("KAGGLE_USERNAME", "").strip()
    key = os.getenv("KAGGLE_KEY", "").strip()
    if username and key:
        return username, key, email

    cfg_path = Path(kaggle_json) if kaggle_json else (Path.home() / ".kaggle" / "kaggle.json")
    if cfg_path.is_file():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        username = str(data.get("username", "")).strip()
        key = str(data.get("key", "")).strip()
    return username, key, email


def _find_model_portrait(model_id: str, refs_dir: Path = REFS_DIR) -> Optional[Path]:
    safe_model = validate_identifier(model_id, "Model_ID")
    for ext in IMAGE_EXTS:
        candidate = Path(refs_dir) / f"{safe_model}_front{ext}"
        if candidate.is_file():
            return candidate
    return None


def _patch_notebook_for_job(nb_path: Path, video_id: str, dataset_slug: str) -> dict:
    """Return notebook JSON pre-configured for headless Kaggle GPU execution."""
    nb = json.loads(Path(nb_path).read_text(encoding="utf-8"))
    for cell in nb.get("cells", []):
        if cell.get("cell_type") != "code":
            continue
        new_src: list[str] = []
        for line in cell.get("source", []):
            if line.startswith("VIDEO_ID = "):
                new_src.append(f"VIDEO_ID = {json.dumps(video_id)}\n")
            elif line.startswith("KAGGLE_DATASET_SLUG = "):
                new_src.append(f"KAGGLE_DATASET_SLUG = {json.dumps(dataset_slug)}\n")
            elif line.startswith("USE_DRIVE = "):
                new_src.append("USE_DRIVE = False\n")
            else:
                new_src.append(line)
        cell["source"] = new_src
    return nb


def prepare_kaggle_bundle(
    video_id: str,
    *,
    kaggle_username: str = "",
    excel_path: Path = DEFAULT_EXCEL_PATH,
    jobs_dir: Path = JOBS_DIR,
    refs_dir: Path = REFS_DIR,
    product_images_dir: Path = PRODUCT_IMAGES_DIR,
    notebook_path: Path = DEFAULT_NOTEBOOK_PATH,
    staging_root: Path = DEFAULT_STAGING_DIR,
    dataset_prefix: str = DEFAULT_DATASET_PREFIX,
    kernel_prefix: str = DEFAULT_KERNEL_PREFIX,
    character_dir: Path = CHARACTER_DIR,
    tryon_frames_dir: Optional[Path] = None,
    private: bool = True,
) -> dict:
    """Validate assets and assemble a ready-to-push Kaggle dataset + GPU kernel bundle."""
    safe_vid = validate_identifier(video_id, "Video_ID")
    manifest_path = Path(jobs_dir) / f"{safe_vid}.json"
    if not manifest_path.is_file():
        export_job_manifests(
            excel_path=excel_path,
            jobs_dir=jobs_dir,
            video_id=safe_vid,
            character_dir=character_dir,
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    owner = (kaggle_username or os.getenv("KAGGLE_USERNAME", "")).strip() or "YOUR_KAGGLE_USERNAME"
    vid_slug = _slugify(safe_vid)
    dataset_slug = f"{_slugify(dataset_prefix)}-{vid_slug}"
    kernel_slug = f"{_slugify(kernel_prefix)}-{vid_slug}"
    dataset_id = f"{owner}/{dataset_slug}"
    kernel_id = f"{owner}/{kernel_slug}"

    job_stage = Path(staging_root) / safe_vid
    dataset_dir = job_stage / "dataset"
    kernel_dir = job_stage / "kernel"
    prod_stage = dataset_dir / "product_images"
    refs_stage = dataset_dir / "refs"
    frames_stage = dataset_dir / "tryon_frames"
    output_dir = job_stage / "output"

    if job_stage.exists():
        shutil.rmtree(job_stage)
    for d in (prod_stage, refs_stage, frames_stage, kernel_dir, output_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Save manifest inside dataset root
    (dataset_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Validate & stage locked model reference portrait
    staged_ref = ""
    portrait = _find_model_portrait(manifest["model_id"], refs_dir=refs_dir)
    if portrait:
        data = portrait.read_bytes()
        safe_name = validate_file_upload(portrait.name, data, kind="image")
        dest = refs_stage / safe_name
        dest.write_bytes(data)
        staged_ref = str(dest)

    # Validate & stage up to 6 product images
    staged_products: list[str] = []
    prod_dir = Path(product_images_dir) / safe_vid
    if prod_dir.is_dir():
        candidates = sorted(
            p for p in prod_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS
        )
        for img in candidates[:6]:
            data = img.read_bytes()
            safe_name = validate_file_upload(img.name, data, kind="image")
            dest = prod_stage / safe_name
            dest.write_bytes(data)
            staged_products.append(str(dest))

    # Validate & stage up to 6 pre-generated try-on keyframes
    staged_frames: list[str] = []
    frames_root = Path(tryon_frames_dir) if tryon_frames_dir else (BASE_DIR / "data" / "tryon_frames")
    frames_dir = frames_root / safe_vid
    if frames_dir.is_dir():
        f_candidates = sorted(
            p for p in frames_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS
        )
        for img in f_candidates[:6]:
            data = img.read_bytes()
            safe_name = validate_file_upload(img.name, data, kind="image")
            dest = frames_stage / safe_name
            dest.write_bytes(data)
            staged_frames.append(str(dest))

    # Kaggle dataset-metadata.json (private by default!)
    dataset_meta = {
        "title": f"MyGlamHub Job {safe_vid}",
        "id": dataset_id,
        "licenses": [{"name": "CC0-1.0"}],
    }
    (dataset_dir / "dataset-metadata.json").write_text(
        json.dumps(dataset_meta, indent=2), encoding="utf-8"
    )

    # Patched notebook & Kaggle kernel-metadata.json (Free GPU enabled!)
    nb_data = _patch_notebook_for_job(notebook_path, safe_vid, dataset_slug)
    nb_filename = "MyGlamHub_Free_TryOn_Studio.ipynb"
    (kernel_dir / nb_filename).write_text(json.dumps(nb_data, indent=1), encoding="utf-8")

    kernel_meta = {
        "id": kernel_id,
        "title": f"MyGlamHub Render {safe_vid}",
        "code_file": nb_filename,
        "language": "python",
        "kernel_type": "notebook",
        "is_private": bool(private),
        "enable_gpu": True,
        "enable_tpu": False,
        "enable_internet": True,
        "dataset_sources": [dataset_id],
        "competition_sources": [],
        "kernel_sources": [],
        "model_sources": [],
    }
    (kernel_dir / "kernel-metadata.json").write_text(
        json.dumps(kernel_meta, indent=2), encoding="utf-8"
    )

    return {
        "video_id": safe_vid,
        "dataset_id": dataset_id,
        "dataset_slug": dataset_slug,
        "kernel_id": kernel_id,
        "kernel_slug": kernel_slug,
        "dataset_dir": str(dataset_dir),
        "kernel_dir": str(kernel_dir),
        "output_dir": str(output_dir),
        "staged_model_ref": staged_ref,
        "staged_product_images": staged_products,
        "staged_tryon_frames": staged_frames,
    }


def _default_run_cli(args: list[str], env: dict[str, str], timeout: int = 300) -> tuple[int, str]:
    proc = subprocess.run(
        args,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return proc.returncode, redact_secrets_in_text(combined.strip())


class KaggleRenderBridge:
    """Orchestrates end-to-end free GPU rendering on Kaggle."""

    def __init__(
        self,
        *,
        username: Optional[str] = None,
        api_key: Optional[str] = None,
        email: Optional[str] = None,
        usage_meter: Optional[UsageMeter] = None,
        cli_runner: Callable[[list[str], dict[str, str]], tuple[int, str]] = _default_run_cli,
        videos_dir: Path = VIDEOS_DIR,
    ) -> None:
        loaded_user, loaded_key, loaded_email = load_kaggle_credentials()
        self.username = (username if username is not None else loaded_user).strip()
        self.api_key = (api_key if api_key is not None else loaded_key).strip()
        self.email = (email if email is not None else loaded_email).strip() or DEFAULT_KAGGLE_EMAIL
        self._meter = usage_meter or UsageMeter()
        self._run = cli_runner
        self.videos_dir = Path(videos_dir)

    def _kaggle_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["KAGGLE_USERNAME"] = self.username
        env["KAGGLE_KEY"] = self.api_key
        return env

    def _require_ready(self) -> None:
        if not self.username or not self.api_key:
            raise ValueError(
                f"Kaggle credentials missing for {self.email}. "
                "Create a free API token on Kaggle (Account → Create New Token) and set "
                "KAGGLE_USERNAME and KAGGLE_KEY in your private local .env file."
            )
        if self._run is _default_run_cli and shutil.which("kaggle") is None:
            raise RuntimeError(
                "Kaggle CLI is not installed yet. Install it free with:\n"
                "  pip install kaggle"
            )

    def check_setup(self) -> dict:
        quota = next(
            (s for s in self._meter.get_snapshot()["services"] if s["service"] == "kaggle_gpu_jobs"),
            {},
        )
        return {
            "account_email": self.email,
            "username": self.username or "(not set)",
            "api_key_status": mask_secret(self.api_key),
            "credentials_ready": bool(self.username and self.api_key),
            "kaggle_cli_installed": shutil.which("kaggle") is not None,
            "daily_quota": quota,
        }

    def kernel_id_for_video(self, video_id: str, kernel_prefix: str = DEFAULT_KERNEL_PREFIX) -> str:
        safe_vid = validate_identifier(video_id, "Video_ID")
        owner = self.username or "YOUR_KAGGLE_USERNAME"
        return f"{owner}/{_slugify(kernel_prefix)}-{_slugify(safe_vid)}"

    def check_kernel_status(self, video_id: str, kernel_prefix: str = DEFAULT_KERNEL_PREFIX) -> dict:
        self._require_ready()
        safe_vid = validate_identifier(video_id, "Video_ID")
        kernel_id = self.kernel_id_for_video(safe_vid, kernel_prefix=kernel_prefix)
        code, out = self._run(["kaggle", "kernels", "status", kernel_id], self._kaggle_env())
        return {
            "ok": code == 0,
            "video_id": safe_vid,
            "kernel_id": kernel_id,
            "status_output": redact_secrets_in_text(out),
        }

    def download_output(
        self,
        video_id: str,
        *,
        staging_root: Path = DEFAULT_STAGING_DIR,
        kernel_prefix: str = DEFAULT_KERNEL_PREFIX,
    ) -> dict:
        self._require_ready()
        safe_vid = validate_identifier(video_id, "Video_ID")
        kernel_id = self.kernel_id_for_video(safe_vid, kernel_prefix=kernel_prefix)
        out_dir = Path(staging_root) / safe_vid / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        code, out = self._run(["kaggle", "kernels", "output", kernel_id, "-p", str(out_dir)], self._kaggle_env())
        if code != 0:
            raise RuntimeError(f"Kaggle output download failed: {redact_secrets_in_text(out)}")

        mp4_candidates = sorted(out_dir.rglob("*.mp4"))
        if not mp4_candidates:
            raise FileNotFoundError(
                f"No .mp4 video found in Kaggle output directory: {out_dir} (output: {redact_secrets_in_text(out)})"
            )

        exact_primary = next((p for p in mp4_candidates if p.name == f"{safe_vid}.mp4"), None)
        non_raw = [p for p in mp4_candidates if not p.name.startswith("raw_") and not p.name.startswith("shot_")]
        src_mp4 = exact_primary or (non_raw[0] if non_raw else mp4_candidates[0])

        raw_bytes = src_mp4.read_bytes()
        validate_file_upload(f"{safe_vid}.mp4", raw_bytes, kind="video")

        self.videos_dir.mkdir(parents=True, exist_ok=True)
        final_mp4 = self.videos_dir / f"{safe_vid}.mp4"
        tmp_mp4 = final_mp4.with_suffix(".mp4.tmp")
        tmp_mp4.write_bytes(raw_bytes)
        tmp_mp4.replace(final_mp4)

        extra_outputs: list[str] = []
        reel_src = next((p for p in mp4_candidates if p.name == f"{safe_vid}_reel.mp4"), None)
        if reel_src is not None:
            reel_bytes = reel_src.read_bytes()
            validate_file_upload(f"{safe_vid}_reel.mp4", reel_bytes, kind="video")
            final_reel = self.videos_dir / f"{safe_vid}_reel.mp4"
            tmp_reel = final_reel.with_suffix(".mp4.tmp")
            tmp_reel.write_bytes(reel_bytes)
            tmp_reel.replace(final_reel)
            extra_outputs.append(str(final_reel))

        report_text = ""
        report_candidates = list(out_dir.rglob("render_report.txt"))
        if report_candidates:
            report_text = redact_secrets_in_text(
                report_candidates[0].read_text(encoding="utf-8", errors="ignore").strip()
            )[:300]

        return {
            "ok": True,
            "dry_run": False,
            "video_id": safe_vid,
            "kernel_id": kernel_id,
            "output_video_path": str(final_mp4),
            "extra_outputs": extra_outputs,
            "render_report": report_text,
            "size_bytes": len(raw_bytes),
        }

    def push_and_wait(
        self,
        video_id: str,
        *,
        excel_path: Path = DEFAULT_EXCEL_PATH,
        jobs_dir: Path = JOBS_DIR,
        refs_dir: Path = REFS_DIR,
        product_images_dir: Path = PRODUCT_IMAGES_DIR,
        notebook_path: Path = DEFAULT_NOTEBOOK_PATH,
        staging_root: Path = DEFAULT_STAGING_DIR,
        dry_run: bool = False,
        poll_interval: int = 20,
        max_polls: int = 120,
    ) -> dict:
        bundle = prepare_kaggle_bundle(
            video_id,
            kaggle_username=self.username,
            excel_path=excel_path,
            jobs_dir=jobs_dir,
            refs_dir=refs_dir,
            product_images_dir=product_images_dir,
            notebook_path=notebook_path,
            staging_root=staging_root,
        )
        commands = [
            ["kaggle", "datasets", "create", "-p", bundle["dataset_dir"], "--dir-mode", "zip"],
            ["kaggle", "kernels", "push", "-p", bundle["kernel_dir"]],
            ["kaggle", "kernels", "status", bundle["kernel_id"]],
            ["kaggle", "kernels", "output", bundle["kernel_id"], "-p", bundle["output_dir"]],
        ]

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "video_id": bundle["video_id"],
                "account_email": self.email,
                "bundle": bundle,
                "commands": [" ".join(c) for c in commands],
            }

        self._require_ready()
        self._meter.consume("kaggle_gpu_jobs", 1)
        env = self._kaggle_env()

        # 1) Create private dataset (if already exists, create a new version)
        code, out = self._run(commands[0], env)
        if code != 0:
            if "already" in out.lower() or "conflict" in out.lower():
                ver_cmd = [
                    "kaggle", "datasets", "version", "-p", bundle["dataset_dir"],
                    "-m", f"Update job assets for {bundle['video_id']}",
                    "--dir-mode", "zip",
                ]
                code, out = self._run(ver_cmd, env)
            if code != 0:
                raise RuntimeError(f"Kaggle dataset upload failed: {redact_secrets_in_text(out)}")

        # 2) Push GPU kernel (runs automatically on Kaggle free T4/P100 GPU)
        code, out = self._run(commands[1], env)
        if code != 0:
            raise RuntimeError(f"Kaggle kernel push failed: {redact_secrets_in_text(out)}")

        # 3) Poll until complete
        final_status = "unknown"
        last_out = ""
        for _ in range(max_polls):
            code, out = self._run(commands[2], env)
            last_out = redact_secrets_in_text(out)
            lower = last_out.lower()
            if "complete" in lower:
                final_status = "complete"
                break
            if "error" in lower or "cancel" in lower:
                raise RuntimeError(f"Kaggle render failed ({last_out})")
            if poll_interval > 0:
                time.sleep(poll_interval)
        if final_status != "complete":
            raise TimeoutError(
                f"Kaggle render timed out for {bundle['video_id']} (last output: {last_out or final_status})"
            )

        # 4) Download rendered output & validate MP4 integrity before promoting
        return self.download_output(bundle["video_id"], staging_root=staging_root)

    def render_pending(self, *, excel_path: Path = DEFAULT_EXCEL_PATH, dry_run: bool = False) -> list[dict]:
        tracker = ExcelTracker(excel_path)
        pending_ids = sorted(
            {
                str(r.get("Video_ID", "")).strip()
                for r in tracker.read_all()
                if str(r.get("Approval_Status", "")).upper() == "PENDING" and r.get("Video_ID")
            }
        )
        results: list[dict] = []
        for vid in pending_ids:
            results.append(self.push_and_wait(vid, excel_path=excel_path, dry_run=dry_run))
        return results


def main() -> None:
    parser = argparse.ArgumentParser(description="My.Glam.Hub Kaggle Free GPU Render Bridge")
    parser.add_argument("--check", action="store_true", help="Check Kaggle credentials & daily quota")
    parser.add_argument("--stage", metavar="VIDEO_ID", help="Validate & stage a Kaggle bundle locally")
    parser.add_argument("--status", metavar="VIDEO_ID", help="Check existing Kaggle kernel status without re-running")
    parser.add_argument("--download", metavar="VIDEO_ID", help="Download finished MP4 output without re-running")
    parser.add_argument("--render", metavar="VIDEO_ID", help="Render VIDEO_ID on Kaggle free GPU")
    parser.add_argument("--render-pending", action="store_true", help="Render all PENDING videos")
    parser.add_argument("--max-polls", type=int, default=90, help="Max 20s poll checks (default 90 = 30 min)")
    parser.add_argument("--dry-run", action="store_true", help="Stage bundle & preview commands without pushing")
    args = parser.parse_args()

    bridge = KaggleRenderBridge()

    if args.check:
        print(json.dumps(bridge.check_setup(), indent=2))
        return

    if args.stage:
        bundle = prepare_kaggle_bundle(args.stage, kaggle_username=bridge.username)
        print(json.dumps(bundle, indent=2))
        return

    if args.status:
        print(json.dumps(bridge.check_kernel_status(args.status), indent=2))
        return

    if args.download:
        print(json.dumps(bridge.download_output(args.download), indent=2))
        return

    if args.render:
        res = bridge.push_and_wait(args.render, dry_run=args.dry_run, max_polls=args.max_polls)
        print(json.dumps(res, indent=2))
        return

    if args.render_pending:
        res = bridge.render_pending(dry_run=args.dry_run)
        print(json.dumps(res, indent=2))
        return

    parser.print_help()


if __name__ == "__main__":
    main()
