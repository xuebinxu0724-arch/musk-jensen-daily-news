"""SMTP email sender with lightweight Markdown-to-HTML rendering."""

from __future__ import annotations

import html
import logging
import re
import smtplib
import ssl
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from .config import AppConfig

logger = logging.getLogger(__name__)

_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)")
_CODE_RE = re.compile(r"`([^`]+)`")


def _inline_markdown_to_html(text: str) -> str:
    escaped = html.escape(text)
    escaped = _CODE_RE.sub(
        r'<code style="background:#f3f4f6;padding:1px 5px;border-radius:4px;font-size:0.9em;">\1</code>',
        escaped,
    )
    escaped = _LINK_RE.sub(
        r'<a href="\2" style="color:#2563eb;text-decoration:none;" target="_blank">\1</a>',
        escaped,
    )
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)
    return escaped


def markdown_to_html(md_text: str) -> str:
    """Convert common Markdown constructs into clean, email-safe HTML."""
    out: list[str] = []
    in_list = False
    in_code = False
    code_lines: list[str] = []

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            close_list()
            if in_code:
                escaped_code = html.escape("\n".join(code_lines))
                out.append(
                    '<pre style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;'
                    'padding:14px 16px;white-space:pre-wrap;word-break:break-word;'
                    'font-family:-apple-system,BlinkMacSystemFont,PingFang SC,sans-serif;'
                    f'font-size:14px;line-height:1.65;color:#0f172a;">{escaped_code}</pre>'
                )
                code_lines = []
                in_code = False
            else:
                in_code = True
                code_lines = []
            continue

        if in_code:
            code_lines.append(raw_line)
            continue

        if not line:
            close_list()
            continue

        if line == "---":
            close_list()
            out.append('<hr style="border:none;border-top:1px solid #e5e7eb;margin:18px 0;" />')
            continue

        if line.startswith("### "):
            close_list()
            out.append(
                f'<h3 style="color:#1f2937;margin:16px 0 8px;font-size:16px;">'
                f"{_inline_markdown_to_html(line[4:])}</h3>"
            )
            continue

        if line.startswith("## "):
            close_list()
            out.append(
                f'<h2 style="color:#111827;margin:20px 0 10px;font-size:18px;'
                f'border-bottom:1px solid #e5e7eb;padding-bottom:6px;">'
                f"{_inline_markdown_to_html(line[3:])}</h2>"
            )
            continue

        if line.startswith("# "):
            close_list()
            out.append(
                f'<h1 style="color:#0f172a;margin:0 0 14px;font-size:22px;">'
                f"{_inline_markdown_to_html(line[2:])}</h1>"
            )
            continue

        if line.startswith("> "):
            close_list()
            out.append(
                '<blockquote style="margin:12px 0;padding:10px 14px;background:#f8fafc;'
                'border-left:4px solid #3b82f6;color:#334155;">'
                f"{_inline_markdown_to_html(line[2:])}</blockquote>"
            )
            continue

        if line.startswith("- ") or line.startswith("* "):
            if not in_list:
                out.append('<ul style="padding-left:20px;margin:8px 0;">')
                in_list = True
            out.append(
                f'<li style="margin:6px 0;line-height:1.6;">'
                f"{_inline_markdown_to_html(line[2:])}</li>"
            )
            continue

        close_list()
        out.append(
            f'<p style="margin:8px 0;line-height:1.65;">{_inline_markdown_to_html(line)}</p>'
        )

    close_list()
    body = "\n".join(out)
    return (
        "<!DOCTYPE html><html><body "
        'style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,PingFang SC,'
        'Microsoft YaHei,sans-serif;color:#1f2937;max-width:760px;margin:0 auto;padding:20px;'
        'background:#ffffff;">'
        f"{body}"
        "</body></html>"
    )


def send_email_report(
    subject: str,
    markdown_content: str,
    config: AppConfig,
) -> bool:
    """Send the daily report email via SMTP. Returns True if sent, False if skipped."""
    if not (config.smtp_host and config.smtp_user and config.smtp_pass and config.email_to):
        logger.warning(
            "SMTP configuration incomplete (need SMTP_HOST, SMTP_USER, SMTP_PASS, EMAIL_TO). "
            "Skipping email delivery."
        )
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = str(Header(subject, "utf-8"))
    msg["From"] = config.email_from or config.smtp_user
    msg["To"] = ", ".join(config.email_to)

    msg.attach(MIMEText(markdown_content, "plain", "utf-8"))
    msg.attach(MIMEText(markdown_to_html(markdown_content), "html", "utf-8"))

    context = ssl.create_default_context()
    if config.smtp_port == 465:
        with smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=30, context=context) as server:
            server.login(config.smtp_user, config.smtp_pass)
            server.sendmail(config.smtp_user, config.email_to, msg.as_string())
    else:
        with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=30) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(config.smtp_user, config.smtp_pass)
            server.sendmail(config.smtp_user, config.email_to, msg.as_string())

    logger.info("Email report sent to %s via %s:%d", config.email_to, config.smtp_host, config.smtp_port)
    return True
