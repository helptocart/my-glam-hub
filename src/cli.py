"""CLI helper for My.Glam.Hub Phase 1 operations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from src.excel_tracker import DEFAULT_EXCEL_PATH, ExcelTracker
from src.guards import get_upcoming_festivals
from src.link_bio_generator import DEFAULT_DOCS_DIR, generate_link_bio
from src.service_manager import ServiceManager


def seed_demo_data(tracker: ExcelTracker) -> None:
    """Add 3 sample rows (2 per-product links in one India video + 1 Global TikTok video)."""
    tracker.add_product_row(
        video_id="IND-DEMO-001",
        pipeline="INDIA",
        look_code="#LOOK01",
        video_title="Under ₹2,499 Smart Casual Men's Outfit Try-On",
        tags="mens fashion, smart casual, myntra finds, budget outfit",
        hashtags="#mensfashion #myntrafinds #budgetstyle",
        product_name="Olive Slim-Fit Linen Blend Shirt",
        category="Shirt",
        platform_store="Myntra",
        price_original=1499,
        price_current=1099,
        affiliate_link="https://example.com/aff/myntra-olive-shirt",
        product_url="https://www.myntra.com/shirts/demo/olive-linen-shirt",
        model_id="M_18_25_01",
        skip_duplicate_check=True,
    )
    tracker.add_product_row(
        video_id="IND-DEMO-001",
        pipeline="INDIA",
        look_code="#LOOK01",
        video_title="Under ₹2,499 Smart Casual Men's Outfit Try-On",
        tags="mens fashion, smart casual, flipkart finds, chinos",
        hashtags="#mensfashion #flipkartfinds #budgetstyle",
        product_name="Sand Beige Tapered Chino Pant",
        category="Pant",
        platform_store="Flipkart",
        price_original=1599,
        price_current=1199,
        affiliate_link="https://example.com/aff/flipkart-beige-chino",
        product_url="https://www.flipkart.com/trousers/demo/sand-chino-pant",
        model_id="M_18_25_01",
        skip_duplicate_check=True,
    )
    tracker.add_product_row(
        video_id="INTL-DEMO-001",
        pipeline="INTL",
        look_code="#LOOK02",
        video_title="Viral Cozy Sweatshirt Try-On Under $25",
        tags="tiktok fashion, cozy sweatshirt, temu finds, budget dupe",
        hashtags="#tiktokfashion #temufinds #outfitideas",
        product_name="Oversized Cream Knit Sweatshirt",
        category="Sweatshirt",
        platform_store="Temu",
        price_original=29,
        price_current=22,
        affiliate_link="https://example.com/aff/temu-cream-sweatshirt",
        product_url="https://www.temu.com/goods/demo-cream-sweatshirt",
        model_id="F_18_25_01",
        skip_duplicate_check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="My.Glam.Hub Phase 1 CLI")
    parser.add_argument("--seed-demo", action="store_true", help="Create Excel tracker with sample per-product rows")
    parser.add_argument("--build-bio", action="store_true", help="Generate docs/index.html link-in-bio site")
    parser.add_argument("--stats", action="store_true", help="Print campaign stats from Excel")
    parser.add_argument("--festivals", action="store_true", help="Show active festival/season priorities")
    parser.add_argument("--auto-post", choices=["on", "off"], help="Toggle AUTO_POST setting")
    parser.add_argument("--excel", default=str(DEFAULT_EXCEL_PATH), help="Path to Excel tracker")
    parser.add_argument("--docs-dir", default=str(DEFAULT_DOCS_DIR), help="Output directory for GitHub Pages")
    args = parser.parse_args()

    tracker = ExcelTracker(Path(args.excel))

    if args.auto_post:
        mgr = ServiceManager()
        updated = mgr.set_auto_post(args.auto_post == "on")
        print(f"AUTO_POST set to: {updated['auto_post']}")

    if args.seed_demo:
        seed_demo_data(tracker)
        print(f"Seeded demo rows into {args.excel}")

    if args.build_bio:
        out = generate_link_bio(Path(args.excel), Path(args.docs_dir))
        print(f"Generated link-in-bio site: {out}")

    if args.stats:
        print(json.dumps(tracker.get_stats(), indent=2))

    if args.festivals:
        print(json.dumps(get_upcoming_festivals(), indent=2))


if __name__ == "__main__":
    main()
