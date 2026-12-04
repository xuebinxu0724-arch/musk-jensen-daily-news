"""Push daily WeChat Channels ready-to-publish kit reminders via ServerChan or WeCom bot."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from .config import AppConfig
from .storyboard import PublishCopy

logger = logging.getLogger(__name__)


def _build_wechat_markdown(
    report_date: str,
    publish_copy: PublishCopy,
    video_url: str,
    cover_url: str,
    youtube_url: str,
) -> str:
    lines = [
        f"### 今日视频号一键发布素材（{report_date}）",
        "",
        f"**短标题**：{publish_copy.wechat_title}",
        "",
        "**正文与话题标签（长按复制）**：",
        publish_copy.wechat_description,
        "",
    ]
    if video_url:
        lines.append(f"- [下载今日 9:16 配音短视频 MP4]({video_url})")
    if cover_url:
        lines.append(f"- [下载今日高清封面图 JPG]({cover_url})")
    if youtube_url:
        lines.append(f"- [今日 YouTube Shorts 已自动发布]({youtube_url})")
    return "\n".join(lines).strip()


def _send_serverchan(sendkey: str, title: str, desp_md: str) -> None:
    url = f"https://sctapi.ftqq.com/{urllib.parse.quote(sendkey)}.send"
    body = urllib.parse.urlencode({"title": title[:32], "desp": desp_md}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("code") not in (0, None):
        raise RuntimeError(f"ServerChan returned error: {data}")
    logger.info("Sent WeChat notification via ServerChan.")


def _send_wecom(webhook_url: str, content_md: str) -> None:
    payload = {"msgtype": "markdown", "markdown": {"content": content_md}}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    if res.get("errcode", 0) != 0:
        raise RuntimeError(f"WeCom webhook returned error: {res}")
    logger.info("Sent WeChat notification via WeCom bot.")


def send_wechat_publish_reminder(
    report_date: str,
    publish_copy: PublishCopy,
    config: AppConfig,
    video_url: str = "",
    cover_url: str = "",
    youtube_url: str = "",
) -> bool:
    """Send ready-to-publish kit to WeChat via ServerChan and/or WeCom. Returns True if any sent."""
    if not config.serverchan_sendkey and not config.wecom_webhook_url:
        logger.info(
            "No WeChat push channel configured (SERVERCHAN_SENDKEY / WECOM_WEBHOOK_URL). "
            "Skipping WeChat reminder."
        )
        return False

    md = _build_wechat_markdown(
        report_date=report_date,
        publish_copy=publish_copy,
        video_url=video_url,
        cover_url=cover_url,
        youtube_url=youtube_url,
    )
    sent_any = False

    if config.serverchan_sendkey:
        _send_serverchan(
            config.serverchan_sendkey,
            title=f"视频号素材就绪({report_date})",
            desp_md=md,
        )
        sent_any = True

    if config.wecom_webhook_url:
        _send_wecom(config.wecom_webhook_url, content_md=md)
        sent_any = True

    return sent_any
