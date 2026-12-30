"""My.Glam.Hub Phase 3 — Local Video Studio (Job Manifests + FFmpeg 9:16 Overlays).

Designed for an Acer Aspire 5 (8 GB RAM, integrated graphics):
- Heavy AI virtual try-on & 360° video generation runs on FREE Google Colab /
  Kaggle GPU via `notebooks/MyGlamHub_Free_TryOn_Studio.ipynb`.
- This lightweight local module prepares job manifests (`data/jobs/<Video_ID>.json`)
  and builds crisp 1080×1920 vertical FFmpeg commands that apply:
    • Top pill: `#LOOK` code + store platform (e.g., `SHOP ON MYNTRA`)
    • Optional `PRICE DROP` banner when flagged (20%+ drop)
    • Bottom card: Product name(s), current/original price, CTA (`Comment "LINK"`)
    • Auto-disclosure tag (`#affiliate #ad`)
- Supports TWO free rendering modes:
    1) **Overlay mode** (`--input-video clip.mp4`): overlays text on an AI-generated
       360° clip from Wan 2.2 / LTX.
    2) **Multi-frame stitch fallback** (`--frames-dir dir/`): turns 5–6 try-on frames
       (front, back, side, fabric close-up, detail) into a smooth 9:16 Ken Burns
       showcase video so daily posting never breaks when free GPU queues are busy.

Outputs save directly to `data/videos/<Video_ID>.mp4`, making them immediately
playable inside the built-in Approval Queue in `dashboard.py`.

Usage:
    python3 -m src.video_studio --build-jobs
    python3 -m src.video_studio --build-jobs --video-id IND-DEMO-001
    python3 -m src.video_studio --render IND-DEMO-001 --frames-dir data/tryon_frames/IND-DEMO-001 --dry-run
    python3 -m src.video_studio --render IND-DEMO-001 --input-video clip.mp4
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.excel_tracker import DEFAULT_EXCEL_PATH, ExcelTracker

CHARACTER_DIR = BASE_DIR / "character_sheets"
REFS_DIR = CHARACTER_DIR / "refs"
JOBS_DIR = BASE_DIR / "data" / "jobs"
PRODUCT_IMAGES_DIR = BASE_DIR / "data" / "product_images"
TRYON_FRAMES_DIR = BASE_DIR / "data" / "tryon_frames"
VIDEOS_DIR = BASE_DIR / "data" / "videos"

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
DEFAULT_PRODUCT_SLOTS = [
    "01_front.jpg",
    "02_back.jpg",
    "03_side.jpg",
    "04_texture.jpg",
    "05_detail.jpg",
    "06_styled.jpg",
]


def load_character_sheet(model_id: str, character_dir: Path = CHARACTER_DIR) -> dict:
    """Load a locked character sheet JSON by Model_ID."""
    path = Path(character_dir) / f"{model_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"Character sheet not found for model_id={model_id}: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def build_video_prompts(sheet: dict, products: list[dict], pipeline: str) -> dict:
    """Generate consistent try-on and 360° video prompts for free Colab/Kaggle models."""
    item_desc = ", ".join(
        f"{p.get('product_name', 'garment')} ({p.get('category', 'apparel')})"
        for p in products
    )
    base_identity = sheet.get("consistency_prompt", "")
    neg = sheet.get("negative_prompt", "")
    lighting = sheet.get("camera_and_lighting", {}).get(
        "lighting", "soft diffused studio daylight"
    )
    background = sheet.get("camera_and_lighting", {}).get(
        "background", "clean neutral studio backdrop"
    )
    audience_note = "Indian fashion editorial" if pipeline == "INDIA" else "global street-style lookbook"

    tryon_prompt = (
        f"{base_identity}, wearing exact {item_desc}, {audience_note}, "
        f"{lighting}, {background}, preserve exact garment color, print, stitching, "
        f"embroidery, and fabric texture from reference product photos, 9:16 vertical full-body framing"
    )
    video_360_prompt = (
        f"Smooth 9:16 vertical fashion try-on reel video. {base_identity} wearing exact {item_desc}. "
        f"Model starts facing forward, walks slightly forward with natural confidence, executes a slow "
        f"smooth 360-degree turn showing front drape, side silhouette, and back fit, then camera gently "
        f"pushes in to reveal accurate fabric weave, texture, stitching, and true color under {lighting}. "
        f"{background}. Ultra-realistic motion, steady camera, no flickering, no garment morphing."
    )
    return {
        "tryon_image_prompt": tryon_prompt,
        "video_360_prompt": video_360_prompt,
        "negative_prompt": f"{neg}, flickering, morphing clothes, text overlay, watermark",
    }


def _format_price(amount: float, pipeline: str) -> str:
    symbol = "Rs." if pipeline == "INDIA" else "$"
    if float(amount).is_integer():
        return f"{symbol}{int(amount)}"
    return f"{symbol}{amount:.2f}"


def group_rows_by_video(rows: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for r in rows:
        vid = str(r.get("Video_ID", "")).strip()
        if not vid:
            continue
        grouped.setdefault(vid, []).append(r)
    return grouped


def build_job_manifest(
    video_id: str,
    rows: list[dict],
    character_dir: Path = CHARACTER_DIR,
    product_images_dir: Path = PRODUCT_IMAGES_DIR,
    tryon_frames_dir: Path = TRYON_FRAMES_DIR,
    videos_dir: Path = VIDEOS_DIR,
) -> dict:
    """Create a complete try-on & overlay job manifest for one Video_ID."""
    if not rows:
        raise ValueError(f"No tracker rows found for Video_ID={video_id}")

    first = rows[0]
    pipeline = str(first.get("Pipeline", "INDIA")).upper()
    model_id = str(first.get("Model_ID", "M_18_25_01")).strip()
    sheet = load_character_sheet(model_id, character_dir=character_dir)

    products: list[dict] = []
    stores: list[str] = []
    best_drop = ""
    total_current = 0.0
    total_original = 0.0

    for r in rows:
        store = str(r.get("Platform_Store", "")).strip()
        if store and store not in stores:
            stores.append(store)
        cur = float(r.get("Price_Current") or 0)
        orig = float(r.get("Price_Original") or 0)
        total_current += cur
        total_original += orig
        drop_flag = str(r.get("Price_Drop_Alert", "NO"))
        if drop_flag.startswith("DROP") and not best_drop:
            best_drop = drop_flag
        products.append(
            {
                "product_name": str(r.get("Product_Name", "")).strip(),
                "category": str(r.get("Category", "")).strip(),
                "platform_store": store,
                "price_original": orig,
                "price_current": cur,
                "price_drop_alert": drop_flag,
                "affiliate_link": str(r.get("Affiliate_Link", "")).strip(),
                "product_url": str(r.get("Product_URL", "")).strip(),
            }
        )

    store_label = " & ".join(stores) if stores else ("MYNTRA" if pipeline == "INDIA" else "AMAZON US")
    primary_line = (
        products[0]["product_name"]
        if len(products) == 1
        else f"{len(products)}-Piece Outfit: " + " + ".join(p["category"] for p in products[:3])
    )
    price_line = _format_price(total_current, pipeline)
    if total_original > total_current:
        price_line = f"{price_line}  (was {_format_price(total_original, pipeline)})"

    prompts = build_video_prompts(sheet, products, pipeline)

    img_dir = Path(product_images_dir) / video_id
    frame_dir = Path(tryon_frames_dir) / video_id
    output_mp4 = Path(videos_dir) / f"{video_id}.mp4"

    return {
        "video_id": video_id,
        "pipeline": pipeline,
        "look_code": str(first.get("Look_Code", "")),
        "video_title": str(first.get("Video_Title", "")),
        "model_id": model_id,
        "model_display_name": sheet.get("display_name", model_id),
        "model_reference_images": [
            str(
                next(
                    (
                        REFS_DIR / f"{model_id}_{view}{ext}"
                        for ext in (".jpg", ".jpeg", ".png", ".webp")
                        if (REFS_DIR / f"{model_id}_{view}{ext}").is_file()
                    ),
                    REFS_DIR / f"{model_id}_{view}.jpg",
                )
            )
            for view in ("front", "three_quarter", "side")
        ],
        "product_images_dir": str(img_dir),
        "expected_product_images": [str(img_dir / slot) for slot in DEFAULT_PRODUCT_SLOTS],
        "tryon_frames_dir": str(frame_dir),
        "output_video_path": str(output_mp4),
        "clean_only": True,
        "export_clean_and_reel": False,
        "overlay": {
            "top_badge": f"{first.get('Look_Code', '#LOOK')}  |  {store_label.upper()}",
            "price_drop_badge": best_drop,
            "product_line": primary_line,
            "price_line": price_line,
            "cta_line": 'Comment "LINK" or tap bio',
            "disclosure_line": "#affiliate #ad  |  My.Glam.Hub",
        },
        "prompts": prompts,
        "products": products,
    }


def export_job_manifests(
    excel_path: Path = DEFAULT_EXCEL_PATH,
    jobs_dir: Path = JOBS_DIR,
    video_id: Optional[str] = None,
    character_dir: Path = CHARACTER_DIR,
) -> list[Path]:
    """Generate JSON manifests under `data/jobs/` for all (or one) Video_ID."""
    tracker = ExcelTracker(excel_path)
    grouped = group_rows_by_video(tracker.read_all())
    jobs_dir = Path(jobs_dir)
    jobs_dir.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []
    targets = [video_id] if video_id else sorted(grouped.keys())
    for vid in targets:
        if not vid or vid not in grouped:
            raise ValueError(f"Video_ID not found in tracker: {vid}")
        manifest = build_job_manifest(vid, grouped[vid], character_dir=character_dir)
        out_path = jobs_dir / f"{vid}.json"
        out_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        written.append(out_path)
    return written


def escape_drawtext(text: str) -> str:
    """Escape characters that have special meaning in FFmpeg's drawtext filter."""
    escaped = str(text or "")
    for src, dst in (
        ("\\", "\\\\"),
        (":", "\\:"),
        ("'", "\\'"),
        ("%", "\\%"),
        ("\n", " "),
    ):
        escaped = escaped.replace(src, dst)
    return escaped


