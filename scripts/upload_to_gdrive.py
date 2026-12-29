#!/usr/bin/env python3
"""Upload Silicon Valley AI daily files (MP4, JPG, Markdown) to Google Drive via Drive API v3.

Pure Python 3 standard library (OAuth2 refresh token + Resumable Upload API).
If a file with the same name already exists inside the target folder, updates it in-place
so re-runs never create duplicate files.

Environment variables:
  - GDRIVE_CLIENT_ID
  - GDRIVE_CLIENT_SECRET
  - GDRIVE_REFRESH_TOKEN
  - GDRIVE_SILICON_VALLEY_FOLDER_ID (optional, defaults to 硅谷AI前沿每日情报/ folder ID)
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_FOLDER_ID = "1jiGTzGnYIgkicdyuo6xFXWHZsOtFADPA"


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
        raise RuntimeError(f"Google Drive OAuth refresh failed (HTTP {exc.code}): {err_body}") from exc

    token = data.get("access_token")
    if not token:
        raise RuntimeError(f"Google Drive OAuth response missing access_token: {data}")
    return token


def find_existing_file_id(
    access_token: str,
    filename: str,
    folder_id: str,
    is_folder: bool = False,
) -> str | None:
    safe_name = filename.replace("\\", "\\\\").replace("'", "\\'")
    q = f"name = '{safe_name}' and '{folder_id}' in parents and trashed = false"
    if is_folder:
        q += " and mimeType = 'application/vnd.google-apps.folder'"
    params = urllib.parse.urlencode({"q": q, "fields": "files(id,name)", "pageSize": "5"})
    url = f"https://www.googleapis.com/drive/v3/files?{params}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {access_token}"}, method="GET")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    files = data.get("files") or []
    return files[0]["id"] if files else None


def ensure_subfolder(access_token: str, subfolder_name: str, parent_id: str) -> str:
    existing_id = find_existing_file_id(access_token, subfolder_name, parent_id, is_folder=True)
    if existing_id:
        return existing_id
    payload = json.dumps(
        {
            "name": subfolder_name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent_id],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://www.googleapis.com/drive/v3/files?fields=id,name",
        data=payload,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        created = json.loads(resp.read().decode("utf-8"))
    return created["id"]


def guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".mp4":
        return "video/mp4"
    if ext in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    if ext == ".md":
        return "text/markdown"
    if ext == ".txt":
        return "text/plain; charset=utf-8"
    if ext == ".json":
        return "application/json"
    if ext == ".m4a":
        return "audio/mp4"
    if ext == ".mp3":
        return "audio/mpeg"
    if ext == ".wav":
        return "audio/wav"
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def upload_file_resumable(access_token: str, local_path: Path, folder_id: str) -> dict:
    filename = local_path.name
    content_bytes = local_path.read_bytes()
    content_mime = guess_mime(local_path)
    existing_id = find_existing_file_id(access_token, filename, folder_id)

    metadata: dict = {"name": filename}
    if existing_id:
        init_url = (
            f"https://www.googleapis.com/upload/drive/v3/files/{existing_id}"
            "?uploadType=resumable&fields=id,name,webViewLink"
        )
        init_method = "PATCH"
    else:
        metadata["parents"] = [folder_id]
        init_url = (
            "https://www.googleapis.com/upload/drive/v3/files"
            "?uploadType=resumable&fields=id,name,webViewLink"
        )
        init_method = "POST"

    meta_bytes = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    init_req = urllib.request.Request(
        init_url,
        data=meta_bytes,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": content_mime,
            "X-Upload-Content-Length": str(len(content_bytes)),
        },
        method=init_method,
    )
    try:
        with urllib.request.urlopen(init_req, timeout=45) as resp:
            upload_url = resp.headers.get("Location") or resp.headers.get("location")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Drive resumable init failed for {filename} (HTTP {exc.code}): {err_body}") from exc

    if not upload_url:
        raise RuntimeError(f"Drive resumable init missing Location header for {filename}")

    put_req = urllib.request.Request(
        upload_url,
        data=content_bytes,
        headers={
            "Content-Type": content_mime,
            "Content-Length": str(len(content_bytes)),
        },
        method="PUT",
    )
    try:
        with urllib.request.urlopen(put_req, timeout=300) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Drive upload failed for {filename} (HTTP {exc.code}): {err_body}") from exc


def upload_directory(access_token: str, local_dir: Path, parent_folder_id: str) -> list[dict]:
    """Ensure a matching subfolder on Drive and upload all files inside local_dir."""
    sub_id = ensure_subfolder(access_token, local_dir.name, parent_folder_id)
    print(f"Using Google Drive subfolder '{local_dir.name}' (ID: {sub_id})")
    uploaded: list[dict] = []
    for child in sorted(local_dir.iterdir()):
        if child.is_dir():
            uploaded.extend(upload_directory(access_token, child, sub_id))
        elif child.is_file():
            print(
                f"Uploading {local_dir.name}/{child.name} "
                f"({child.stat().st_size / 1048576:.2f} MB) to Drive folder {sub_id}..."
            )
            res = upload_file_resumable(access_token, child, sub_id)
            uploaded.append(res)
            print(
                f"  -> Uploaded: {local_dir.name}/{res.get('name')} "
                f"(ID: {res.get('id')}) {res.get('webViewLink', '')}"
            )
    return uploaded


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload files or directories to Google Drive folder via OAuth2.")
    parser.add_argument("--folder-id", default="", help="Target Google Drive parent folder ID")
    parser.add_argument("--subfolder", default="", help="Optional subfolder name (e.g. YYYY-MM-DD) inside target folder")
    parser.add_argument("files", nargs="+", help="Local file or directory paths to upload")
    args = parser.parse_args()

    client_id = os.environ.get("GDRIVE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GDRIVE_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("GDRIVE_REFRESH_TOKEN", "").strip()
    if not (client_id and client_secret and refresh_token):
        print(
            "Skipping Google Drive sync: GDRIVE_CLIENT_ID / GDRIVE_CLIENT_SECRET / "
            "GDRIVE_REFRESH_TOKEN secrets are not configured yet.",
            file=sys.stderr,
        )
        return

    parent_folder_id = (
        args.folder_id.strip()
        or os.environ.get("GDRIVE_SILICON_VALLEY_FOLDER_ID", "").strip()
        or DEFAULT_FOLDER_ID
    )

    access_token = get_access_token(client_id, client_secret, refresh_token)
    subfolder_name = args.subfolder.strip()
    target_folder_id = (
        ensure_subfolder(access_token, subfolder_name, parent_folder_id)
        if subfolder_name
        else parent_folder_id
    )
    if subfolder_name:
        print(f"Using Google Drive daily subfolder '{subfolder_name}' (ID: {target_folder_id})")

    results = []
    for raw_path in args.files:
        p = Path(raw_path)
        if p.is_dir():
            results.extend(upload_directory(access_token, p, target_folder_id))
            continue
        if not p.is_file():
            print(f"Warning: file not found, skipping: {p}", file=sys.stderr)
            continue
        print(f"Uploading {p.name} ({p.stat().st_size / 1048576:.2f} MB) to Drive folder {target_folder_id}...")
        res = upload_file_resumable(access_token, p, target_folder_id)
        results.append(res)
        print(f"  -> Uploaded: {res.get('name')} (ID: {res.get('id')}) {res.get('webViewLink', '')}")

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if summary_path and results:
        label = f"硅谷AI前沿每日情报/{subfolder_name}" if subfolder_name else "硅谷AI前沿每日情报/"
        with open(summary_path, "a", encoding="utf-8") as sf:
            sf.write(f"\n## Google Drive 同步成功（{label}）\n\n")
            sf.write(f"- **目录链接**：https://drive.google.com/drive/folders/{target_folder_id}\n")
            for res in results:
                sf.write(f"- **{res.get('name')}**：{res.get('webViewLink', res.get('id'))}\n")


if __name__ == "__main__":
    main()
