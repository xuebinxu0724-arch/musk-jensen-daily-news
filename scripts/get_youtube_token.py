#!/usr/bin/env python3
"""One-time local helper to obtain a YouTube Data API v3 OAuth2 refresh token.

Zero third-party dependencies (pure Python 3 stdlib).
Usage:
    python3 scripts/get_youtube_token.py --client-id YOUR_ID --client-secret YOUR_SECRET
"""

from __future__ import annotations

import argparse
import http.server
import json
import threading
import urllib.parse
import urllib.request
import webbrowser

SCOPE = "https://www.googleapis.com/auth/youtube.upload"


def main() -> None:
    parser = argparse.ArgumentParser(description="Obtain YouTube OAuth2 refresh_token.")
    parser.add_argument("--client-id", required=True, help="Google OAuth2 Desktop Client ID")
    parser.add_argument("--client-secret", required=True, help="Google OAuth2 Desktop Client Secret")
    parser.add_argument("--port", type=int, default=8765, help="Local callback port (default: 8765)")
    args = parser.parse_args()

    redirect_uri = f"http://127.0.0.1:{args.port}/callback"
    auth_params = urllib.parse.urlencode(
        {
            "client_id": args.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "access_type": "offline",
            "prompt": "consent",
        }
    )
    auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{auth_params}"

    result: dict[str, str] = {}
    done = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if "code" in qs:
                result["code"] = qs["code"][0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<h2>授权成功！请回到终端复制 refresh_token。</h2>".encode("utf-8"))
            else:
                result["error"] = qs.get("error", ["unknown"])[0]
                self.send_response(400)
                self.end_headers()
            done.set()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = http.server.HTTPServer(("127.0.0.1", args.port), CallbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    print("\n请在浏览器中完成 YouTube 账号授权：\n")
    print(auth_url)
    print()
    webbrowser.open(auth_url)

    done.wait(timeout=300)
    server.shutdown()

    if "code" not in result:
        raise SystemExit(f"授权未完成: {result.get('error', 'timeout')}")

    token_body = urllib.parse.urlencode(
        {
            "code": result["code"],
            "client_id": args.client_id,
            "client_secret": args.client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=token_body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    refresh_token = data.get("refresh_token")
    if not refresh_token:
        raise SystemExit(f"未返回 refresh_token（请确保 prompt=consent 且应用处于测试/正式状态）: {data}")

    print("\n=== 成功获取！请将以下 3 项填入 GitHub Repository Secrets ===")
    print(f"YOUTUBE_CLIENT_ID     = {args.client_id}")
    print(f"YOUTUBE_CLIENT_SECRET = {args.client_secret}")
    print(f"YOUTUBE_REFRESH_TOKEN = {refresh_token}")


if __name__ == "__main__":
    main()
