#!/usr/bin/env python3
"""Exact-time Beijing scheduler helper for triggering GitHub Actions workflows from the HK server.

Designed to run via cron on the always-on Hong Kong Aliyun server so daily workflows trigger
right on schedule (Beijing 16:00 / 17:00 / 18:00) without GitHub Actions free-tier cron delays.

Features:
- Pure Python 3 standard library (no third-party packages required)
- Idempotent guard: skips dispatch if today's archive file already exists on main OR if a run
  for the workflow is already queued / in_progress / waiting (override with --force)
- Automatic retries on transient network / 5xx errors
- Reads GH_PAT from environment or /opt/daily-news-trigger/.env
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ_BEIJING = ZoneInfo("Asia/Shanghai")
DEFAULT_REPO = "xuebinxu0724-arch/musk-jensen-daily-news"
DEFAULT_REF = "main"
DEFAULT_ENV_FILE = "/opt/daily-news-trigger/.env"
GITHUB_API_BASE = "https://api.github.com"

WORKFLOWS: dict[str, dict[str, str]] = {
    "daily-news": {
        "file": "daily-news.yml",
        "date_input": "date",
        "archive_template": "reports/{date}.md",
        "label": "马斯克 & 黄仁勋每日简报 (16:00)",
    },
    "silicon-valley-ai": {
        "file": "silicon-valley-ai-daily.yml",
        "date_input": "report_date",
        "archive_template": "reports/silicon-valley-ai-{date}.md",
        "label": "硅谷 AI 每日视频 & Shorts (17:00)",
    },
    "global-top10": {
        "file": "global-daily-top10.yml",
        "date_input": "report_date",
        "archive_template": "reports/global-daily-top10-{date}.md",
        "label": "全球 & 社会热点 Top 10 日报 (18:00)",
    },
}

ACTIVE_RUN_STATUSES = {"queued", "in_progress", "waiting", "pending", "requested"}


def now_bj_str() -> str:
    return datetime.now(TZ_BEIJING).strftime("%Y-%m-%d %H:%M:%S CST")


def log(msg: str) -> None:
    print(f"[{now_bj_str()}] {msg}", flush=True)


def load_env_file(path: str | Path) -> dict[str, str]:
    env_path = Path(path)
    loaded: dict[str, str] = {}
    if not env_path.is_file():
        return loaded
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            loaded[key] = val
    return loaded


def resolve_token(env_file: str = DEFAULT_ENV_FILE) -> str:
    token = os.environ.get("GH_PAT", "").strip()
    if token:
        return token
    file_env = load_env_file(env_file)
    return file_env.get("GH_PAT", "").strip()


def github_request(
    method: str,
    path: str,
    token: str,
    payload: dict | None = None,
    timeout: int = 20,
    retries: int = 3,
    retry_delay: float = 15.0,
) -> tuple[int, str]:
    url = f"{GITHUB_API_BASE}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "hk-daily-news-trigger/1.0",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"

    last_err: Exception | None = None
    for attempt in range(1, max(1, retries) + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code >= 500 and attempt < retries:
                log(f"GitHub API HTTP {exc.code} on {method} {path}; retrying ({attempt}/{retries})...")
                time.sleep(retry_delay)
                continue
            return exc.code, body
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            if attempt < retries:
                log(f"Network error on {method} {path}: {exc}; retrying ({attempt}/{retries})...")
                time.sleep(retry_delay)
                continue
            raise RuntimeError(f"Network error calling {method} {path}: {exc}") from exc

    raise RuntimeError(f"Failed calling {method} {path}: {last_err}")


def archive_exists(repo: str, ref: str, archive_path: str, token: str) -> bool:
    encoded_path = urllib.parse.quote(archive_path, safe="/")
    status, _ = github_request(
        "GET",
        f"/repos/{repo}/contents/{encoded_path}?ref={urllib.parse.quote(ref)}",
        token,
        retries=2,
        retry_delay=5.0,
    )
    if status == 200:
        return True
    if status == 404:
        return False
    log(f"Warning: contents check for {archive_path} returned HTTP {status}; proceeding cautiously.")
    return False


def find_active_run_id(repo: str, workflow_file: str, token: str) -> int | None:
    status, body = github_request(
        "GET",
        f"/repos/{repo}/actions/workflows/{workflow_file}/runs?per_page=5",
        token,
        retries=2,
        retry_delay=5.0,
    )
    if status != 200:
        log(f"Warning: workflow runs check returned HTTP {status}; proceeding cautiously.")
        return None
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return None
    for run in parsed.get("workflow_runs") or []:
        if str(run.get("status") or "").lower() in ACTIVE_RUN_STATUSES:
            return int(run.get("id") or 0)
    return None


def trigger_workflow(
    workflow_key: str,
    *,
    token: str,
    repo: str = DEFAULT_REPO,
    ref: str = DEFAULT_REF,
    report_date: str | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> str:
    if workflow_key not in WORKFLOWS:
        raise ValueError(f"Unknown workflow key: {workflow_key}. Choices: {', '.join(WORKFLOWS)}")

    cfg = WORKFLOWS[workflow_key]
    target_date = (report_date or "").strip() or datetime.now(TZ_BEIJING).strftime("%Y-%m-%d")
    wf_file = cfg["file"]
    archive_path = cfg["archive_template"].format(date=target_date)

    log(f"Checking {workflow_key} ({wf_file}) for Beijing date {target_date}...")

    if not force:
        if archive_exists(repo, ref, archive_path, token):
            log(f"SKIP: archive already exists on {ref}: {archive_path}")
            return "skipped_archived"
        active_id = find_active_run_id(repo, wf_file, token)
        if active_id is not None:
            log(f"SKIP: workflow {wf_file} already has active run #{active_id}")
            return "skipped_active"

    payload = {
        "ref": ref,
        "inputs": {
            cfg["date_input"]: target_date,
        },
    }

    if dry_run:
        log(f"DRY-RUN: would POST /repos/{repo}/actions/workflows/{wf_file}/dispatches payload={json.dumps(payload)}")
        return "dry_run"

    status, body = github_request(
        "POST",
        f"/repos/{repo}/actions/workflows/{wf_file}/dispatches",
        token,
        payload=payload,
        retries=3,
        retry_delay=15.0,
    )
    if status == 204:
        log(f"OK: dispatched {wf_file} for {target_date} (HTTP 204)")
        return "dispatched"

    raise RuntimeError(f"Failed to dispatch {wf_file}: HTTP {status} {body[:300]}")


def check_token_and_workflows(token: str, repo: str = DEFAULT_REPO) -> bool:
    status, body = github_request("GET", f"/repos/{repo}/actions/workflows", token, retries=2, retry_delay=3.0)
    if status != 200:
        log(f"ERROR: Token check failed (HTTP {status}): {body[:300]}")
        return False
    parsed = json.loads(body)
    found = {Path(w.get("path", "")).name: w.get("state") for w in parsed.get("workflows") or []}
    all_ok = True
    for key, cfg in WORKFLOWS.items():
        wf_file = cfg["file"]
        state = found.get(wf_file)
        if state == "active":
            log(f"CHECK OK: {key:18s} -> {wf_file} (active)")
        else:
            log(f"CHECK WARN: {key:18s} -> {wf_file} (state={state})")
            all_ok = False
    return all_ok


def main() -> int:
    parser = argparse.ArgumentParser(description="Trigger daily GitHub Actions workflows on exact Beijing schedule.")
    parser.add_argument("--workflow", choices=sorted(WORKFLOWS.keys()), help="Workflow key to trigger")
    parser.add_argument("--date", default="", help="Override Beijing date YYYY-MM-DD (default: today in Asia/Shanghai)")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/repo")
    parser.add_argument("--ref", default=DEFAULT_REF, help="Git ref/branch")
    parser.add_argument("--env-file", default=DEFAULT_ENV_FILE, help="Path to .env file containing GH_PAT")
    parser.add_argument("--force", action="store_true", help="Dispatch even if today's archive or active run exists")
    parser.add_argument("--dry-run", action="store_true", help="Run checks without dispatching")
    parser.add_argument("--check", action="store_true", help="Verify GH_PAT and workflow visibility without dispatching")
    args = parser.parse_args()

    token = resolve_token(args.env_file)
    if not token:
        log(f"ERROR: GH_PAT not found in environment or {args.env_file}")
        return 2

    if args.check:
        ok = check_token_and_workflows(token, repo=args.repo)
        return 0 if ok else 1

    if not args.workflow:
        parser.error("--workflow is required unless --check is specified")

    try:
        trigger_workflow(
            args.workflow,
            token=token,
            repo=args.repo,
            ref=args.ref,
            report_date=args.date or None,
            force=args.force,
            dry_run=args.dry_run,
        )
        return 0
    except Exception as exc:
        log(f"ERROR: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
