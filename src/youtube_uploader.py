"""Upload daily 9:16 vertical short videos to YouTube Shorts via official YouTube Data API v3.

Uses pure Python standard library (OAuth2 refresh token + Resumable Upload API).
Required GitHub Secrets:
- YOUTUBE_CLIENT_ID
- YOUTUBE_CLIENT_SECRET
- YOUTUBE_REFRESH_TOKEN
Optional:
- YOUTUBE_PRIVACY_STATUS: public (default) | unlisted | private
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .config import AppConfig
from .storyboard import PublishCopy

logger = logging.getLogger(__name__)


@dataclass
class YouTubeUploadResult:
    video_id: str
    shorts_url: str
    watch_url: str
    privacy_status: str


def _get_youtube_access_token(config: AppConfig) -> str:
    body = urllib.parse.urlencode(
        {
            "client_id": config.youtube_client_id,
            "client_secret": config.youtube_client_secret,
            "refresh_token": config.youtube_refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"YouTube OAuth token refresh failed (HTTP {exc.code}): {err_body}") from exc

    token = data.get("access_token")
    if not token:
        raise RuntimeError(f"YouTube OAuth response missing access_token: {data}")
    return token


def _initiate_resumable_upload(
    access_token: str,
    metadata: dict,
    video_size: int,
) -> str:
    url = (
        "https://www.googleapis.com/upload/youtube/v3/videos"
        "?uploadType=resumable&part=snippet,status"
    )
    meta_bytes = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=meta_bytes,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(video_size),
            "X-Upload-Content-Type": "video/mp4",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            upload_url = resp.headers.get("Location") or resp.headers.get("location")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"YouTube upload init failed (HTTP {exc.code}): {err_body}") from exc

    if not upload_url:
        raise RuntimeError("YouTube resumable upload response did not include Location header.")
    return upload_url


def _upload_video_bytes(upload_url: str, video_bytes: bytes) -> dict:
    req = urllib.request.Request(
        upload_url,
        data=video_bytes,
        headers={
            "Content-Type": "video/mp4",
            "Content-Length": str(len(video_bytes)),
        },
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=240) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"YouTube video upload failed (HTTP {exc.code}): {err_body}") from exc


def _try_upload_thumbnail(access_token: str, video_id: str, cover_path: Path) -> None:
    if not cover_path.exists():
        return
    img_bytes = cover_path.read_bytes()
    url = f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={urllib.parse.quote(video_id)}"
    req = urllib.request.Request(
        url,
        data=img_bytes,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "image/jpeg",
            "Content-Length": str(len(img_bytes)),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45):
            logger.info("Uploaded custom thumbnail for YouTube video %s.", video_id)
    except urllib.error.HTTPError as exc:
        # Unverified channels return 403 for custom thumbnails; don't fail the upload itself.
        logger.warning(
            "Skipping custom YouTube thumbnail for %s (HTTP %d — channel may not have custom thumbnails enabled).",
            video_id,
            exc.code,
        )


def upload_to_youtube_shorts(
    video_path: Path,
    publish_copy: PublishCopy,
    config: AppConfig,
    cover_path: Path | None = None,
) -> YouTubeUploadResult | None:
    """Upload MP4 to YouTube Shorts. Returns result or None if credentials aren't configured."""
    if not (
        config.youtube_client_id
        and config.youtube_client_secret
        and config.youtube_refresh_token
    ):
        logger.info(
            "YouTube OAuth secrets not configured (YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / "
            "YOUTUBE_REFRESH_TOKEN). Skipping YouTube Shorts auto-upload."
        )
        return None

    if not video_path.exists():
        raise FileNotFoundError(f"Video file not found for YouTube upload: {video_path}")

    video_bytes = video_path.read_bytes()
    access_token = _get_youtube_access_token(config)

    title = publish_copy.youtube_title.strip()
    if "#shorts" not in title.lower():
        title = f"{title[:88]} #Shorts"
    title = title[:100]

    metadata = {
        "snippet": {
            "title": title,
            "description": publish_copy.youtube_description,
            "tags": publish_copy.youtube_tags[:15],
            "categoryId": "28",  # Science & Technology
            "defaultLanguage": "zh-CN",
            "defaultAudioLanguage": "zh-CN",
        },
        "status": {
            "privacyStatus": config.youtube_privacy_status,
            "selfDeclaredMadeForKids": False,
        },
    }

    logger.info(
        "Uploading %s (%.2f MB) to YouTube Shorts (privacy=%s)...",
        video_path.name,
        len(video_bytes) / (1024 * 1024),
        config.youtube_privacy_status,
    )
    upload_url = _initiate_resumable_upload(access_token, metadata, len(video_bytes))
    resp = _upload_video_bytes(upload_url, video_bytes)
    video_id = resp.get("id", "")
    if not video_id:
        raise RuntimeError(f"YouTube upload response missing video id: {resp}")

    if cover_path is not None:
        _try_upload_thumbnail(access_token, video_id, cover_path)

    result = YouTubeUploadResult(
        video_id=video_id,
        shorts_url=f"https://www.youtube.com/shorts/{video_id}",
        watch_url=f"https://youtu.be/{video_id}",
        privacy_status=config.youtube_privacy_status,
    )
    logger.info("YouTube Shorts published: %s", result.shorts_url)
    return result
