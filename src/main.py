"""Main entry point for the Musk & Jensen Huang daily news pipeline."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone

from .config import load_config
from .fetcher import fetch_all_news
from .gdrive_uploader import upload_report_to_gdrive
from .mailer import send_email_report
from .reporter import render_report_markdown, save_report, update_readme_index
from .summarizer import summarize_news

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch, summarize, archive, email, and upload Musk & Jensen Huang daily news."
    )
    parser.add_argument(
        "--date",
        default="",
        help="Override report date (YYYY-MM-DD, default: today in configured timezone).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run fetch and summarize only; do not write files, send email, or upload to Drive.",
    )
    parser.add_argument(
        "--skip-email",
        action="store_true",
        help="Skip sending SMTP email.",
    )
    parser.add_argument(
        "--skip-gdrive",
        action="store_true",
        help="Skip uploading to Google Drive.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config()
    now_utc = datetime.now(timezone.utc)
    report_date = args.date.strip() or now_utc.astimezone(config.tz).strftime("%Y-%m-%d")

    logger.info("Starting daily news pipeline for %s...", report_date)
    news_by_category = fetch_all_news(config, now_utc=now_utc)
    summary_md, ai_engine = summarize_news(news_by_category, config, report_date=report_date)
    report_md = render_report_markdown(
        report_date=report_date,
        generated_at=now_utc,
        summary_md=summary_md,
        ai_engine=ai_engine,
        news_by_category=news_by_category,
        config=config,
    )

    if args.dry_run:
        print(report_md)
        return 0

    report_path = save_report(report_date, report_md)
    logger.info("Saved Markdown report to %s", report_path)
    if update_readme_index():
        logger.info("Updated README.md latest reports index.")

    had_delivery_error = False

    if not args.skip_email:
        try:
            subject = f"马斯克 & 黄仁勋 每日动态简报（{report_date}）"
            send_email_report(subject=subject, markdown_content=report_md, config=config)
        except Exception as exc:  # noqa: BLE001
            logger.error("Email delivery failed: %s", exc)
            had_delivery_error = True

    if not args.skip_gdrive:
        try:
            drive_filename = f"{report_date}-马斯克与黄仁勋动态简报.md"
            upload_report_to_gdrive(
                filename=drive_filename,
                content=report_md,
                config=config,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Google Drive upload failed: %s", exc)
            had_delivery_error = True

    if had_delivery_error:
        logger.error("Pipeline finished with one or more delivery errors.")
        return 1

    logger.info("Daily news pipeline completed successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
