"""Main entry point for the Musk & Jensen Huang daily news & short-video pipeline."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config
from .fetcher import fetch_all_news
from .gdrive_uploader import upload_report_to_gdrive
from .mailer import send_email_report
from .reporter import render_report_markdown, save_report, update_readme_index
from .storyboard import generate_storyboard
from .summarizer import summarize_news
from .video_generator import render_daily_video

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch, summarize, render vertical video, archive, email, and upload daily news."
    )
    parser.add_argument(
        "--date",
        default="",
        help="Override report date (YYYY-MM-DD, default: today in configured timezone).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run fetch and summarize only; do not write files, render video, or deliver.",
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
    parser.add_argument(
        "--video-out",
        default="",
        help="Optional output path to render a 9:16 voiced daily briefing MP4.",
    )
    parser.add_argument(
        "--video-url",
        default="",
        help="Optional public URL for the generated video to include in the Markdown report and email.",
    )
    parser.add_argument(
        "--send-email-only",
        default="",
        help="Send an existing Markdown report file via SMTP and exit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config()
    now_utc = datetime.now(timezone.utc)
    report_date = args.date.strip() or now_utc.astimezone(config.tz).strftime("%Y-%m-%d")

    if args.send_email_only:
        report_file = Path(args.send_email_only)
        if not report_file.exists():
            logger.error("Report file not found for email delivery: %s", report_file)
            return 1
        report_md = report_file.read_text(encoding="utf-8")
        subject = f"马斯克 & 黄仁勋 每日动态简报（{report_date}）"
        send_email_report(subject=subject, markdown_content=report_md, config=config)
        return 0

    logger.info("Starting daily news pipeline for %s...", report_date)
    news_by_category = fetch_all_news(config, now_utc=now_utc)
    summary_md, ai_engine = summarize_news(news_by_category, config, report_date=report_date)

    had_error = False
    video_generated = False
    if args.video_out and not args.dry_run:
        try:
            storyboard = generate_storyboard(
                report_date=report_date,
                summary_md=summary_md,
                news_by_category=news_by_category,
                config=config,
            )
            render_daily_video(storyboard, Path(args.video_out))
            video_generated = True
        except Exception as exc:  # noqa: BLE001
            logger.error("Vertical video generation failed: %s", exc)
            had_error = True

    effective_video_url = args.video_url.strip() if video_generated else ""
    report_md = render_report_markdown(
        report_date=report_date,
        generated_at=now_utc,
        summary_md=summary_md,
        ai_engine=ai_engine,
        news_by_category=news_by_category,
        config=config,
        video_url=effective_video_url,
    )

    if args.dry_run:
        print(report_md)
        return 0

    report_path = save_report(report_date, report_md)
    logger.info("Saved Markdown report to %s", report_path)
    if update_readme_index():
        logger.info("Updated README.md latest reports index.")

    if not args.skip_email:
        try:
            subject = f"马斯克 & 黄仁勋 每日动态简报（{report_date}）"
            send_email_report(subject=subject, markdown_content=report_md, config=config)
        except Exception as exc:  # noqa: BLE001
            logger.error("Email delivery failed: %s", exc)
            had_error = True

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
            had_error = True

    if had_error:
        logger.error("Pipeline finished with one or more errors.")
        return 1

    logger.info("Daily news pipeline completed successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
