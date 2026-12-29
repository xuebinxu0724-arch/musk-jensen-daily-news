#!/usr/bin/env python3
"""Automated daily Silicon Valley AI LLM research, briefing, and 60-90s video storyboard generator.

Fetches past-24h US frontier AI news via RSS feeds + Gemini API (with Google Search grounding
and automatic model fallback), with automatic fallback to an OpenAI-compatible API
(`OPENAI_API_KEY`, optional `OPENAI_BASE_URL` / `OPENAI_MODEL`) and a deterministic RSS-only
fallback if all LLM providers are unavailable (e.g., depleted prepaid credits), then writes:
  1. Markdown daily briefing (`--report-out`)
  2. Structured 60-90s vertical video storyboard JSON (`--storyboard-out`)
  3. YouTube Shorts metadata JSON (`--meta-out`)

Pure Python 3 stdlib (zero external pip dependencies).
"""

from __future__ import annotations

import argparse
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ_SHANGHAI = timezone(timedelta(hours=8))

RSS_QUERIES = [
    ("OpenAI / Anthropic", "https://news.google.com/rss/search?q=(OpenAI+OR+Anthropic+OR+Claude+OR+GPT)+AI+when:2d&hl=en-US&gl=US&ceid=US:en"),
    ("Google DeepMind / Gemini", "https://news.google.com/rss/search?q=(DeepMind+OR+Gemini+OR+\"Google+AI\")+model+when:2d&hl=en-US&gl=US&ceid=US:en"),
    ("Meta / Microsoft / xAI", "https://news.google.com/rss/search?q=(Meta+AI+OR+Llama+OR+Muse+OR+Microsoft+Copilot+OR+xAI+OR+Grok)+when:2d&hl=en-US&gl=US&ceid=US:en"),
    ("NVIDIA / AI Ecosystem", "https://news.google.com/rss/search?q=(NVIDIA+OR+Perplexity+OR+Mistral+OR+\"Hugging+Face\"+OR+Groq)+AI+when:2d&hl=en-US&gl=US&ceid=US:en"),
]

