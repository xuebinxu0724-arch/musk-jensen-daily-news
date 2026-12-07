#!/usr/bin/env python3
"""Publish a rendered 9:16 vertical MP4 short video to YouTube Shorts via YouTube Data API v3.

Pure Python 3 standard library (OAuth2 refresh token + Resumable Upload API).
Reads credentials from environment variables:
  - YOUTUBE_CLIENT_ID
  - YOUTUBE_CLIENT_SECRET
  - YOUTUBE_REFRESH_TOKEN
  - YOUTUBE_PRIVACY_STATUS (optional, default: public)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def get_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    body = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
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
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"YouTube OAuth token refresh failed (HTTP {exc.code}): {err_body}") from exc

    token = data.get("access_token")
    if not token:
        raise RuntimeError(f"YouTube OAuth response missing access_token: {data}")
    return token


def initiate_resumable_upload(access_token: str, metadata: dict, video_size: int) -> str:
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
        raise RuntimeError("YouTube resumable upload response missing Location header.")
    return upload_url


def upload_video_bytes(upload_url: str, video_bytes: bytes) -> dict:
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
        with urllib.request.urlopen(req, timeout=300) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"YouTube video upload failed (HTTP {exc.code}): {err_body}") from exc


def try_upload_thumbnail(access_token: str, video_id: str, cover_path: Path) -> bool:
    if not cover_path.exists():
        return False
    img_bytes = cover_path.read_bytes()
    mime = "image/png" if cover_path.suffix.lower() == ".png" else "image/jpeg"
    url = f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={urllib.parse.quote(video_id)}"
    req = urllib.request.Request(
        url,
        data=img_bytes,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": mime,
            "Content-Length": str(len(img_bytes)),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45):
            print(f"Uploaded custom thumbnail for video {video_id}.")
            return True
    except urllib.error.HTTPError as exc:
        print(
            f"Warning: custom thumbnail skipped for {video_id} (HTTP {exc.code}).",
            file=sys.stderr,
        )
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload MP4 video to YouTube Shorts.")
    parser.add_argument("--video", required=True, help="Path to local MP4 file")
    parser.add_argument("--meta", required=True, help="Path to JSON metadata file")
    parser.add_argument("--cover", default="", help="Optional path to JPG/PNG thumbnail")
    parser.add_argument("--privacy", default="", help="Optional privacy override (public|unlisted|private)")
    args = parser.parse_args()

    client_id = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN", "").strip()
    if not (client_id and client_secret and refresh_token):
        raise SystemExit(
            "Missing YouTube OAuth secrets: YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / YOUTUBE_REFRESH_TOKEN."
        )

    video_path = Path(args.video)
    meta_path = Path(args.meta)
    if not video_path.exists():
        raise SystemExit(f"Video file not found: {video_path}")
    if not meta_path.exists():
        raise SystemExit(f"Metadata file not found: {meta_path}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    title = str(meta.get("title", "硅谷 AI 前沿每日情报")).strip()
    if "#shorts" not in title.lower():
        title = f"{title[:90]} #Shorts"
    title = title[:100]

    description = str(meta.get("description", "")).strip()
    tags = [str(t).strip() for t in meta.get("tags", []) if str(t).strip()][:15]
    privacy = (
        args.privacy.strip()
        or str(meta.get("privacy_status", "")).strip()
        or os.environ.get("YOUTUBE_PRIVACY_STATUS", "").strip()
        or "public"
    )
    if privacy not in {"public", "unlisted", "private"}:
        privacy = "public"

    video_bytes = video_path.read_bytes()
    print(f"Refreshing YouTube OAuth token and uploading {video_path.name} ({len(video_bytes)/1048576:.2f} MB, privacy={privacy})...")
    access_token = get_access_token(client_id, client_secret, refresh_token)

    payload = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": "28",  # Science & Technology
            "defaultLanguage": "zh-CN",
            "defaultAudioLanguage": "zh-CN",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    upload_url = initiate_resumable_upload(access_token, payload, len(video_bytes))
    resp = upload_video_bytes(upload_url, video_bytes)
    video_id = resp.get("id", "")
    if not video_id:
        raise RuntimeError(f"YouTube upload response missing video id: {resp}")

    thumb_ok = False
    if args.cover:
        thumb_ok = try_upload_thumbnail(access_token, video_id, Path(args.cover))

    shorts_url = f"https://www.youtube.com/shorts/{video_id}"
    watch_url = f"https://youtu.be/{video_id}"
    result = {
        "video_id": video_id,
        "shorts_url": shorts_url,
        "watch_url": watch_url,
        "privacy_status": privacy,
        "thumbnail_uploaded": thumb_ok,
        "title": title,
    }
    print("YOUTUBE_UPLOAD_RESULT=" + json.dumps(result, ensure_ascii=False))

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as sf:
            sf.write(
                f"## YouTube Shorts 发布成功\n\n"
                f"- **标题**：{title}\n"
                f"- **隐私状态**：`{privacy}`\n"
                f"- **Shorts 链接**：{shorts_url}\n"
                f"- **完整播放链接**：{watch_url}\n"
            )


if __name__ == "__main__":
    main()
