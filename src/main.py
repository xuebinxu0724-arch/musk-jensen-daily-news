"""Main entry point for the Musk & Jensen Huang daily news, video & publishing pipeline."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config
from .fetcher import fetch_all_news
from .gdrive_uploader import upload_daily_media_to_gdrive, upload_report_to_gdrive
from .mailer import send_email_report
from .reporter import render_report_markdown, save_report, update_readme_index
from .storyboard import PublishCopy, generate_storyboard
from .summarizer import summarize_news
from .video_generator import render_cover_poster, render_daily_video
from .wechat_notifier import send_wechat_publish_reminder
from .youtube_uploader import upload_to_youtube_shorts

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch, summarize, render vertical video & cover, publish to YouTube Shorts, email, and notify."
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
    parser.add_argument("--skip-email", action="store_true", help="Skip sending SMTP email.")
    parser.add_argument("--skip-gdrive", action="store_true", help="Skip uploading to Google Drive.")
    parser.add_argument("--skip-youtube", action="store_true", help="Skip YouTube Shorts upload.")
    parser.add_argument(
        "--skip-wechat-notify",
        action="store_true",
        help="Skip WeChat publish reminder (ServerChan / WeCom).",
    )
    parser.add_argument(
        "--video-out",
        default="",
        help="Optional output path to render a 9:16 voiced daily briefing MP4.",
    )
    parser.add_argument(
        "--video-url",
        default="",
        help="Optional public URL for the generated video to include in report & notifications.",
    )
    parser.add_argument(
        "--cover-out",
        default="",
        help="Optional output path to render a 9:16 high-CTR cover poster JPG.",
    )
    parser.add_argument(
        "--cover-url",
        default="",
        help="Optional public URL for the generated cover poster.",
    )
    parser.add_argument(
        "--wechat-copy-out",
        default="",
        help="Optional output path to save ready-to-copy WeChat Channels text (.txt).",
    )
    parser.add_argument(
        "--publish-meta-out",
        default="",
        help="Optional JSON path storing publish copy + URLs for deferred email/WeChat notification.",
    )
    parser.add_argument(
        "--send-email-only",
        default="",
        help="Send an existing Markdown report file via SMTP and exit.",
    )
    parser.add_argument(
        "--send-wechat-only",
        default="",
        help="Send WeChat publish reminder from a saved publish-meta JSON file and exit.",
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

    if args.send_wechat_only:
        meta_file = Path(args.send_wechat_only)
        if not meta_file.exists():
            logger.info("Publish metadata %s not found; skipping WeChat reminder.", meta_file)
            return 0
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        pub = PublishCopy(
            wechat_title=meta["wechat_title"],
            wechat_cover_subtitle=meta.get("wechat_cover_subtitle", ""),
            wechat_description=meta["wechat_description"],
            youtube_title=meta.get("youtube_title", ""),
            youtube_description=meta.get("youtube_description", ""),
            youtube_tags=meta.get("youtube_tags", []),
        )
        send_wechat_publish_reminder(
            report_date=report_date,
            publish_copy=pub,
            config=config,
            video_url=meta.get("video_url", ""),
            cover_url=meta.get("cover_url", ""),
            youtube_url=meta.get("youtube_url", ""),
        )
        return 0

    logger.info("Starting daily news pipeline for %s...", report_date)
    news_by_category = fetch_all_news(config, now_utc=now_utc)
    summary_md, ai_engine = summarize_news(news_by_category, config, report_date=report_date)

    had_error = False
    video_generated = False
    cover_generated = False
    youtube_url = ""
    publish_copy: PublishCopy | None = None

    need_storyboard = bool(args.video_out or args.cover_out or args.wechat_copy_out) and not args.dry_run
    storyboard = None
    if need_storyboard:
        storyboard = generate_storyboard(
            report_date=report_date,
            summary_md=summary_md,
            news_by_category=news_by_category,
            config=config,
        )
        publish_copy = storyboard.publish_copy

    cover_path = Path(args.cover_out) if args.cover_out else None
    if storyboard is not None and cover_path is not None:
        try:
            render_cover_poster(storyboard, cover_path)
            cover_generated = True
        except Exception as exc:  # noqa: BLE001
            logger.error("Cover poster generation failed: %s", exc)
            had_error = True

    video_path = Path(args.video_out) if args.video_out else None
    if storyboard is not None and video_path is not None:
        try:
            render_daily_video(storyboard, video_path)
            video_generated = True
        except Exception as exc:  # noqa: BLE001
            logger.error("Vertical video generation failed: %s", exc)
            had_error = True

    if video_generated and video_path is not None and publish_copy is not None and not args.skip_youtube:
        try:
            yt_res = upload_to_youtube_shorts(
                video_path=video_path,
                publish_copy=publish_copy,
                config=config,
                cover_path=cover_path if cover_generated else None,
            )
            if yt_res is not None:
                youtube_url = yt_res.shorts_url
        except Exception as exc:  # noqa: BLE001
            logger.error("YouTube Shorts upload failed: %s", exc)
            had_error = True

    effective_video_url = args.video_url.strip() if video_generated else ""
    effective_cover_url = args.cover_url.strip() if cover_generated else ""

    if publish_copy is not None and args.wechat_copy_out:
        copy_path = Path(args.wechat_copy_out)
        copy_path.parent.mkdir(parents=True, exist_ok=True)
        copy_path.write_text(
            publish_copy.format_wechat_text_file(
                report_date=report_date,
                video_url=effective_video_url,
                cover_url=effective_cover_url,
            ),
            encoding="utf-8",
        )
        logger.info("Saved WeChat Channels copy file to %s", copy_path)

    if publish_copy is not None and args.publish_meta_out:
        meta_path = Path(args.publish_meta_out)
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(
            json.dumps(
                {
                    "report_date": report_date,
                    "wechat_title": publish_copy.wechat_title,
                    "wechat_cover_subtitle": publish_copy.wechat_cover_subtitle,
                    "wechat_description": publish_copy.wechat_description,
                    "youtube_title": publish_copy.youtube_title,
                    "youtube_description": publish_copy.youtube_description,
                    "youtube_tags": publish_copy.youtube_tags,
                    "video_url": effective_video_url,
                    "cover_url": effective_cover_url,
                    "youtube_url": youtube_url,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    report_md = render_report_markdown(
        report_date=report_date,
        generated_at=now_utc,
        summary_md=summary_md,
        ai_engine=ai_engine,
        news_by_category=news_by_category,
        config=config,
        video_url=effective_video_url,
        cover_url=effective_cover_url,
        youtube_url=youtube_url,
        publish_copy=publish_copy,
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

    if not args.skip_wechat_notify and publish_copy is not None:
        try:
            send_wechat_publish_reminder(
                report_date=report_date,
                publish_copy=publish_copy,
                config=config,
                video_url=effective_video_url,
                cover_url=effective_cover_url,
                youtube_url=youtube_url,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("WeChat reminder failed: %s", exc)
            had_error = True

    if not args.skip_gdrive:
        try:
            drive_filename = f"{report_date}-马斯克与黄仁勋动态简报.md"
            upload_report_to_gdrive(
                filename=drive_filename,
                content=report_md,
                config=config,
                subfolder=report_date,
            )
            media_assets: list[tuple[Path, str]] = []
            if video_generated and video_path is not None:
                media_assets.append((video_path, f"{report_date}-马斯克与黄仁勋每日简报-竖屏-配音版.mp4"))
            if cover_generated and cover_path is not None:
                media_assets.append((cover_path, f"{report_date}-视频号封面.jpg"))
            if publish_copy is not None and args.wechat_copy_out:
                media_assets.append((Path(args.wechat_copy_out), f"{report_date}-视频号发布文案.txt"))
            if media_assets:
                upload_daily_media_to_gdrive(media_assets, config=config, subfolder=report_date)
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
