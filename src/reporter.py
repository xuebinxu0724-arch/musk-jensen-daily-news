"""Markdown daily report generator and README archive index updater."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import AppConfig, ROOT_DIR
from .fetcher import NewsItem

README_START_MARKER = "<!-- LATEST_REPORTS_START -->"
README_END_MARKER = "<!-- LATEST_REPORTS_END -->"


def render_report_markdown(
    report_date: str,
    generated_at: datetime,
    summary_md: str,
    ai_engine: str,
    news_by_category: dict[str, list[NewsItem]],
    config: AppConfig,
    video_url: str = "",
    cover_url: str = "",
    youtube_url: str = "",
    publish_copy: Any | None = None,
) -> str:
    total = sum(len(items) for items in news_by_category.values())
    ts_str = generated_at.astimezone(config.tz).strftime("%Y-%m-%d %H:%M UTC+8")

    lines = [
        f"# 马斯克 & 黄仁勋 每日动态简报（{report_date}）",
        "",
        f"- **生成时间**：{ts_str}",
        f"- **抓取条数**：共 {total} 条（已去重）",
        f"- **摘要引擎**：{ai_engine}",
    ]
    if video_url:
        lines.append(f"- **竖屏配音短视频**：[点击观看 / 下载今日 MP4（9:16 配音+字幕）]({video_url})")
    if cover_url:
        lines.append(f"- **视频号高清封面**：[点击下载今日 9:16 封面图 JPG]({cover_url})")
    if youtube_url:
        lines.append(f"- **YouTube Shorts**：[已自动发布，点击观看]({youtube_url})")

    if publish_copy is not None:
        lines.extend(
            [
                "",
                "---",
                "",
                "## 微信视频号一键发布素材（可直接复制）",
                "",
                f"- **短标题**：{publish_copy.wechat_title}",
                "- **正文与话题标签**：",
                "",
                "```text",
                publish_copy.wechat_description,
                "```",
            ]
        )

    lines.extend(
        [
            "",
            "---",
            "",
            summary_md.strip(),
        ]
    )

    if not ai_engine.startswith("Fallback"):
        lines.extend(
            [
                "",
                "---",
                "",
                "## 附录：当日抓取原始资讯列表",
                "",
            ]
        )

        for cat in config.categories:
            items = news_by_category.get(cat.id, [])
            lines.append(f"### {cat.name}（{len(items)} 条）")
            lines.append("")
            if not items:
                lines.append("- 暂无相关资讯")
            else:
                for item in items:
                    pub = item.published_local_str(config.tz)
                    lines.append(
                        f"- `[{item.tag}]` [{item.title}]({item.link}) — {item.source}（{pub}）"
                    )
            lines.append("")

    return "\n".join(lines).strip() + "\n"


def save_report(
    report_date: str,
    content: str,
    reports_dir: Path | None = None,
) -> Path:
    target_dir = reports_dir or (ROOT_DIR / "reports")
    target_dir.mkdir(parents=True, exist_ok=True)
    report_path = target_dir / f"{report_date}.md"
    report_path.write_text(content, encoding="utf-8")
    return report_path


def update_readme_index(
    readme_path: Path | None = None,
    reports_dir: Path | None = None,
    max_entries: int = 15,
) -> bool:
    readme = readme_path or (ROOT_DIR / "README.md")
    r_dir = reports_dir or (ROOT_DIR / "reports")
    if not readme.exists():
        return False

    text = readme.read_text(encoding="utf-8")
    if README_START_MARKER not in text or README_END_MARKER not in text:
        return False

    report_files = sorted(
        (p for p in r_dir.glob("????-??-??.md") if p.is_file()),
        key=lambda p: p.name,
        reverse=True,
    )[:max_entries]

    if report_files:
        bullet_lines = [
            f"- [{p.stem} 每日简报](reports/{p.name})" for p in report_files
        ]
        replacement_body = "\n".join(bullet_lines)
    else:
        replacement_body = "- 暂无历史日报（工作流首次运行后将自动更新）"

    pattern = re.compile(
        rf"{re.escape(README_START_MARKER)}.*?{re.escape(README_END_MARKER)}",
        re.DOTALL,
    )
    new_block = f"{README_START_MARKER}\n{replacement_body}\n{README_END_MARKER}"
    updated = pattern.sub(new_block, text, count=1)
    if updated != text:
        readme.write_text(updated, encoding="utf-8")
        return True
    return False