def _build_overlay_filter(overlay: dict, font_file: Optional[str] = None) -> str:
    """Compose clean 1080×1920 text & translucent pill overlays."""
    font_opt = f":fontfile='{escape_drawtext(font_file)}'" if font_file else ""
    top_badge = escape_drawtext(overlay.get("top_badge", "#LOOK"))
    drop_badge = escape_drawtext(overlay.get("price_drop_badge", ""))
    product_line = escape_drawtext(overlay.get("product_line", ""))[:46]
    price_line = escape_drawtext(overlay.get("price_line", ""))
    cta_line = escape_drawtext(overlay.get("cta_line", 'Comment "LINK" or tap bio'))
    disclosure = escape_drawtext(overlay.get("disclosure_line", "#affiliate #ad"))

    filters = [
        # Top dark pill background + #LOOK / store label
        "drawbox=x=40:y=70:w=1000:h=86:color=black@0.58:t=fill",
        (
            f"drawtext=text='{top_badge}'{font_opt}"
            ":fontcolor=white:fontsize=38:x=(w-text_w)/2:y=95"
        ),
        # Bottom card background
        "drawbox=x=40:y=1545:w=1000:h=295:color=black@0.66:t=fill",
        (
            f"drawtext=text='{product_line}'{font_opt}"
            ":fontcolor=white:fontsize=38:x=80:y=1580"
        ),
        (
            f"drawtext=text='{price_line}'{font_opt}"
            ":fontcolor=0x6ee7b7:fontsize=46:x=80:y=1640"
        ),
        (
            f"drawtext=text='{cta_line}'{font_opt}"
            ":fontcolor=0xfda4af:fontsize=34:x=80:y=1720"
        ),
        (
            f"drawtext=text='{disclosure}'{font_opt}"
            ":fontcolor=0xcbd5e1:fontsize=24:x=80:y=1785"
        ),
    ]

    if drop_badge:
        filters.extend(
            [
                "drawbox=x=40:y=172:w=360:h=64:color=0xe11d48@0.90:t=fill",
                (
                    f"drawtext=text='{drop_badge}'{font_opt}"
                    ":fontcolor=white:fontsize=32:x=68:y=189"
                ),
            ]
        )

    return ",".join(filters)


