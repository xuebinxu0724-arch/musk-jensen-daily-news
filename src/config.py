"""Configuration loader for the daily news pipeline."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import timezone, timedelta
from pathlib import Path
from typing import Any


ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SOURCES_PATH = ROOT_DIR / "config" / "sources.json"


@dataclass
class FeedSource:
    label: str
    tag: str
    url: str


@dataclass
class CategoryConfig:
    id: str
    name: str
    description: str
    feeds: list[FeedSource] = field(default_factory=list)


@dataclass
class AppConfig:
    timezone_offset_hours: int
    lookback_hours: int
    max_items_per_category: int
    min_items_fallback: int
    categories: list[CategoryConfig]

    # AI settings
    ai_provider: str
    gemini_api_key: str
    openai_api_key: str
    openai_base_url: str
    ai_model: str

    # Email settings
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_pass: str
    email_to: list[str]
    email_from: str

    # Google Drive settings
    gdrive_folder_id: str
    gdrive_webhook_url: str
    gdrive_webhook_secret: str
    gdrive_client_id: str
    gdrive_client_secret: str
    gdrive_refresh_token: str
    gdrive_upload_as_doc: bool

    # YouTube Shorts settings (official YouTube Data API v3 OAuth2)
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_refresh_token: str = ""
    youtube_privacy_status: str = "public"

    # Optional WeChat push reminders (ServerChan / WeCom bot)
    serverchan_sendkey: str = ""
    wecom_webhook_url: str = ""

    @property
    def tz(self) -> timezone:
        return timezone(timedelta(hours=self.timezone_offset_hours))


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name, "").strip()
    return value if value else default


def _parse_bool(value: str, default: bool = False) -> bool:
    if not value:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def load_config(sources_path: Path | None = None) -> AppConfig:
    path = sources_path or DEFAULT_SOURCES_PATH
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))

    categories: list[CategoryConfig] = []
    for cat in raw.get("categories", []):
        feeds = [
            FeedSource(label=f["label"], tag=f.get("tag", ""), url=f["url"])
            for f in cat.get("feeds", [])
        ]
        categories.append(
            CategoryConfig(
                id=cat["id"],
                name=cat["name"],
                description=cat.get("description", ""),
                feeds=feeds,
            )
        )

    smtp_user = _env("SMTP_USER")
    raw_recipients = _env("EMAIL_TO") or smtp_user
    email_to = [addr.strip() for addr in raw_recipients.split(",") if addr.strip()]

    smtp_port_str = _env("SMTP_PORT", "465")
    try:
        smtp_port = int(smtp_port_str)
    except ValueError:
        smtp_port = 465

    yt_privacy = _env("YOUTUBE_PRIVACY_STATUS", "public").lower()
    if yt_privacy not in {"public", "unlisted", "private"}:
        yt_privacy = "public"

    return AppConfig(
        timezone_offset_hours=int(raw.get("timezone_offset_hours", 8)),
        lookback_hours=int(raw.get("lookback_hours", 36)),
        max_items_per_category=int(raw.get("max_items_per_category", 15)),
        min_items_fallback=int(raw.get("min_items_fallback", 6)),
        categories=categories,
        ai_provider=_env("AI_PROVIDER").lower(),
        gemini_api_key=_env("GEMINI_API_KEY"),
        openai_api_key=_env("OPENAI_API_KEY"),
        openai_base_url=_env("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        ai_model=_env("AI_MODEL"),
        smtp_host=_env("SMTP_HOST"),
        smtp_port=smtp_port,
        smtp_user=smtp_user,
        smtp_pass=_env("SMTP_PASS"),
        email_to=email_to,
        email_from=_env("EMAIL_FROM") or smtp_user,
        gdrive_folder_id=_env("GDRIVE_FOLDER_ID"),
        gdrive_webhook_url=_env("GDRIVE_WEBHOOK_URL"),
        gdrive_webhook_secret=_env("GDRIVE_WEBHOOK_SECRET"),
        gdrive_client_id=_env("GDRIVE_CLIENT_ID"),
        gdrive_client_secret=_env("GDRIVE_CLIENT_SECRET"),
        gdrive_refresh_token=_env("GDRIVE_REFRESH_TOKEN"),
        gdrive_upload_as_doc=_parse_bool(_env("GDRIVE_UPLOAD_AS_DOC"), default=False),
        youtube_client_id=_env("YOUTUBE_CLIENT_ID"),
        youtube_client_secret=_env("YOUTUBE_CLIENT_SECRET"),
        youtube_refresh_token=_env("YOUTUBE_REFRESH_TOKEN"),
        youtube_privacy_status=yt_privacy,
        serverchan_sendkey=_env("SERVERCHAN_SENDKEY"),
        wecom_webhook_url=_env("WECOM_WEBHOOK_URL"),
    )
