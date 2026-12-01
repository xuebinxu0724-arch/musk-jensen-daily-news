"""Upload daily Markdown reports to Google Drive.

Supports two authentication modes suitable for personal Google Drive:
1. Google Apps Script Web App webhook (GDRIVE_WEBHOOK_URL + optional GDRIVE_WEBHOOK_SECRET)
2. Google Drive API v3 via OAuth2 refresh token
   (GDRIVE_CLIENT_ID + GDRIVE_CLIENT_SECRET + GDRIVE_REFRESH_TOKEN)
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .config import AppConfig

logger = logging.getLogger(__name__)


def _strip_html_for_log(raw: str) -> str:
    import re

    no_style = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.IGNORECASE | re.DOTALL)
    no_tags = re.sub(r"<[^>]+>", " ", no_style)
    return " ".join(no_tags.split())[:300]


def _upload_via_webhook(
    filename: str,
    content: str,
    config: AppConfig,
) -> dict:
    url = config.gdrive_webhook_url
    is_apps_script = url.startswith("https://script.google.com/macros/s/")
    ends_exec = url.endswith("/exec")
    ends_dev = url.endswith("/dev")
    logger.info(
        "Webhook URL format check: apps_script_prefix=%s, ends_with_exec=%s, ends_with_dev=%s",
        is_apps_script,
        ends_exec,
        ends_dev,
    )

    payload = {
        "filename": filename,
        "content": content,
        "folderId": config.gdrive_folder_id,
        "secret": config.gdrive_webhook_secret,
        "asGoogleDoc": config.gdrive_upload_as_doc,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "MuskJensenDailyNewsBot/1.0",
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
    try:
        with opener.open(req, timeout=45) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
    except urllib.error.HTTPError as exc:
        body_snippet = ""
        try:
            body_snippet = _strip_html_for_log(exc.read().decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            pass
        hint = ""
        if exc.code == 403:
            hint = (
                " (Check that Apps Script Web App 'Who has access' is set to 'Anyone' "
                "and GDRIVE_WEBHOOK_URL ends with '/exec')"
            )
        raise RuntimeError(f"HTTP {exc.code} {exc.reason}{hint} | response={body_snippet}") from exc
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = {"raw": raw}
    if isinstance(parsed, dict) and parsed.get("ok") is False:
        raise RuntimeError(f"Google Apps Script webhook error: {parsed.get('error', parsed)}")
    return parsed


def _get_oauth_access_token(config: AppConfig) -> str:
    body = urllib.parse.urlencode(
        {
            "client_id": config.gdrive_client_id,
            "client_secret": config.gdrive_client_secret,
            "refresh_token": config.gdrive_refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    token = data.get("access_token")
    if not token:
        raise RuntimeError(f"Failed to obtain Google OAuth access token: {data}")
    return token


def _find_existing_file_id(
    access_token: str,
    filename: str,
    folder_id: str,
) -> str | None:
    safe_name = filename.replace("\\", "\\\\").replace("'", "\\'")
    q = f"name = '{safe_name}' and '{folder_id}' in parents and trashed = false"
    params = urllib.parse.urlencode({"q": q, "fields": "files(id,name)", "pageSize": "5"})
    url = f"https://www.googleapis.com/drive/v3/files?{params}"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {access_token}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    files = data.get("files") or []
    return files[0]["id"] if files else None


def _build_multipart_related(
    metadata: dict,
    content_bytes: bytes,
    content_mime: str,
) -> tuple[bytes, str]:
    boundary = f"boundary_{uuid.uuid4().hex}"
    meta_json = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    parts = [
        f"--{boundary}\r\n".encode("utf-8"),
        b"Content-Type: application/json; charset=UTF-8\r\n\r\n",
        meta_json,
        b"\r\n",
        f"--{boundary}\r\n".encode("utf-8"),
        f"Content-Type: {content_mime}; charset=UTF-8\r\n\r\n".encode("utf-8"),
        content_bytes,
        b"\r\n",
        f"--{boundary}--\r\n".encode("utf-8"),
    ]
    return b"".join(parts), boundary


def _upload_via_oauth(
    filename: str,
    content: str,
    config: AppConfig,
) -> dict:
    if not config.gdrive_folder_id:
        raise RuntimeError("GDRIVE_FOLDER_ID is required for OAuth Google Drive upload.")

    access_token = _get_oauth_access_token(config)
    existing_id = _find_existing_file_id(access_token, filename, config.gdrive_folder_id)

    metadata: dict = {"name": filename}
    if config.gdrive_upload_as_doc:
        metadata["mimeType"] = "application/vnd.google-apps.document"
    if not existing_id:
        metadata["parents"] = [config.gdrive_folder_id]

    body, boundary = _build_multipart_related(
        metadata=metadata,
        content_bytes=content.encode("utf-8"),
        content_mime="text/markdown",
    )

    if existing_id:
        url = (
            f"https://www.googleapis.com/upload/drive/v3/files/{existing_id}"
            "?uploadType=multipart&fields=id,name,webViewLink"
        )
        method = "PATCH"
    else:
        url = (
            "https://www.googleapis.com/upload/drive/v3/files"
            "?uploadType=multipart&fields=id,name,webViewLink"
        )
        method = "POST"

    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        },
        method=method,
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode("utf-8"))


def upload_report_to_gdrive(
    filename: str,
    content: str,
    config: AppConfig,
) -> bool:
    """Upload report to Google Drive. Returns True if uploaded, False if skipped."""
    if config.gdrive_webhook_url:
        logger.info("Uploading %s to Google Drive via Apps Script webhook...", filename)
        result = _upload_via_webhook(filename, content, config)
        logger.info("Google Drive webhook upload succeeded: %s", result)
        return True

    if config.gdrive_client_id and config.gdrive_client_secret and config.gdrive_refresh_token:
        logger.info("Uploading %s to Google Drive via OAuth2 API...", filename)
        result = _upload_via_oauth(filename, content, config)
        logger.info("Google Drive OAuth upload succeeded: %s", result)
        return True

    logger.warning(
        "Google Drive credentials not configured (set GDRIVE_WEBHOOK_URL or "
        "GDRIVE_CLIENT_ID/GDRIVE_CLIENT_SECRET/GDRIVE_REFRESH_TOKEN). Skipping Drive upload."
    )
    return False