def list_frames(frames_dir: Path) -> list[Path]:
    p = Path(frames_dir)
    if not p.is_dir():
        return []
    return sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS)


def build_ffmpeg_overlay_command(
    manifest: dict,
    input_video: Path,
    output_video: Optional[Path] = None,
    music_path: Optional[Path] = None,
    font_file: Optional[str] = None,
) -> list[str]:
    """Build FFmpeg command to scale an AI 360° clip to 1080×1920 and add overlays."""
    out_path = Path(output_video or manifest["output_video_path"])
    overlay_vf = _build_overlay_filter(manifest["overlay"], font_file=font_file)
    vf = (
        "scale=1080:1920:force_original_aspect_ratio=decrease,"
        "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"{overlay_vf}"
    )

    cmd = ["ffmpeg", "-y", "-i", str(input_video)]
    if music_path:
        cmd.extend(["-stream_loop", "-1", "-i", str(music_path)])

    cmd.extend(["-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"])
    if music_path:
        cmd.extend(["-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"])
    else:
        cmd.extend(["-an"])
    cmd.extend(["-movflags", "+faststart", str(out_path)])
    return cmd


def build_ffmpeg_stitch_command(
    manifest: dict,
    frames: list[Path],
    output_video: Optional[Path] = None,
    seconds_per_frame: float = 2.4,
    fps: int = 30,
    music_path: Optional[Path] = None,
    font_file: Optional[str] = None,
) -> list[str]:
    """Build FFmpeg command to stitch 5–6 try-on frames into a smooth 9:16 Ken Burns video."""
    if not frames:
        raise ValueError("At least one frame image is required to stitch a showcase video.")

    out_path = Path(output_video or manifest["output_video_path"])
    frames_count = max(1, int(round(seconds_per_frame * fps)))
    cmd = ["ffmpeg", "-y"]
    for frame in frames:
        # Pass a single input frame (NOT -loop 1) so zoompan's d=frames_count yields
        # exact duration (seconds_per_frame), avoiding ~62x duration multiplication.
        cmd.extend(["-i", str(frame)])

    music_idx: Optional[int] = None
    if music_path:
        music_idx = len(frames)
        cmd.extend(["-stream_loop", "-1", "-i", str(music_path)])

    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    for idx in range(len(frames)):
        # Alternate gentle zoom-in and zoom-out for smooth dynamic lookbook motion
        if idx % 2 == 0:
            z_expr = "min(zoom+0.0012,1.10)"
        else:
            z_expr = "if(lte(on,1),1.10,max(1.0,zoom-0.0012))"
        filter_parts.append(
            f"[{idx}:v]scale=1200:2134:force_original_aspect_ratio=increase,"
            f"crop=1200:2134,"
            f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames_count}:s=1080x1920:fps={fps},"
            f"setsar=1,format=yuv420p[v{idx}]"
        )
        concat_inputs.append(f"[v{idx}]")

    overlay_vf = _build_overlay_filter(manifest["overlay"], font_file=font_file)
    filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(frames)}:v=1:a=0,{overlay_vf}[vout]")

    cmd.extend(["-filter_complex", ";".join(filter_parts), "-map", "[vout]"])
    if music_idx is not None:
        cmd.extend(["-map", f"{music_idx}:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"])
    else:
        cmd.extend(["-an"])
    cmd.extend(
        [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "23",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(out_path),
        ]
    )
    return cmd