RSS_FALLBACK_ZH_QUERIES = [
    ("OpenAI / Anthropic", "https://news.google.com/rss/search?q=(OpenAI+OR+Anthropic+OR+Claude+OR+GPT)+AI+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
    ("Google DeepMind / Gemini", "https://news.google.com/rss/search?q=(DeepMind+OR+Gemini+OR+谷歌AI)+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
    ("Meta / 微软 / xAI", "https://news.google.com/rss/search?q=(Meta+AI+OR+微软+AI+OR+xAI+OR+Grok)+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
    ("英伟达 / AI 算力", "https://news.google.com/rss/search?q=(英伟达+OR+NVIDIA+OR+大模型+OR+AI芯片)+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
]


def fetch_rss_items(
    lookback_hours: int = 48,
    max_per_feed: int = 8,
    queries: list[tuple[str, str]] | None = None,
) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    seen: set[str] = set()
    items: list[dict] = []

    for group, url in (queries or RSS_QUERIES):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; SiliconValleyAIBot/1.0)"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                xml_bytes = resp.read()
            root = ET.fromstring(xml_bytes)
        except Exception as exc:
            print(f"Warning: RSS fetch failed for {group}: {exc}", file=sys.stderr)
            continue

        count = 0
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_raw = (item.findtext("pubDate") or "").strip()
            source = (item.findtext("source") or group).strip()
            if not title or not link:
                continue
            key = re.sub(r"\W+", "", title.lower())[:50]
            if key in seen:
                continue
            pub_dt = None
            if pub_raw:
                try:
                    pub_dt = email.utils.parsedate_to_datetime(pub_raw)
                    if pub_dt.tzinfo is None:
                        pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                except Exception:
                    pub_dt = None
            if pub_dt and pub_dt < cutoff:
                continue
            seen.add(key)
            items.append({
                "group": group,
                "title": title,
                "source": source,
                "published": pub_dt.astimezone(TZ_SHANGHAI).strftime("%Y-%m-%d %H:%M") if pub_dt else "recent",
                "link": link,
            })
            count += 1
            if count >= max_per_feed:
                break
    return items


def list_available_gemini_flash_models(api_key: str, exclude: set[str]) -> list[str]:
    """Query Gemini /v1beta/models to discover available generateContent flash models."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={urllib.parse.quote(api_key)}"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"Warning: could not list Gemini models for fallback: {exc}", file=sys.stderr)
        return []

    skip_tokens = ("image", "tts", "audio", "embedding", "robotics", "computer-use", "live", "omni")
    candidates: list[str] = []
    for entry in data.get("models") or []:
        methods = entry.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        name = (entry.get("name") or "").removeprefix("models/")
        lower = name.lower()
        if not name or name in exclude:
            continue
        if "gemini" not in lower or "flash" not in lower:
            continue
        if any(tok in lower for tok in skip_tokens):
            continue
        candidates.append(name)
    candidates.sort(reverse=True)
    return candidates


def call_gemini(
    api_key: str,
    prompt: str,
    *,
    use_search_grounding: bool = False,
    expect_json: bool = False,
) -> str:
    base_models = [
        "gemini-flash-lite-latest",
        "gemini-flash-latest",
        "gemini-2.5-flash-lite",
        "gemini-2.5-flash",
    ]
    discovered = list_available_gemini_flash_models(api_key, exclude=set(base_models))
    models = base_models + discovered[:2]
    last_err: Exception | None = None
    grounding_allowed = use_search_grounding and not expect_json

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
        payload: dict = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.35},
        }
        if expect_json:
            payload["generationConfig"]["responseMimeType"] = "application/json"
        if grounding_allowed:
            payload["tools"] = [{"google_search": {}}]

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        account_blocked = False
        transient_retries = 0
        max_transient_retries = 3
        while True:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
                text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
                if text:
                    grounding_used = "tools" in payload
                    print(f"Gemini succeeded with model={model} (grounding={grounding_used}, json={expect_json})")
                    return text
                break
            except urllib.error.HTTPError as exc:
                err_txt = exc.read().decode("utf-8", errors="replace")[:400]
                has_tools = "tools" in payload
                last_err = RuntimeError(f"{model} (grounding={has_tools}) HTTP {exc.code}: {err_txt}")
                print(f"Warning: {last_err}", file=sys.stderr)
                # Free-tier AI Studio keys return HTTP 429 (or 400/403) when google_search grounding has 0 quota.
                # Disable grounding for this & remaining models without consuming transient 503 retries.
                if has_tools and exc.code in {400, 403, 429}:
                    print(f"Retrying {model} without google_search grounding...", file=sys.stderr)
                    grounding_allowed = False
                    payload.pop("tools", None)
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    continue
                if expect_json and exc.code == 400 and "responseMimeType" in payload.get("generationConfig", {}):
                    payload["generationConfig"].pop("responseMimeType", None)
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    continue
                # Fast-fail when account credits are depleted or key itself is unauthorized
                if exc.code in {401, 402} or (exc.code == 403 and not has_tools):
                    account_blocked = True
                    break
                if exc.code in {429, 500, 502, 503, 504} and transient_retries < max_transient_retries:
                    delay = 3.0 * (2**transient_retries)
                    transient_retries += 1
                    time.sleep(delay)
                    continue
                break
            except Exception as exc:
                last_err = exc
                if transient_retries < max_transient_retries:
                    transient_retries += 1
                    time.sleep(2.5)
                    continue
                break
        if account_blocked:
            break
    raise RuntimeError(f"All Gemini models failed: {last_err}")


def call_openai_compatible(
    api_key: str,
    prompt: str,
    *,
    base_url: str = "https://api.openai.com/v1",
    model: str = "gpt-4o-mini",
    expect_json: bool = False,
) -> str:
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    payload: dict = {
        "model": model,
        "temperature": 0.35,
        "messages": [{"role": "user", "content": prompt}],
    }
    if expect_json:
        payload["response_format"] = {"type": "json_object"}

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_err: Exception | None = None
    for attempt in range(3):
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            choices = data.get("choices") or []
            text = (choices[0].get("message", {}).get("content") or "").strip() if choices else ""
            if text:
                print(f"OpenAI-compatible fallback succeeded with model={model} (json={expect_json})")
                return text
        except urllib.error.HTTPError as exc:
            err_txt = exc.read().decode("utf-8", errors="replace")[:400]
            last_err = RuntimeError(f"OpenAI-compatible {model} HTTP {exc.code}: {err_txt}")
            if expect_json and exc.code == 400 and "response_format" in payload:
                payload.pop("response_format", None)
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                continue
            if exc.code in {401, 402, 403}:
                break
            if exc.code in {429, 500, 502, 503, 504} and attempt < 2:
                time.sleep(2.5 * (2**attempt))
                continue
            break
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(2.0)
                continue
            break
    raise RuntimeError(f"OpenAI-compatible fallback failed: {last_err}")


def generate_with_llm(
    prompt: str,
    *,
    gemini_key: str,
    openai_key: str,
    openai_base_url: str,
    openai_model: str,
    use_search_grounding: bool = False,
    expect_json: bool = False,
) -> str | None:
    errors: list[str] = []
    if gemini_key:
        try:
            return call_gemini(
                gemini_key,
                prompt,
                use_search_grounding=use_search_grounding,
                expect_json=expect_json,
            )
        except Exception as exc:
            msg = f"Gemini unavailable: {exc}"
            print(f"::warning::{msg}", file=sys.stderr)
            errors.append(msg)

    if openai_key:
        try:
            return call_openai_compatible(
                openai_key,
                prompt,
                base_url=openai_base_url,
                model=openai_model,
                expect_json=expect_json,
            )
        except Exception as exc:
            msg = f"OpenAI-compatible fallback unavailable: {exc}"
            print(f"::warning::{msg}", file=sys.stderr)
            errors.append(msg)

    if not errors:
        print("::warning::No LLM API keys configured (GEMINI_API_KEY / OPENAI_API_KEY); falling back to RSS-only synthesis.", file=sys.stderr)
    return None


def _clean_rss_title(title: str, source: str) -> str:
    cleaned = title.strip()
    if source and cleaned.endswith(f" - {source}"):
        cleaned = cleaned[: -(len(source) + 3)].strip()
    return cleaned


def build_rss_fallback_briefing(report_date: str, rss_items: list[dict]) -> str:
    top_items = rss_items[:12]
    highlights = []
    for it in top_items[:3]:
        clean_title = _clean_rss_title(it["title"], it["source"])
        highlights.append(f"- **{it['group']}**：{clean_title}（来源：{it['source']}）")
    if not highlights:
        highlights = ["- 今日 RSS 线索暂缺，请检查网络或补充 GEMINI_API_KEY / OPENAI_API_KEY 额度后重跑。"]

    sections: dict[str, list[str]] = {
        "models": [],
        "voices": [],
        "business": [],
    }
    for idx, it in enumerate(top_items):
        clean_title = _clean_rss_title(it["title"], it["source"])
        line = f"- **[{it['group']}]** {clean_title}。信源：[{it['source']}]({it['link']})（{it['published']}）"
        if idx < 4:
            sections["models"].append(line)
        elif idx < 8:
            sections["voices"].append(line)
        else:
            sections["business"].append(line)

    def _join_or_empty(lines: list[str]) -> str:
        return "\n".join(lines) if lines else "- （本日该板块暂无额外 RSS 增补线索）"

    return (
        f"# 🤖 硅谷 AI 前沿每日情报 | {report_date}\n\n"
        "> 注：本次运行触发了 RSS 兜底模式（LLM 额度不可用），以下内容直接整理自过去 24–48 小时公开新闻源。\n\n"
        "## 📌 今日核心速览 (30秒快读)\n"
        + "\n".join(highlights)
        + "\n\n---\n\n"
        "## 🚀 1. 新模型与前沿技术发布 (Models & Tech)\n"
        + _join_or_empty(sections["models"])
        + "\n\n## 🎙️ 2. 科技巨头高管与关键人物发言 (Voices & Views)\n"
        + _join_or_empty(sections["voices"])
        + "\n\n## ⚡ 3. 商业生态、算力与战略动向 (Business & Ecosystem)\n"
        + _join_or_empty(sections["business"])
        + "\n\n## 💡 今日分析师观察 (Key Takeaways)\n"
        "- 本期由自动 RSS 兜底管线生成，覆盖 OpenAI、Google DeepMind、Anthropic、Meta、Microsoft 与 NVIDIA 过去 24–48 小时最新公开报道；建议及时补充 `GEMINI_API_KEY`（或配置 `OPENAI_API_KEY`）以恢复深度中文编译与交叉核实。\n"
    )


def _day_of_year_issue(report_date: str) -> str:
    try:
        dt = datetime.strptime(report_date[:10], "%Y-%m-%d")
        return f"ISSUE {dt.timetuple().tm_yday:03d}"
    except ValueError:
        return "DAILY ISSUE"


def _cn_month_day(report_date: str) -> str:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", report_date)
    if not m:
        return report_date
    return f"{int(m.group(2))}月{int(m.group(3))}日"


def _smart_trim_cn(
    raw: str,
    max_len: int,
    *,
    min_len: int = 6,
    fallback: str = "",
) -> str:
    """Trim Chinese editorial text cleanly at clause boundaries; never slice inside parentheses or mid-word."""
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    text = re.sub(r"\s*#Shorts\b", "", text, flags=re.IGNORECASE).strip()
    dangling = " ：:，,、；;—-·（(《“【|"
    text = text.rstrip(dangling)
    if not text:
        return fallback[:max_len] if fallback else ""
    if len(text) <= max_len:
        return text

    no_paren = re.sub(r"[（(][^）)]*[）)]\s*$", "", text).rstrip(dangling)
    if min_len <= len(no_paren) <= max_len:
        return no_paren

    parts = re.split(r"([：:，,！？!?；;｜|—。])", text)
    clauses: list[str] = []
    buf = ""
    for tok in parts:
        if not tok:
            continue
        if len(tok) == 1 and tok in "：:，,！？!?；;｜|—。":
            buf += tok
            clauses.append(buf)
            buf = ""
        else:
            buf += tok
    if buf:
        clauses.append(buf)

    acc = ""
    for cl in clauses:
        cand = (acc + cl).strip()
        cand_clean = cand.rstrip(dangling)
        if len(cand_clean) <= max_len:
            acc = cand
        else:
            break
    acc_clean = acc.rstrip(dangling)
    if len(acc_clean) >= min_len:
        return acc_clean

    before_paren = re.split(r"[（(]", text)[0].rstrip(dangling)
    if min_len <= len(before_paren) <= max_len:
        return before_paren

    if fallback:
        fb = fallback.strip().rstrip(dangling)
        if len(fb) <= max_len:
            return fb

    return text[:max_len].rstrip(dangling)


def build_rss_fallback_storyboard(report_date: str, rss_items: list[dict]) -> tuple[dict, dict]:
    date_dot = report_date.replace("-", ".")
    cn_md = _cn_month_day(report_date)
    picked = rss_items[:6]

    def _snip(idx: int, default: str) -> tuple[str, str]:
        if idx < len(picked):
            return _clean_rss_title(picked[idx]["title"], picked[idx]["source"])[:54], picked[idx]["source"]
        return default, "硅谷公开科技媒体"

    t0, s0 = _snip(0, "头部大模型实验室发布最新能力与安全进展")
    t1, s1 = _snip(1, "硅谷前沿智能体与开发者生态加速演进")
    t2, s2 = _snip(2, "算力基础设施与全球监管合规迎来新变化")
    total_cnt = max(len(rss_items), 1)

    storyboard = {
        "style": "swiss_tech_a",
        "brand": "硅谷 AI 前沿",
        "brand_en": "SILICON VALLEY AI REVIEW",
        "date_dot": date_dot,
        "date_label": report_date.replace("-", " · "),
        "issue_label": _day_of_year_issue(report_date),
        "cover": {
            "kicker": "SILICON VALLEY AI REVIEW · 深度情报",
            "headline": f"{cn_md}硅谷AI前沿：大模型与算力新变局",
            "tag1": "前沿模型进展",
            "tag2": "算力与合规动态",
            "photos": ["googleplex", "frontier_sc", "altman", "amodei"],
        },
        "scenes": [
            {
                "layout": "dual_cover",
                "section": "封面速览 · FRONTIER BRIEF",
                "location": f"SAN FRANCISCO · {date_dot}",
                "headline": "硅谷 AI 一线动态：模型、算力与监管",
                "highlight_phrase": "模型、算力与监管",
                "stat_num": f"{total_cnt}条",
                "stat_label": "过去 48 小时硅谷重点监控线索",
                "stat_desc": "覆盖 OpenAI · Google DeepMind · Anthropic · xAI · NVIDIA",
                "source": f"综合 {s0} 等公开科技媒体",
                "accent": "#D9381E",
                "photo_key": "sf_bridge",
                "inset_key": "openai_hq",
                "photo_query": "",
                "caption_main": "SAN FRANCISCO BAY",
                "caption_alt": "OPENAI HQ · MISSION BAY",
                "lines": [
                    {"spoken": f"{cn_md}，硅谷人工智能圈再次迎来密集新变化。", "html": f"{cn_md}，<b>硅谷 AI 圈</b>再次迎来密集新变化"},
                    {"spoken": "我们从过去二十四小时的一线公开信源，提炼出最值得关注的三条主线。", "html": "从一线信源提炼出最值得关注的<b>三条核心主线</b>"},
                ],
            },
            {
                "layout": "hero_inset",
                "section": "模型前沿 · FRONTIER MODELS",
                "location": "MOUNTAIN VIEW · SAN FRANCISCO",
                "headline": "头部实验室密集推进，安全与能力并行",
                "highlight_phrase": "安全与能力并行",
                "stat_num": "MODEL",
                "stat_label": "OpenAI / DeepMind / Anthropic 一线动态",
                "stat_desc": t0,
                "source": f"信源：{s0}",
                "accent": "#1450B0",
                "photo_key": "googleplex",
                "inset_key": "hassabis",
                "photo_query": "Googleplex Mountain View",
                "caption_main": "GOOGLEPLEX · MOUNTAIN VIEW",
                "caption_alt": "DEMIS HASSABIS · DEEPMIND",
                "lines": [
                    {"spoken": "先看头部基础模型实验室的最新动作。", "html": "先看头部<b>基础模型实验室</b>的最新动作"},
                    {"spoken": "前沿能力竞赛与模型安全护栏，正在成为各大厂同步发力的核心战场。", "html": "能力竞赛与<b>模型安全护栏</b>正同步成为核心战场"},
                ],
            },
            {
                "layout": "hero_inset",
                "section": "算力与产品 · COMPUTE & AGENTS",
                "location": "SILICON VALLEY · INFRASTRUCTURE",
                "headline": "智能体走向自主执行，算力生态再洗牌",
                "highlight_phrase": "智能体走向自主执行",
                "stat_num": "AGENT",
                "stat_label": "开发者工具与多步推理加速落地",
                "stat_desc": t1,
                "source": f"信源：{s1}",
                "accent": "#D9381E",
                "photo_key": "frontier_sc",
                "inset_key": "altman",
                "photo_query": "supercomputer data center",
                "caption_main": "AI COMPUTE INFRASTRUCTURE",
                "caption_alt": "SAM ALTMAN · OPENAI",
                "lines": [
                    {"spoken": "再看开发者生态与智能体落地进展。", "html": "再看<b>开发者生态</b>与智能体落地进展"},
                    {"spoken": "企业级工具链和算力基础设施投入，正从概念演示加速进入真实回报检验期。", "html": "算力与工具链投入，正进入<b>真实回报检验期</b>"},
                ],
            },
            {
                "layout": "hero_inset",
                "section": "商业与合规 · GLOBAL COMPLIANCE",
                "location": "WALL STREET · SINGAPORE",
                "headline": "资本与合规双轨收紧，重塑全球 AI 版图",
                "highlight_phrase": "资本与合规双轨收紧",
                "stat_num": "POLICY",
                "stat_label": "资本回报审视与跨国监管同步升级",
                "stat_desc": t2,
                "source": f"信源：{s2}",
                "accent": "#0D6B4A",
                "photo_key": "nyse",
                "inset_key": "amodei",
                "photo_query": "New York Stock Exchange",
                "caption_main": "NEW YORK STOCK EXCHANGE",
                "caption_alt": "DARIO AMODEI · ANTHROPIC",
                "lines": [
                    {"spoken": "商业与地缘监管同样在重塑行业边界。", "html": "商业与<b>地缘监管</b>同样在重塑行业边界"},
                    {"spoken": "完整双语原文链接与深度分析，已同步归档在今日硅谷 AI 早报文档中。", "html": "完整双语信源已归档至今日<b>硅谷 AI 早报</b>"},
                ],
            },
            {
                "layout": "dual_outro",
                "section": "分析师观察 · KEY TAKEAWAY",
                "location": f"SILICON VALLEY REVIEW · {date_dot}",
                "headline": "模型智力还是可控落地，谁将主导今年？",
                "highlight_phrase": "谁将主导今年",
                "stat_num": "A / B",
                "stat_label": "A：基础模型继续突破上限  |  B：可控 Agent 率先跑通",
                "stat_desc": "欢迎在评论区留下你的判断",
                "source": "硅谷 AI 前沿每日情报 · 编辑部观察",
                "accent": "#1450B0",
                "photo_key": "paris",
                "inset_key": "nvidia_hq",
                "photo_query": "",
                "caption_main": "GLOBAL AI ECOSYSTEM",
                "caption_alt": "NVIDIA HQ · SANTA CLARA",
                "lines": [
                    {"spoken": "接下来你更看好基础模型继续突破上限，还是安全可控的智能体率先跑通？", "html": "更看好<b>模型突破上限</b>，还是<b>可控 Agent</b> 率先跑通？"},
                    {"spoken": "欢迎在评论区留下你的判断。", "html": "欢迎在评论区留下你的判断"},
                ],
            },
        ],
    }

    desc_lines = [f"【硅谷 AI 前沿每日情报 | {report_date}】", "", "本期整理过去 24-48 小时硅谷 AI 一线公开信源："]
    for idx, it in enumerate(picked, start=1):
        desc_lines.append(f"{idx}. {_clean_rss_title(it['title'], it['source'])} ({it['source']})")
    desc_lines.append("")
    desc_lines.append("#AI新闻 #硅谷AI #大模型 #人工智能 #科技早报 #Shorts")

    clean_cn_titles = [
        _clean_rss_title(it["title"], it["source"])
        for it in picked[:3]
        if re.search(r"[\u4e00-\u9fff]", it.get("title", ""))
    ]
    if clean_cn_titles:
        fb_wechat_title = _smart_trim_cn(
            clean_cn_titles[0],
            16,
            min_len=6,
            fallback=f"{cn_md}硅谷AI前沿速报",
        )
        fb_bullets: list[str] = []
        total_chars = 0
        for ct in clean_cn_titles:
            short_ct = _smart_trim_cn(ct, 42, min_len=8)
            if fb_bullets and total_chars + len(short_ct) + 1 > 118:
                break
            fb_bullets.append(short_ct)
            total_chars += len(short_ct) + 1
        fb_wechat_desc = (
            f"{cn_md}硅谷AI前沿看点：{'；'.join(fb_bullets)}。"
            " #硅谷AI #人工智能 #大模型 #AI前沿 #科技早报"
        )
    else:
        fb_wechat_title = f"{cn_md}硅谷AI前沿速报"
        fb_wechat_desc = (
            f"{cn_md}硅谷AI前沿看点：聚焦 OpenAI、Google DeepMind、Anthropic 与算力供应链最新一线进展。"
            " #硅谷AI #人工智能 #大模型 #AI前沿 #科技早报"
        )

    yt_meta = {
        "title": f"{fb_wechat_title} | 硅谷AI前沿每日情报 {report_date} #Shorts",
        "description": "\n".join(desc_lines),
        "tags": ["AI新闻", "硅谷AI", "大模型", "人工智能", "科技早报", "Shorts"],
        "wechat_title": fb_wechat_title,
        "wechat_description": fb_wechat_desc,
    }
    return storyboard, yt_meta


def extract_json_object(raw: str) -> dict:
    txt = raw.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", txt, re.DOTALL)
        if m:
            return json.loads(m.group(0))
        raise


def build_briefing_prompt(report_date: str, rss_items: list[dict]) -> str:
    feed_lines = []
    for i, it in enumerate(rss_items, start=1):
        feed_lines.append(f"{i}. [{it['group']}] {it['title']} — {it['source']} ({it['published']}) | {it['link']}")
    feed_block = "\n".join(feed_lines) if feed_lines else "(RSS 列表为空，请依赖实时搜索结果)"

    return f"""你是一名资深硅谷科技情报分析师与 AI 产业研究员。请结合实时检索结果与下方过去 24-48 小时抓取的新闻素材，输出今日（{report_date}）精炼、客观、高信息密度的《美国AI大模型每日科技早报》。

重点监控实体：OpenAI、Google DeepMind、Anthropic、Meta AI、Microsoft AI、xAI/SpaceXSI、NVIDIA、Perplexity、Mistral AI、Hugging Face、Groq、Together AI 及核心高管。

严格要求：
1. 只写过去 24–48 小时真实发生的动态，严禁捏造数据或混淆历史旧闻。
2. 拒绝公关套话，突出硬核技术参数、Benchmark、战略动作与高管原话精要。
3. 每条动态末尾附带信源名称与链接。
4. 严格遵循以下 Markdown 结构输出（不要包裹在代码块里）：

# 🤖 硅谷 AI 前沿每日情报 | {report_date}

## 📌 今日核心速览 (30秒快读)
- 3 条极简要点概括今日最重磅事件。

---

## 🚀 1. 新模型与前沿技术发布 (Models & Tech)
- **[公司名] - [模型/功能/研究名称]**
  - **核心特性/亮点**：...
  - **可用性与开源情况**：...
  - **行业影响简评**：...

## 🎙️ 2. 科技巨头高管与关键人物发言 (Voices & Views)
- **[人物姓名]（[公司与职位]）**
  - **发表渠道**：...
  - **核心观点/原话精要**：...
  - **背景解读**：...

## ⚡ 3. 商业生态、算力与战略动向 (Business & Ecosystem)
- **[公司名]**：...

## 💡 今日分析师观察 (Key Takeaways)
- 1–2 段总结今日反映出的技术与商业竞争趋势。

以下是今日抓到的原始新闻线索（请优先核实并补充细节）：
{feed_block}
"""


def build_storyboard_prompt(report_date: str, briefing_md: str) -> str:
    date_dot = report_date.replace("-", ".")
    cn_md = _cn_month_day(report_date)
    issue_label = _day_of_year_issue(report_date)
    return f"""你是《MIT 科技评论》/《连线》风格的资深中文硅谷 AI 科技短视频编导。请把下面这份《硅谷 AI 前沿每日情报 | {report_date}》改写成一套 **瑞士科技期刊风（9:16 竖屏，实拍新闻图驱动，约 68–84 秒）** 的 JSON 分镜脚本（严格只输出合法 JSON，不要 Markdown 代码块或任何解释文字）。

核心去“AI味”原则：
1. 像真实硅谷科技记者冷静拆解一线动态，**严禁使用**“欢迎收看”“AI主播”“30秒速览”“第一条，关注……”“点赞关注明晚见”等机械模板套话。
2. 严格忠于下方早报事实，绝不编造数据、机构或人名。
3. **共 6 幕（scenes）**：第 1 幕 `dual_cover`（封面三大信号钩子）、第 2–5 幕 `hero_inset`（4 个核心硬核焦点，每幕配实拍主图 + 关键人物/地标画中画）、第 6 幕 `dual_outro`（分析师观察 + A/B 互动提问）。
4. **节奏与排版硬指标**：
   - 每幕 **2 句** `lines`（全片共 12 句，总口播约 360–440 字，在 `+6%` 语速下刚好 68–84 秒）。
   - `spoken` 为自然口语，数字写成自然中文读法（如“四点五”“百分之三”）；
   - `html` 为单行精炼字幕（**严格控制在 14–21 个字以内**，避免末尾单字折行），并在 1 个核心词外加 `<b>...</b>` 高亮（不要用 span）。
   - `headline` 控制在 **13–18 个字以内**，紧凑有力；`highlight_phrase` 是 `headline` 中 4–8 字的子串，用于荧光笔高亮动画。
5. **实拍配图映射**：
   - `photo_key` 与 `inset_key` 只能从以下内置无水印实拍库中选择，尽量各幕不重复：
     `"sf_bridge"`, `"googleplex"`, `"hassabis"`, `"frontier_sc"`, `"musk"`, `"openai_hq"`, `"altman"`, `"nyse"`, `"amodei"`, `"singapore"`, `"paris"`, `"jensen"`, `"jensen_stage"`, `"nvidia_hq"`, `"nvidia_gpu"`, `"spacex_launch"`, `"tesla_modely"`
   - `hero_inset` 幕还可以提供 `photo_query`（2–3 个简洁英文纪实摄影检索词，供实时检索新闻配图；若搜不到则自动回退到 `photo_key`）。
   - `accent` 只能从 `"#D9381E"`（瑞士红）、`"#1450B0"`（硅谷钴蓝）、`"#0D6B4A"`（深翠绿）、`"#9E2A2B"`（深酒红）中轮换选择。

严格返回以下 JSON 结构：
{{
  "storyboard": {{
    "style": "swiss_tech_a",
    "brand": "硅谷 AI 前沿",
    "brand_en": "SILICON VALLEY AI REVIEW",
    "date_dot": "{date_dot}",
    "date_label": "{report_date.replace('-', ' · ')}",
    "issue_label": "{issue_label}",
    "cover": {{
      "kicker": "SILICON VALLEY AI REVIEW · 深度情报",
      "headline": "封面主标题(11-16字，可用冒号或问号自然分成两行)",
      "tag1": "看点标签1(6-10字)",
      "tag2": "看点标签2(6-10字)",
      "photos": ["googleplex", "frontier_sc", "altman", "amodei"]
    }},
    "scenes": [
      {{
        "layout": "dual_cover",
        "section": "封面速览 · FRONTIER BRIEF",
        "location": "SAN FRANCISCO · {date_dot}",
        "headline": "封面场景卡片标题(13-18字)",
        "highlight_phrase": "标题中4-8字高亮短语",
        "stat_num": "3大信号",
        "stat_label": "一句话概括三大焦点(<=16字)",
        "stat_desc": "简短副说明(<=24字)",
        "source": "综合 TechCrunch / Reuters 等媒体",
        "accent": "#D9381E",
        "photo_key": "sf_bridge",
        "inset_key": "openai_hq",
        "photo_query": "",
        "caption_main": "SAN FRANCISCO BAY",
        "caption_alt": "OPENAI HQ · MISSION BAY",
        "lines": [
          {{"spoken": "{cn_md}，硅谷 AI 圈同时亮起几盏关键信号灯。", "html": "{cn_md}，<b>硅谷 AI 圈</b>亮起关键信号灯"}},
          {{"spoken": "用一句话点明今天最值得关注的反差与主线。", "html": "对应第二句单行字幕，含<b>高亮</b>"}}
        ]
      }},
      {{
        "layout": "hero_inset",
        "section": "栏目名 · ENGLISH TAG",
        "location": "CITY · ENTITY",
        "headline": "本幕卡片标题(13-18字)",
        "highlight_phrase": "标题中4-8字高亮短语",
        "stat_num": "2-6字符核心指标",
        "stat_label": "指标主说明(<=16字)",
        "stat_desc": "一句事实补充(<=26字)",
        "source": "信源：媒体名",
        "accent": "#1450B0",
        "photo_key": "googleplex",
        "inset_key": "hassabis",
        "photo_query": "two or three English photo words",
        "caption_main": "UPPERCASE SCENE CAPTION",
        "caption_alt": "UPPERCASE PERSON CAPTION",
        "lines": [
          {{"spoken": "第一句口播(18-32字)", "html": "单行字幕1，含<b>高亮</b>(<=21字)"}},
          {{"spoken": "第二句口播(20-36字)", "html": "单行字幕2，含<b>高亮</b>(<=21字)"}}
        ]
      }}
    ]
  }},
  "youtube_meta": {{
    "title": "不超过42字的中文吸睛但克制标题 #Shorts",
    "description": "完整视频简介（含核心要点、事实信源与 #AI新闻 #硅谷AI #Shorts 标签）",
    "tags": ["AI新闻", "硅谷AI", "大模型", "人工智能", "科技早报", "Shorts"]
  }},
  "wechat_meta": {{
    "title": "吸睛完整短标题(严格8-16字，绝不超16字，不要带日期括号和#Shorts，适合做微信视频号短标题)",
    "description": "适合微信视频号的发布文案(60-110字完整句，准确涵盖视频内全部scenes重点，不要带原始分类前缀或来源括号，结尾附5个中文热门话题标签如 #硅谷AI #人工智能 #大模型 #AI前沿 #科技早报，不要带#Shorts)"
  }}
}}

今日早报原文：
{briefing_md}
"""


def build_wechat_copy(
    report_date: str,
    briefing_md: str,
    yt_meta: dict,
    wechat_meta: dict | None = None,
) -> tuple[str, str]:
    """Return (wechat_title, wechat_description) tailored for WeChat Channels."""
    cn_md = _cn_month_day(report_date)
    fallback_title = f"{cn_md}硅谷AI前沿速报"
    raw_title = ""
    raw_desc = ""
    if isinstance(wechat_meta, dict):
        raw_title = str(wechat_meta.get("title") or "").strip()
        raw_desc = str(wechat_meta.get("description") or "").strip()

    if not raw_title and isinstance(yt_meta, dict):
        raw_title = str(yt_meta.get("wechat_title") or "").strip()
    if not raw_desc and isinstance(yt_meta, dict):
        raw_desc = str(yt_meta.get("wechat_description") or "").strip()

    if not raw_title:
        yt_title = str(yt_meta.get("title") or "").strip()
        raw_title = re.sub(r"\s*#Shorts\b", "", yt_title, flags=re.IGNORECASE).strip()

    raw_title = _smart_trim_cn(raw_title, 16, min_len=6, fallback=fallback_title)
    if not raw_title:
        raw_title = fallback_title

    if not raw_desc:
        bullets: list[str] = []
        in_highlights = False
        for line in briefing_md.splitlines():
            s = line.strip()
            if s.startswith("## "):
                in_highlights = ("速览" in s or "要点" in s)
                continue
            if in_highlights and s.startswith("- "):
                cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", s[2:].strip())
                cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
                # Strip raw RSS category prefixes like "OpenAI / Anthropic：" and trailing "（来源：xxx）"
                cleaned = re.sub(r"^[A-Za-z0-9\s/·&-]{3,36}[：:]\s*", "", cleaned)
                cleaned = re.sub(r"[（(]来源[：:][^）)]*[）)]\s*$", "", cleaned).strip()
                cleaned = cleaned.rstrip("。；;")
                if cleaned:
                    bullets.append(cleaned)
                if len(bullets) >= 3:
                    break
        if bullets:
            picked_bullets: list[str] = []
            used_len = 0
            for b in bullets:
                b_clean = _smart_trim_cn(b, 48, min_len=8)
                if picked_bullets and used_len + len(b_clean) + 1 > 124:
                    break
                picked_bullets.append(b_clean)
                used_len += len(b_clean) + 1
            summary = "；".join(picked_bullets)
            raw_desc = f"{cn_md}硅谷AI前沿看点：{summary}。#硅谷AI #人工智能 #大模型 #AI前沿 #科技早报"
        else:
            yt_desc = re.sub(r"\s*#Shorts\b", "", str(yt_meta.get("description") or ""), flags=re.IGNORECASE).strip()
            raw_desc = yt_desc[:220] or f"【硅谷 AI 前沿每日情报 | {report_date}】今日硅谷大模型与 AI 产业核心动态速览。#硅谷AI #人工智能 #大模型 #AI前沿 #科技早报"

    raw_desc = re.sub(r"\s*#Shorts\b", "", raw_desc, flags=re.IGNORECASE).strip()
    if "#" not in raw_desc:
        raw_desc = f"{raw_desc} #硅谷AI #人工智能 #大模型 #AI前沿 #科技早报"
    return raw_title, raw_desc


def format_wechat_text_file(
    report_date: str,
    wechat_title: str,
    wechat_description: str,
    video_url: str = "",
    cover_url: str = "",
) -> str:
    """Format standalone *-wechat-copy.txt compatible with publish_wechat_channels.py."""
    lines = [
        f"=== 微信视频号一键发布素材（{report_date}） ===",
        "",
        "【短标题 / 封面大字】",
        wechat_title,
        "",
        "【正文描述 + 话题标签（直接全选复制粘贴到视频号发布框）】",
        wechat_description,
        "",
    ]
    if video_url:
        lines.extend(["【今日 MP4 视频直链】", video_url, ""])
    if cover_url:
        lines.extend(["【今日 9:16 封面图直链】", cover_url, ""])
    return "\n".join(lines).strip() + "\n"


def inject_wechat_section_into_report(
    briefing_md: str,
    wechat_title: str,
    wechat_description: str,
    video_url: str = "",
    cover_url: str = "",
) -> str:
    """Insert a copy-pasteable WeChat Channels section near the top of the Markdown briefing."""
    if "## 微信视频号一键发布素材" in briefing_md:
        return briefing_md

    block_lines: list[str] = []
    if video_url:
        block_lines.append(f"- **竖屏配音短视频**：[点击观看 / 下载今日 MP4（9:16 配音+字幕）]({video_url})")
    if cover_url:
        block_lines.append(f"- **视频号高清封面**：[点击下载今日 9:16 封面图 JPG]({cover_url})")
    if block_lines:
        block_lines.extend(["", "---", ""])
    block_lines.extend(
        [
            "## 微信视频号一键发布素材（可直接复制）",
            "",
            f"- **短标题**：{wechat_title}",
            "- **正文与话题标签**：",
            "",
            "```text",
            wechat_description,
            "```",
            "",
            "---",
        ]
    )
    wechat_block = "\n".join(block_lines)

    src_lines = briefing_md.strip().splitlines()
    if src_lines and src_lines[0].startswith("# "):
        rest = "\n".join(src_lines[1:]).lstrip("\n")
        return f"{src_lines[0]}\n\n{wechat_block}\n\n{rest}\n"
    return f"{wechat_block}\n\n{briefing_md.strip()}\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate daily Silicon Valley AI report, storyboard, and YouTube/WeChat meta.")
    parser.add_argument("--date", default="", help="Report date YYYY-MM-DD (default: Beijing today)")
    parser.add_argument("--report-out", required=True, help="Output Markdown report path")
    parser.add_argument("--storyboard-out", required=True, help="Output storyboard JSON path")
    parser.add_argument("--meta-out", required=True, help="Output YouTube/WeChat metadata JSON path")
    parser.add_argument("--wechat-copy-out", default="", help="Optional output path for WeChat Channels copy TXT file")
    parser.add_argument("--video-url", default="", help="Optional public Release URL of today's MP4 video")
    parser.add_argument("--cover-url", default="", help="Optional public Release URL of today's cover JPG")
    parser.add_argument("--reuse-storyboard", default="", help="Optional existing storyboard JSON to reuse directly")
    parser.add_argument("--reuse-meta", default="", help="Optional existing YouTube metadata JSON to reuse directly")
    args = parser.parse_args()

    report_date = args.date.strip() or datetime.now(TZ_SHANGHAI).strftime("%Y-%m-%d")
    report_out = Path(args.report_out)
    storyboard_out = Path(args.storyboard_out)
    meta_out = Path(args.meta_out)
    wechat_copy_out = Path(args.wechat_copy_out) if args.wechat_copy_out.strip() else None
    for p in (report_out, storyboard_out, meta_out):
        p.parent.mkdir(parents=True, exist_ok=True)
    if wechat_copy_out is not None:
        wechat_copy_out.parent.mkdir(parents=True, exist_ok=True)

    # Fast path: reuse pre-verified storyboard & metadata if provided and present
    if args.reuse_storyboard and Path(args.reuse_storyboard).exists() and args.reuse_meta and Path(args.reuse_meta).exists():
        print(f"Reusing pre-verified storyboard & meta for {report_date}.")
        storyboard_out.write_text(Path(args.reuse_storyboard).read_text(encoding="utf-8"), encoding="utf-8")
        yt_meta = json.loads(Path(args.reuse_meta).read_text(encoding="utf-8"))
        briefing_md = (
            report_out.read_text(encoding="utf-8")
            if report_out.exists()
            else f"# 🤖 硅谷 AI 前沿每日情报 | {report_date}\n\n（当日简报已归档并发布短视频）\n"
        )
        wechat_title, wechat_desc = build_wechat_copy(
            report_date,
            briefing_md,
            yt_meta,
            {"title": yt_meta.get("wechat_title", ""), "description": yt_meta.get("wechat_description", "")},
        )
        yt_meta["wechat_title"] = wechat_title
        yt_meta["wechat_description"] = wechat_desc
        meta_out.write_text(json.dumps(yt_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        briefing_md = inject_wechat_section_into_report(
            briefing_md, wechat_title, wechat_desc, video_url=args.video_url.strip(), cover_url=args.cover_url.strip()
        )
        report_out.write_text(briefing_md, encoding="utf-8")
        if wechat_copy_out is not None:
            wechat_copy_out.write_text(
                format_wechat_text_file(
                    report_date,
                    wechat_title,
                    wechat_desc,
                    video_url=args.video_url.strip(),
                    cover_url=args.cover_url.strip(),
                ),
                encoding="utf-8",
            )
        return

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    openai_base_url = os.environ.get("OPENAI_BASE_URL", "").strip() or "https://api.openai.com/v1"
    openai_model = os.environ.get("OPENAI_MODEL", "").strip() or "gpt-4o-mini"

    print(f"1/3 Fetching past-24h Silicon Valley AI RSS feeds for {report_date}...")
    rss_items = fetch_rss_items()
    print(f"    Collected {len(rss_items)} fresh RSS candidates.")

    print("2/3 Generating verified daily briefing (Gemini -> OpenAI-compatible -> RSS fallback)...")
    briefing_md = generate_with_llm(
        build_briefing_prompt(report_date, rss_items),
        gemini_key=gemini_key,
        openai_key=openai_key,
        openai_base_url=openai_base_url,
        openai_model=openai_model,
        use_search_grounding=True,
    )
    used_rss_fallback = False
    fallback_items = rss_items
    if not briefing_md:
        used_rss_fallback = True
        print("    All LLM providers unavailable; fetching Chinese RSS feeds for fallback briefing...")
        zh_items = fetch_rss_items(queries=RSS_FALLBACK_ZH_QUERIES)
        if zh_items:
            print(f"    Collected {len(zh_items)} Chinese RSS candidates for fallback.")
            fallback_items = zh_items
        briefing_md = build_rss_fallback_briefing(report_date, fallback_items)

    print("3/3 Generating 60-90s storyboard JSON, YouTube metadata, and WeChat Channels copy...")
    storyboard = None
    yt_meta = None
    wechat_meta = None
    if not used_rss_fallback:
        raw_json = generate_with_llm(
            build_storyboard_prompt(report_date, briefing_md),
            gemini_key=gemini_key,
            openai_key=openai_key,
            openai_base_url=openai_base_url,
            openai_model=openai_model,
            expect_json=True,
        )
        if raw_json:
            try:
                parsed = extract_json_object(raw_json)
                if parsed.get("storyboard", {}).get("scenes"):
                    storyboard = parsed["storyboard"]
                    yt_meta = parsed.get("youtube_meta")
                    wechat_meta = parsed.get("wechat_meta")
            except Exception as exc:
                print(f"::warning::Failed to parse LLM storyboard JSON ({exc}); falling back to RSS storyboard.", file=sys.stderr)

    if not storyboard:
        print("    Using deterministic RSS fallback storyboard & YouTube metadata.")
        if fallback_items is rss_items:
            zh_items = fetch_rss_items(queries=RSS_FALLBACK_ZH_QUERIES)
            if zh_items:
                fallback_items = zh_items
        storyboard, fallback_meta = build_rss_fallback_storyboard(report_date, fallback_items)
        if not yt_meta or not yt_meta.get("title"):
            yt_meta = fallback_meta

    if not yt_meta or not yt_meta.get("title"):
        yt_meta = {
            "title": f"硅谷 AI 前沿每日情报 {report_date} #Shorts",
            "description": briefing_md[:1200],
            "tags": ["AI新闻", "硅谷AI", "大模型", "Shorts"],
        }

    wechat_title, wechat_desc = build_wechat_copy(report_date, briefing_md, yt_meta, wechat_meta)
    yt_meta["wechat_title"] = wechat_title
    yt_meta["wechat_description"] = wechat_desc

    briefing_with_wechat = inject_wechat_section_into_report(
        briefing_md,
        wechat_title,
        wechat_desc,
        video_url=args.video_url.strip(),
        cover_url=args.cover_url.strip(),
    )
    report_out.write_text(briefing_with_wechat.strip() + "\n", encoding="utf-8")
    print(f"    Saved report (with WeChat Channels copy): {report_out}")

    if wechat_copy_out is not None:
        wechat_copy_out.write_text(
            format_wechat_text_file(
                report_date,
                wechat_title,
                wechat_desc,
                video_url=args.video_url.strip(),
                cover_url=args.cover_url.strip(),
            ),
            encoding="utf-8",
        )
        print(f"    Saved WeChat Channels copy file: {wechat_copy_out}")

    storyboard_out.write_text(json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")
    meta_out.write_text(json.dumps(yt_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"    Saved storyboard ({len(storyboard['scenes'])} scenes) & YouTube/WeChat metadata.")


if __name__ == "__main__":
    main()