def run_ffmpeg_command(cmd: list[str], dry_run: bool = False) -> bool:
    """Execute FFmpeg command or print it when dry_run=True."""
    if dry_run:
        return True
    if shutil.which("ffmpeg") is None:
        raise RuntimeError(
            "FFmpeg is not installed on this machine. Install it free:\n"
            "  Windows (Acer Aspire 5): winget install Gyan.FFmpeg\n"
            "  Ubuntu/Debian:           sudo apt install ffmpeg\n"
            "  macOS:                   brew install ffmpeg\n"
            "Or run the free Google Colab notebook (`notebooks/MyGlamHub_Free_TryOn_Studio.ipynb`), "
            "which already includes FFmpeg."
        )
    Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd, check=True)
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="My.Glam.Hub Phase 3 Video Studio")
    parser.add_argument("--build-jobs", action="store_true", help="Export data/jobs/<Video_ID>.json manifests")
    parser.add_argument("--video-id", help="Limit job export to one Video_ID")
    parser.add_argument("--render", metavar="VIDEO_ID", help="Render 9:16 vertical MP4 for VIDEO_ID")
    parser.add_argument("--input-video", help="Path to AI 360° clip (overlay mode)")
    parser.add_argument("--frames-dir", help="Directory with 5–6 try-on frames (stitch fallback mode)")
    parser.add_argument("--music", help="Optional royalty-free audio track (.mp3/.wav)")
    parser.add_argument("--font-file", help="Optional .ttf font path for drawtext")
    parser.add_argument("--seconds-per-frame", type=float, default=2.4, help="Duration per frame in stitch mode")
    parser.add_argument("--dry-run", action="store_true", help="Print FFmpeg command without running it")
    args = parser.parse_args()

    if args.build_jobs:
        paths = export_job_manifests(video_id=args.video_id)
        for p in paths:
            print(f"Created job manifest: {p}")

    if args.render:
        manifest_path = JOBS_DIR / f"{args.render}.json"
        if not manifest_path.is_file():
            export_job_manifests(video_id=args.render)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        music = Path(args.music) if args.music else None

        if args.input_video:
            cmd = build_ffmpeg_overlay_command(
                manifest,
                input_video=Path(args.input_video),
                music_path=music,
                font_file=args.font_file,
            )
        else:
            frames_dir = Path(args.frames_dir) if args.frames_dir else (TRYON_FRAMES_DIR / args.render)
            frames = list_frames(frames_dir)
            cmd = build_ffmpeg_stitch_command(
                manifest,
                frames=frames,
                seconds_per_frame=args.seconds_per_frame,
                music_path=music,
                font_file=args.font_file,
            )

        if args.dry_run:
            print("DRY RUN FFmpeg command:")
            print(" ".join(cmd))
        else:
            run_ffmpeg_command(cmd, dry_run=False)
            print(f"Rendered video saved to: {cmd[-1]}")


if __name__ == "__main__":
    main()
