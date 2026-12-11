#!/usr/bin/env python3
"""Daily Global Top 10 (Custom Weights) & Social Top 10 Interactive HTML Generator + Drive Uploader.

Generates two self-contained interactive visual HTML daily reports every day:
  1. Global Hot News Top 10 (Custom Weights):
     - Tech / AI: 4 items (40%)
     - Finance / Markets: 3 items (30%)
     - Geopolitics: 3 items (30%)
  2. Global Social Hot News Top 10:
     - Human-interest & Culture, Public Health & Youth, Climate & Environment, Livelihood

Also packages both standalone dark/light-adaptive HTML files into a daily ZIP archive,
writes a Markdown summary index, and optionally uploads all files to Google Drive under:
  全球每日热点新闻榜前十 / 每日交互式日报 / <YYYY-MM-DD>/

Pure Python 3.12 standard library (zero external pip dependencies).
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
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TZ_VANCOUVER = ZoneInfo("America/Vancouver")
DEFAULT_DAILY_ROOT_FOLDER_ID = "19171W8f7qQQOSXKWE8LviEkSZnousIzn"  # 全球每日热点新闻榜前十/每日交互式日报

WEEKDAYS_ZH = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

# Multi-domain RSS feeds (English + Chinese authoritative news aggregation)
GLOBAL_FEEDS: dict[str, list[tuple[str, str]]] = {
    "tech": [
        ("BBC Tech", "https://feeds.bbci.co.uk/news/technology/rss.xml"),
        ("Tech/AI Global", "https://news.google.com/rss/search?q=(AI+OR+OpenAI+OR+Anthropic+OR+Nvidia+OR+Google+OR+Apple+OR+semiconductor+OR+cybersecurity)+when:2d&hl=en-US&gl=US&ceid=US:en"),
        ("Tech/AI ZH", "https://news.google.com/rss/search?q=(人工智能+OR+大模型+OR+英伟达+OR+OpenAI+OR+Anthropic+OR+芯片+OR+科技)+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
    ],
    "finance": [
        ("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml"),
        ("Finance Global", "https://news.google.com/rss/search?q=(Federal+Reserve+OR+stock+market+OR+inflation+OR+oil+prices+OR+GDP+OR+central+bank+OR+Wall+Street)+when:2d&hl=en-US&gl=US&ceid=US:en"),
        ("Finance ZH", "https://news.google.com/rss/search?q=(美联储+OR+股市+OR+原油+OR+央行+OR+GDP+OR+数字货币+OR+金融)+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
    ],
    "geo": [
        ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
        ("Guardian World", "https://www.theguardian.com/world/rss"),
        ("Geopolitics ZH", "https://news.google.com/rss/search?q=(国际+OR+外交+OR+峰会+OR+中东+OR+俄乌+OR+停摆+OR+制裁)+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
    ],
}

SOCIAL_FEEDS: dict[str, list[tuple[str, str]]] = {
    "culture": [
        ("BBC Entertainment/Culture", "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml"),
        ("Culture/Human Interest Global", "https://news.google.com/rss/search?q=(viral+OR+zoo+OR+museum+OR+auction+OR+singer+OR+festival+OR+social+media)+when:2d&hl=en-US&gl=US&ceid=US:en"),
        ("Culture/Society ZH", "https://news.google.com/rss/search?q=(社会热点+OR+文化+OR+网红+OR+热议+OR+动物园)+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
    ],
    "health": [
        ("BBC Health", "https://feeds.bbci.co.uk/news/health/rss.xml"),
        ("Health/Youth Global", "https://news.google.com/rss/search?q=(public+health+OR+clinical+trial+OR+teens+ban+OR+hospital+OR+WHO+OR+medicine)+when:2d&hl=en-US&gl=US&ceid=US:en"),
        ("Health/Edu ZH", "https://news.google.com/rss/search?q=(公共卫生+OR+医疗+OR+青少年+OR+教育+OR+健康)+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
    ],
    "climate": [
        ("BBC Science/Environment", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml"),
        ("Climate/Disaster Global", "https://news.google.com/rss/search?q=(storm+OR+earthquake+OR+flood+OR+wildfire+OR+air+pollution+OR+El+Nino+OR+climate)+when:2d&hl=en-US&gl=US&ceid=US:en"),
    ],
    "livelihood": [
        ("Livelihood ZH", "https://news.google.com/rss/search?q=(民生+OR+就业+OR+交通+OR+粮食+OR+养老+OR+保障)+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
    ],
}


def fetch_rss_pool(
    feed_map: dict[str, list[tuple[str, str]]],
    lookback_hours: int = 48,
    max_per_feed: int = 8,
) -> dict[str, list[dict]]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    result: dict[str, list[dict]] = {}
    global_seen: set[str] = set()

    for category, feeds in feed_map.items():
        cat_items: list[dict] = []
        for label, url in feeds:
            encoded_url = urllib.parse.quote(url, safe=":/?&=%+()")
            req = urllib.request.Request(
                encoded_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; GlobalDailyTop10Bot/1.0)"},
            )
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    xml_bytes = resp.read()
                root = ET.fromstring(xml_bytes)
            except Exception as exc:
                print(f"Warning: RSS fetch failed for {label}: {exc}", file=sys.stderr)
                continue
            time.sleep(0.35)

            added = 0
            for item in root.findall(".//item"):
                raw_title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_raw = (item.findtext("pubDate") or "").strip()
                source = (item.findtext("source") or label).strip()
                if not raw_title or not link:
                    continue
                # Strip trailing " - Source" appended by Google News RSS
                clean_title = re.sub(r"\s+-\s+[^-]+$", "", raw_title).strip() or raw_title
                dedup_key = re.sub(r"\W+", "", clean_title.lower())[:48]
                if not dedup_key or dedup_key in global_seen:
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

                global_seen.add(dedup_key)
                cat_items.append(
                    {
                        "category": category,
                        "title": clean_title,
                        "source": source,
                        "published": pub_dt.astimezone(TZ_VANCOUVER).strftime("%m月%d日")
                        if pub_dt
                        else "近期",
                        "link": link,
                    }
                )
                added += 1
                if added >= max_per_feed:
                    break
        result[category] = cat_items
    return result


def list_available_gemini_flash_models(api_key: str, exclude: set[str]) -> list[str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={urllib.parse.quote(api_key)}"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"Warning: could not list Gemini models: {exc}", file=sys.stderr)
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


def call_gemini_json(api_key: str, prompt: str) -> dict:
    models = ["gemini-flash-lite-latest", "gemini-flash-latest"]
    models.extend(list_available_gemini_flash_models(api_key, exclude=set(models))[:3])
    last_err: Exception | None = None

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
        payload: dict = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.3,
                "responseMimeType": "application/json",
            },
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        account_blocked = False
        for attempt in range(3):
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
                raw = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
                if raw:
                    parsed = extract_json_object(raw)
                    print(f"Gemini JSON succeeded with model={model}")
                    return parsed
            except urllib.error.HTTPError as exc:
                err_txt = exc.read().decode("utf-8", errors="replace")[:400]
                last_err = RuntimeError(f"{model} HTTP {exc.code}: {err_txt}")
                print(f"Warning: {last_err}", file=sys.stderr)
                if exc.code == 400 and "responseMimeType" in payload.get("generationConfig", {}):
                    payload["generationConfig"].pop("responseMimeType", None)
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    continue
                if exc.code in {401, 402, 403}:
                    account_blocked = True
                    break
                if exc.code in {429, 500, 502, 503, 504} and attempt < 2:
                    time.sleep(2.5 * (2**attempt))
                    continue
                break
            except Exception as exc:
                last_err = exc
                print(f"Warning: {model} attempt {attempt + 1} failed: {exc}", file=sys.stderr)
                if attempt < 2:
                    time.sleep(2.0)
                    continue
                break
        if account_blocked:
            break
    raise RuntimeError(f"All Gemini models failed: {last_err}")


def extract_json_object(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in LLM output")
    return json.loads(cleaned[start : end + 1])


def format_candidates_for_prompt(pool: dict[str, list[dict]]) -> str:
    lines: list[str] = []
    idx = 1
    for cat, entries in pool.items():
        lines.append(f"### Category candidate pool: {cat}")
        for entry in entries:
            lines.append(
                f"[{idx}] ({entry['published']}) {entry['title']} | Source: {entry['source']} | URL: {entry['link']}"
            )
            idx += 1
    return "\n".join(lines)


def build_global_prompt(report_date: str, pool: dict[str, list[dict]]) -> str:
    cand_text = format_candidates_for_prompt(pool)
    return f"""你是一位资深全球财经与科技新闻主编。今天是 {report_date}（温哥华时间）。
请严格基于下方提供的最新一手新闻候选池（不要编造候选池以外的事件或虚假 URL），遴选并撰写今天的《全球热点新闻榜 Top 10（定制权重版）》。

严格配额要求（必须精确满足）：
- "tech"（科技/AI）：必须恰好 4 条（40%）
- "finance"（财经市场）：必须恰好 3 条（30%）
- "geo"（地缘政治）：必须恰好 3 条（30%）
总计恰好 10 条，按全球综合影响力从 1 到 10 降序排列（混合排序，不要按领域扎堆）。

输出严格的 JSON 对象，结构如下：
{{
  "pulses": [
    {{"label": "短标题(6-10字)", "value": "核心数字或关键词", "sub": "简短补充(6-10字)", "tone": "error|success|warning|neutral"}}
  ],
  "items": [
    {{
      "rank": 1,
      "category": "tech|finance|geo",
      "heat": 99,
      "timeLabel": "12月11日",
      "title": "精炼中文新闻主标题（22-36字，有信息量）",
      "summary": "2-3句客观事实摘要（80-130字，包含具体数字、主体与进展）",
      "metric": "关键指标短签（如：日经 -3.8% 或 58:50 通过）",
      "metricTone": "warning|error|success",
      "impact": "1-2句深度影响点评与趋势判断（55-95字）",
      "signals": ["关键信号1（25-45字）", "关键信号2（25-45字）"],
      "sources": [{{"name": "媒体名称", "url": "必须原样复制候选池中的真实URL"}}]
    }}
  ]
}}

要求：
1. pulses 必须恰好 4 条，提炼今天最醒目的市场/科技/宏观数据或热点标签。
2. items 必须恰好 10 条，其中 tech=4、finance=3、geo=3，去重且不可重复报道同一件事。
3. 每条 sources 至少包含 1 个来自下方候选池的真实 URL，严禁杜撰 URL。
4. 全部使用简体中文撰写，客观准确。

新闻候选池：
{cand_text}
"""


def build_social_prompt(report_date: str, pool: dict[str, list[dict]]) -> str:
    cand_text = format_candidates_for_prompt(pool)
    return f"""你是一位资深全球社会民生新闻主编。今天是 {report_date}（温哥华时间）。
请严格基于下方提供的最新一手新闻候选池（不要编造候选池以外的事件或虚假 URL），遴选并撰写今天的《全球社会热点新闻 Top 10》。

分类标签要求（总计恰好 10 条，尽量均衡覆盖四类）：
- "culture"（人文与文化：动物暖闻、文化人物、艺术奇闻、社交文化热点）
- "health"（健康与青少年：公共卫生、医疗突破、青少年保护立法、教育）
- "climate"（气候与环境：极端天气、自然灾害、空气质量与生态）
- "livelihood"（民生基建：就业、交通出行、粮食、养老与社会保障）

输出严格的 JSON 对象，结构如下：
{{
  "pulses": [
    {{"label": "短标题(6-10字)", "value": "核心数字或关键词", "sub": "简短补充(6-10字)", "tone": "error|success|warning|neutral"}}
  ],
  "items": [
    {{
      "rank": 1,
      "category": "culture|health|climate|livelihood",
      "heat": 99,
      "timeLabel": "12月11日",
      "title": "精炼中文社会新闻主标题（22-36字）",
      "summary": "2-3句客观事实摘要（80-130字）",
      "metric": "关键指标短签（10-18字）",
      "metricTone": "warning|error|success",
      "impact": "1-2句背景脉络与社会影响解读（55-95字）",
      "signals": ["关键看点1（25-45字）", "关键看点2（25-45字）"],
      "sources": [{{"name": "媒体名称", "url": "必须原样复制候选池中的真实URL"}}]
    }}
  ]
}}

要求：
1. pulses 必须恰好 4 条，提炼今天最受关注的社会与民生焦点。
2. items 必须恰好 10 条，按社会热度和讨论度从 1 到 10 降序排列，不得重复。
3. 每条 sources 至少包含 1 个来自下方候选池的真实 URL，严禁杜撰 URL。
4. 全部使用简体中文撰写，客观、克制、有温度。

新闻候选池：
{cand_text}
"""


def build_deterministic_fallback(
    report_date: str,
    pool: dict[str, list[dict]],
    quotas: dict[str, int],
    default_categories: list[str],
) -> dict:
    """Guarantee a valid 10-item report even if no LLM API is available."""
    selected: list[dict] = []
    used_links: set[str] = set()

    for cat, count in quotas.items():
        for entry in pool.get(cat, []):
            if len([x for x in selected if x["category"] == cat]) >= count:
                break
            if entry["link"] in used_links:
                continue
            used_links.add(entry["link"])
            selected.append(entry)

    # Top up to 10 from any remaining items
    for cat in default_categories:
        for entry in pool.get(cat, []):
            if len(selected) >= 10:
                break
            if entry["link"] in used_links:
                continue
            used_links.add(entry["link"])
            selected.append(entry)

    items = []
    for i, entry in enumerate(selected[:10], start=1):
        items.append(
            {
                "rank": i,
                "category": entry["category"],
                "heat": max(78, 99 - i * 2),
                "timeLabel": entry.get("published") or report_date,
                "title": entry["title"],
                "summary": f"来自 {entry['source']} 的最新快讯报道：{entry['title']}。点击下方原文链接查看完整事实详情。",
                "metric": f"信源 · {entry['source'][:14]}",
                "metricTone": "warning",
                "impact": "该事件为过去 24 小时内国际主流媒体重点跟进的焦点议题，建议结合原文追踪后续动向。",
                "signals": [
                    f"发布时间：{entry.get('published') or report_date}",
                    f"权威首发信源：{entry['source']}",
                ],
                "sources": [{"name": entry["source"], "url": entry["link"]}],
            }
        )

    pulses = [
        {"label": "自动归档模式", "value": "RSS 实时源", "sub": report_date, "tone": "neutral"},
        {"label": "覆盖条目", "value": f"{len(items)} 条精选", "sub": "过去 24-48 小时", "tone": "success"},
        {"label": "数据状态", "value": "一手链接核验", "sub": "支持一键导出", "tone": "warning"},
        {"label": "时区基准", "value": "温哥华 09:00", "sub": "America/Vancouver", "tone": "neutral"},
    ]
    return {"pulses": pulses, "items": items}


def normalize_report_data(
    raw: dict,
    fallback_pool: dict[str, list[dict]],
    valid_categories: list[str],
    strict_quotas: dict[str, int] | None,
    report_date: str,
) -> dict:
    """Validate and repair LLM JSON output so the rendered HTML is always rock-solid."""
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list) or len(items) == 0:
        return build_deterministic_fallback(
            report_date,
            fallback_pool,
            strict_quotas or {c: 3 for c in valid_categories},
            valid_categories,
        )

    cleaned: list[dict] = []
    for idx, it in enumerate(items, start=1):
        if not isinstance(it, dict):
            continue
        cat = str(it.get("category") or valid_categories[0]).strip().lower()
        if cat not in valid_categories:
            cat = valid_categories[0]
        sources = it.get("sources") or []
        valid_sources = [
            {"name": str(s.get("name") or "News"), "url": str(s.get("url"))}
            for s in sources
            if isinstance(s, dict) and str(s.get("url") or "").startswith("http")
        ]
        if not valid_sources:
            cat_pool = fallback_pool.get(cat) or next(iter(fallback_pool.values()), [])
            if cat_pool:
                valid_sources = [{"name": cat_pool[0]["source"], "url": cat_pool[0]["link"]}]

        signals = [str(s).strip() for s in (it.get("signals") or []) if str(s).strip()][:3]
        if not signals:
            signals = ["已核验一手媒体信源，点击底部链接可查看英文/中文原报道。"]

        tone = str(it.get("metricTone") or "warning").strip().lower()
        if tone not in {"error", "success", "warning"}:
            tone = "warning"

        cleaned.append(
            {
                "id": f"item_{idx}",
                "rank": idx,
                "category": cat,
                "heat": int(it.get("heat") or max(80, 100 - idx * 2)),
                "timeLabel": str(it.get("timeLabel") or report_date),
                "title": str(it.get("title") or "热点新闻").strip(),
                "summary": str(it.get("summary") or "").strip(),
                "metric": str(it.get("metric") or "热点聚焦").strip(),
                "metricTone": tone,
                "impact": str(it.get("impact") or "").strip(),
                "signals": signals,
                "sources": valid_sources,
            }
        )

    # Enforce strict category quotas for custom-weight global board if needed
    if strict_quotas:
        kept: list[dict] = []
        counts = {c: 0 for c in valid_categories}
        for it in cleaned:
            c = it["category"]
            if counts[c] < strict_quotas.get(c, 0):
                kept.append(it)
                counts[c] += 1
        # Fill any shortfall from fallback pool
        used_titles = {it["title"] for it in kept}
        for c, req_n in strict_quotas.items():
            for entry in fallback_pool.get(c, []):
                if counts[c] >= req_n:
                    break
                if entry["title"] in used_titles:
                    continue
                used_titles.add(entry["title"])
                kept.append(
                    {
                        "id": f"fill_{c}_{counts[c]}",
                        "rank": len(kept) + 1,
                        "category": c,
                        "heat": max(80, 96 - len(kept) * 2),
                        "timeLabel": entry.get("published") or report_date,
                        "title": entry["title"],
                        "summary": f"{entry['source']} 最新报道：{entry['title']}。",
                        "metric": f"信源 · {entry['source'][:14]}",
                        "metricTone": "warning",
                        "impact": "该条为当日实时补充的一手快讯，建议点击原链接查看详细数据。",
                        "signals": [f"发布时间：{entry.get('published') or report_date}"],
                        "sources": [{"name": entry["source"], "url": entry["link"]}],
                    }
                )
                counts[c] += 1
        cleaned = kept[:10]
    else:
        cleaned = cleaned[:10]

    for i, it in enumerate(cleaned, start=1):
        it["id"] = f"n{i}"
        it["rank"] = i

    pulses = raw.get("pulses") if isinstance(raw, dict) else None
    clean_pulses = []
    if isinstance(pulses, list):
        for p in pulses[:4]:
            if isinstance(p, dict):
                clean_pulses.append(
                    {
                        "label": str(p.get("label") or "焦点指标"),
                        "value": str(p.get("value") or "-"),
                        "sub": str(p.get("sub") or ""),
                        "tone": str(p.get("tone") or "neutral"),
                    }
                )
    while len(clean_pulses) < 4:
        clean_pulses.append(
            {"label": "日报状态", "value": f"{len(cleaned)} 条", "sub": report_date, "tone": "neutral"}
        )

    return {"pulses": clean_pulses, "items": cleaned}


def render_interactive_html(
    *,
    report_date: str,
    weekday_zh: str,
    page_title: str,
    badge_text: str,
    heading: str,
    subtitle: str,
    bar_label: str,
    impact_heading: str,
    group_btn_label: str,
    footer_left: str,
    category_meta: dict[str, dict],
    data: dict,
    include_standalone_theme: bool = True,
) -> str:
    items = data["items"]
    pulses = data["pulses"]
    total = max(1, len(items))
    cat_order = list(category_meta.keys())

    # Calculate bar segments
    bar_legends = []
    bar_segments = []
    filter_buttons = [
        '<button data-filter="all" type="button" class="filter-btn px-3 py-1.5 rounded-xl text-xs font-medium border transition cursor-pointer"></button>'
    ]
    for cat in cat_order:
        meta = category_meta[cat]
        cnt = sum(1 for it in items if it["category"] == cat)
        pct = round(cnt * 100 / total)
        weight_txt = f"{cnt}条 · {pct}%" if meta.get("showPct") else f"{cnt}条"
        bar_legends.append(
            f'<button type="button" data-cat-jump="{cat}" class="inline-flex items-center gap-1.5 text-xs text-[var(--foreground)] hover:underline cursor-pointer">'
            f'<span class="w-2.5 h-2.5 rounded-sm" style="background-color: var({meta["colorVar"]});"></span>'
            f'{html.escape(meta["label"])} <span class="font-mono tabular-nums text-[var(--muted-foreground)]">{weight_txt}</span>'
            f"</button>"
        )
        if cnt > 0:
            bar_segments.append(
                f'<button type="button" data-cat-jump="{cat}" title="筛选：{html.escape(meta["label"])} ({weight_txt})" '
                f'class="h-full transition-opacity hover:opacity-80 cursor-pointer" '
                f'style="width: {pct}%; background-color: var({meta["colorVar"]});"></button>'
            )
        filter_buttons.append(
            f'<button data-filter="{cat}" type="button" class="filter-btn px-3 py-1.5 rounded-xl text-xs font-medium border transition cursor-pointer"></button>'
        )
    filter_buttons.append(
        '<button data-filter="saved" type="button" class="filter-btn px-3 py-1.5 rounded-xl text-xs font-medium border transition cursor-pointer"></button>'
    )

    tone_class_map = {
        "error": "text-[var(--error)]",
        "success": "text-[var(--success)]",
        "warning": "text-[var(--warning)]",
        "neutral": "text-[var(--foreground)]",
    }
    pulse_cards = []
    for p in pulses[:4]:
        val_cls = tone_class_map.get(p.get("tone", "neutral"), "text-[var(--foreground)]")
        pulse_cards.append(
            '<div class="rounded-xl border border-[var(--card-border)] bg-[var(--background)] px-3 py-2.5">'
            f'<div class="text-xs text-[var(--muted-foreground)] truncate">{html.escape(p["label"])}</div>'
            '<div class="mt-0.5 flex items-baseline justify-between gap-2">'
            f'<span class="text-sm font-bold font-mono tabular-nums {val_cls} truncate">{html.escape(p["value"])}</span>'
            f'<span class="text-xs text-[var(--muted-foreground)] truncate">{html.escape(p["sub"])}</span>'
            "</div></div>"
        )

    standalone_css = ""
    if include_standalone_theme:
        standalone_css = """  <style>
    :root {
      --background: #f8fafc; --content: #ffffff; --card: #ffffff; --sidebar: #f1f5f9;
      --border: #e2e8f0; --card-border: #e2e8f0; --foreground: #0f172a;
      --muted-foreground: #64748b; --placeholder: #94a3b8;
      --primary: #2563eb; --primary-foreground: #ffffff;
      --secondary: #eff6ff; --secondary-foreground: #1e3a8a;
      --accent: #f1f5f9; --link: #2563eb;
      --success: #16a34a; --warning: #d97706; --error: #dc2626;
      --chart-1: #2563eb; --chart-2: #059669; --chart-3: #dc2626; --chart-4: #d97706;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --background: #0b1120; --content: #0f172a; --card: #111827; --sidebar: #0f172a;
        --border: #1f2937; --card-border: #1f2937; --foreground: #f8fafc;
        --muted-foreground: #94a3b8; --placeholder: #64748b;
        --primary: #3b82f6; --primary-foreground: #ffffff;
        --secondary: #1e293b; --secondary-foreground: #e2e8f0;
        --accent: #1e293b; --link: #60a5fa;
        --success: #22c55e; --warning: #f59e0b; --error: #f87171;
        --chart-1: #60a5fa; --chart-2: #34d399; --chart-3: #f87171; --chart-4: #fbbf24;
      }
    }
  </style>
"""

    safe_cat_json = json.dumps(category_meta, ensure_ascii=False).replace("</", "<\\/")
    safe_items_json = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    safe_order_json = json.dumps(cat_order, ensure_ascii=False)
    safe_md_heading = json.dumps(f"# {heading}（{report_date}）", ensure_ascii=False)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(page_title)} · {html.escape(report_date)}</title>
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
{standalone_css}  <style>
    .no-scrollbar::-webkit-scrollbar {{ display: none; }}
    .no-scrollbar {{ -ms-overflow-style: none; scrollbar-width: none; }}
    .card-transition {{ transition: border-color 180ms ease, opacity 180ms ease; }}
    .card-transition:hover {{ border-color: var(--primary); }}
  </style>
</head>
<body class="bg-[var(--background)] text-[var(--foreground)] antialiased m-0 p-0">
  <div class="max-w-5xl mx-auto px-4 sm:px-6 py-5 sm:py-7 space-y-5">
    <header class="bg-[var(--card)] border border-[var(--border)] rounded-2xl p-5 sm:p-6 space-y-4">
      <div class="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-4">
        <div class="space-y-1.5 min-w-0">
          <div class="flex flex-wrap items-center gap-2 text-xs text-[var(--muted-foreground)]">
            <span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-[var(--secondary)] text-[var(--secondary-foreground)] font-medium">
              <span class="w-1.5 h-1.5 rounded-full bg-[var(--primary)]"></span>
              {html.escape(badge_text)}
            </span>
            <span class="font-mono tabular-nums">{html.escape(report_date)} · {html.escape(weekday_zh)}</span>
            <span id="readProgressBadge" class="font-mono tabular-nums px-2 py-0.5 rounded-md border border-[var(--border)]">已读 0 / {len(items)}</span>
          </div>
          <h1 class="text-xl sm:text-2xl font-bold tracking-tight text-[var(--foreground)]">{html.escape(heading)}</h1>
          <p class="text-xs sm:text-sm text-[var(--muted-foreground)]">{html.escape(subtitle)}</p>
        </div>
        <div class="flex items-center gap-2 shrink-0">
          <button id="expandAllBtn" type="button" class="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl border border-[var(--border)] bg-[var(--background)] hover:bg-[var(--secondary)] text-xs font-medium text-[var(--foreground)] transition cursor-pointer">
            <span id="expandAllLabel">展开全部点评</span>
          </button>
          <button id="copyMdBtn" type="button" class="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-[var(--primary)] text-[var(--primary-foreground)] hover:opacity-90 text-xs font-medium transition cursor-pointer">
            <span id="copyMdLabel">复制简报</span>
          </button>
        </div>
      </div>

      <div class="space-y-2 pt-2 border-t border-[var(--card-border)]">
        <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span class="font-medium text-[var(--muted-foreground)]">{html.escape(bar_label)}</span>
          <div class="flex flex-wrap items-center gap-3">{"".join(bar_legends)}</div>
        </div>
        <div class="w-full h-2.5 rounded-full overflow-hidden flex gap-0.5 bg-[var(--background)]">{"".join(bar_segments)}</div>
      </div>

      <div class="grid grid-cols-2 lg:grid-cols-4 gap-2.5 pt-1">{"".join(pulse_cards)}</div>
    </header>

    <section class="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
      <div id="filterTabs" class="flex items-center gap-1.5 overflow-x-auto no-scrollbar pb-0.5 whitespace-nowrap">
        {"".join(filter_buttons)}
      </div>
      <div class="flex items-center gap-2 shrink-0">
        <input id="searchInput" type="text" placeholder="搜索关键词、机构或国家..." class="w-full sm:w-52 px-3 py-1.5 rounded-xl border border-[var(--border)] bg-[var(--card)] text-xs text-[var(--foreground)] placeholder:text-[var(--placeholder)] focus:outline-none focus:border-[var(--primary)]" />
        <button id="viewModeBtn" type="button" class="px-3 py-1.5 rounded-xl border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--secondary)] text-xs font-medium text-[var(--foreground)] whitespace-nowrap transition cursor-pointer">{html.escape(group_btn_label)}</button>
      </div>
    </section>

    <main id="newsContainer" class="space-y-3"></main>

    <footer class="pt-2 pb-6 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-2 text-xs text-[var(--muted-foreground)] border-t border-[var(--card-border)]">
      <div>{html.escape(footer_left)}</div>
      <div>点击卡片展开深度点评 · 支持关键词筛选与一键导出 Markdown</div>
    </footer>
  </div>

  <script>
    const CATEGORY_META = {safe_cat_json};
    const CAT_ORDER = {safe_order_json};
    const NEWS_ITEMS = {safe_items_json};
    const MD_HEADING = {safe_md_heading};
    const IMPACT_HEADING = {json.dumps(impact_heading, ensure_ascii=False)};
    const GROUP_BTN_LABEL = {json.dumps(group_btn_label, ensure_ascii=False)};

    const state = {{
      filter: 'all',
      query: '',
      groupByCategory: false,
      expanded: new Set(NEWS_ITEMS.slice(0, 3).map(i => i.id)),
      saved: new Set(),
      read: new Set()
    }};

    const filterBtns = document.querySelectorAll('.filter-btn');
    const newsContainer = document.getElementById('newsContainer');
    const searchInput = document.getElementById('searchInput');
    const viewModeBtn = document.getElementById('viewModeBtn');
    const expandAllBtn = document.getElementById('expandAllBtn');
    const expandAllLabel = document.getElementById('expandAllLabel');
    const copyMdBtn = document.getElementById('copyMdBtn');
    const copyMdLabel = document.getElementById('copyMdLabel');
    const readProgressBadge = document.getElementById('readProgressBadge');

    function esc(s) {{
      return String(s || '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
    }}

    function getToneStyle(tone) {{
      if (tone === 'error') return 'text-[var(--error)] border-[var(--border)] bg-[var(--background)]';
      if (tone === 'success') return 'text-[var(--success)] border-[var(--border)] bg-[var(--background)]';
      return 'text-[var(--warning)] border-[var(--border)] bg-[var(--background)]';
    }}

    function getFilteredItems() {{
      const q = state.query.trim().toLowerCase();
      return NEWS_ITEMS.filter(item => {{
        if (state.filter === 'saved' && !state.saved.has(item.id)) return false;
        if (CAT_ORDER.includes(state.filter) && item.category !== state.filter) return false;
        if (!q) return true;
        const hay = [item.title, item.summary, item.impact, item.metric, (CATEGORY_META[item.category] || {{}}).label || '', ...(item.signals || [])].join(' ').toLowerCase();
        return hay.includes(q);
      }});
    }}

    function updateFilterTabs() {{
      filterBtns.forEach(btn => {{
        const key = btn.dataset.filter;
        let label = '';
        if (key === 'all') label = `全部 (${{NEWS_ITEMS.length}})`;
        else if (key === 'saved') label = `已收藏 (${{state.saved.size}})`;
        else {{
          const cnt = NEWS_ITEMS.filter(i => i.category === key).length;
          label = `${{CATEGORY_META[key].short}} (${{cnt}})`;
        }}
        btn.textContent = label;
        const active = state.filter === key;
        btn.className = active
          ? 'filter-btn px-3 py-1.5 rounded-xl text-xs font-semibold border border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)] transition cursor-pointer'
          : 'filter-btn px-3 py-1.5 rounded-xl text-xs font-medium border border-[var(--border)] bg-[var(--card)] text-[var(--foreground)] hover:bg-[var(--secondary)] transition cursor-pointer';
      }});
    }}

    function renderCard(item) {{
      const meta = CATEGORY_META[item.category] || {{ label: item.category, short: item.category, colorVar: '--chart-1' }};
      const isExpanded = state.expanded.has(item.id);
      const isSaved = state.saved.has(item.id);
      const isRead = state.read.has(item.id);
      const rankStr = String(item.rank).padStart(2, '0');

      return `
        <article class="card-transition bg-[var(--card)] border border-[var(--border)] rounded-2xl p-4 sm:p-5 ${{isRead ? 'opacity-75' : ''}}">
          <div class="flex items-start gap-3 sm:gap-4">
            <div class="shrink-0 flex flex-col items-center gap-1 pt-0.5">
              <div class="w-8 h-8 rounded-xl flex items-center justify-center font-mono tabular-nums text-xs font-bold border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)]" style="border-left: 3px solid var(${{meta.colorVar}});">
                ${{rankStr}}
              </div>
              <span class="text-xs font-mono tabular-nums text-[var(--muted-foreground)]">${{esc(item.heat)}}</span>
            </div>
            <div class="flex-1 min-w-0 space-y-2.5">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium bg-[var(--secondary)] text-[var(--secondary-foreground)]">
                    <span class="w-2 h-2 rounded-full" style="background-color: var(${{meta.colorVar}});"></span>
                    ${{esc(meta.label)}}
                  </span>
                  <span class="inline-flex items-center px-2 py-0.5 rounded-md border text-xs font-mono tabular-nums font-medium ${{getToneStyle(item.metricTone)}}">${{esc(item.metric)}}</span>
                  <span class="text-xs text-[var(--muted-foreground)] font-mono tabular-nums">${{esc(item.timeLabel)}}</span>
                </div>
                <div class="flex items-center gap-1 shrink-0">
                  <button type="button" data-action="toggle-read" data-id="${{item.id}}" class="px-2 py-1 rounded-lg border text-xs transition cursor-pointer ${{isRead ? 'border-[var(--success)] text-[var(--success)] bg-[var(--background)]' : 'border-[var(--border)] text-[var(--muted-foreground)] hover:text-[var(--foreground)] bg-[var(--background)]'}}">${{isRead ? '✓ 已读' : '标为已读'}}</button>
                  <button type="button" data-action="toggle-save" data-id="${{item.id}}" class="px-2 py-1 rounded-lg border text-xs transition cursor-pointer ${{isSaved ? 'border-[var(--warning)] text-[var(--warning)] bg-[var(--background)]' : 'border-[var(--border)] text-[var(--muted-foreground)] hover:text-[var(--foreground)] bg-[var(--background)]'}}">${{isSaved ? '★ 已藏' : '☆ 收藏'}}</button>
                </div>
              </div>
              <button type="button" data-action="toggle-expand" data-id="${{item.id}}" class="w-full text-left group cursor-pointer">
                <h2 class="text-sm sm:text-base font-semibold leading-snug text-[var(--foreground)] group-hover:text-[var(--link)] transition">${{esc(item.title)}}</h2>
              </button>
              <p class="text-xs sm:text-sm leading-relaxed text-[var(--muted-foreground)]">${{esc(item.summary)}}</p>
              ${{isExpanded ? `
                <div class="mt-2 pt-3 border-t border-[var(--card-border)] space-y-2.5">
                  <div class="rounded-xl bg-[var(--background)] border border-[var(--card-border)] p-3 space-y-1.5">
                    <div class="text-xs font-semibold text-[var(--foreground)] flex items-center gap-1.5">
                      <span class="w-1.5 h-1.5 rounded-full bg-[var(--primary)]"></span>
                      ${{esc(IMPACT_HEADING)}}
                    </div>
                    <p class="text-xs sm:text-sm leading-relaxed text-[var(--foreground)]">${{esc(item.impact)}}</p>
                  </div>
                  <ul class="space-y-1 text-xs text-[var(--muted-foreground)]">
                    ${{(item.signals || []).map(sig => `<li class="flex items-start gap-2"><span class="mt-1.5 w-1 h-1 rounded-full bg-[var(--muted-foreground)] shrink-0"></span><span>${{esc(sig)}}</span></li>`).join('')}}
                  </ul>
                </div>
              ` : ''}}
              <div class="pt-1 flex flex-wrap items-center justify-between gap-2 text-xs">
                <div class="flex flex-wrap items-center gap-2 text-[var(--muted-foreground)]">
                  <span>来源：</span>
                  ${{(item.sources || []).map(s => `<a href="${{esc(s.url)}}" target="_blank" rel="noopener noreferrer" class="text-[var(--link)] hover:underline font-medium">${{esc(s.name)}} ↗</a>`).join('<span class="opacity-40">·</span>')}}
                </div>
                <button type="button" data-action="toggle-expand" data-id="${{item.id}}" class="text-xs font-medium text-[var(--link)] hover:underline cursor-pointer">${{isExpanded ? '收起点评 ▲' : '查看点评 ▼'}}</button>
              </div>
            </div>
          </div>
        </article>
      `;
    }}

    function render() {{
      updateFilterTabs();
      const items = getFilteredItems();
      readProgressBadge.textContent = `已读 ${{state.read.size}} / ${{NEWS_ITEMS.length}}`;
      const allExp = items.length > 0 && items.every(i => state.expanded.has(i.id));
      expandAllLabel.textContent = allExp ? '收起全部点评' : '展开全部点评';
      viewModeBtn.textContent = state.groupByCategory ? '按综合热度排序' : GROUP_BTN_LABEL;

      if (items.length === 0) {{
        newsContainer.innerHTML = '<div class="bg-[var(--card)] border border-[var(--border)] rounded-2xl p-8 text-center text-sm text-[var(--muted-foreground)]">暂无匹配条目</div>';
        return;
      }}
      if (state.groupByCategory && state.filter === 'all') {{
        newsContainer.innerHTML = CAT_ORDER.map(cat => {{
          const g = items.filter(i => i.category === cat);
          if (!g.length) return '';
          const meta = CATEGORY_META[cat];
          return `<section class="space-y-2.5 pt-1"><div class="flex items-center gap-2 px-1"><span class="w-2.5 h-2.5 rounded-sm" style="background-color: var(${{meta.colorVar}});"></span><h3 class="text-sm font-bold text-[var(--foreground)]">${{esc(meta.label)}}</h3><span class="text-xs font-mono text-[var(--muted-foreground)]">${{g.length}} 条</span></div><div class="space-y-3">${{g.map(renderCard).join('')}}</div></section>`;
        }}).join('');
      }} else {{
        newsContainer.innerHTML = items.map(renderCard).join('');
      }}
    }}

    filterBtns.forEach(btn => btn.addEventListener('click', () => {{ state.filter = btn.dataset.filter; render(); }}));
    document.querySelectorAll('[data-cat-jump]').forEach(el => el.addEventListener('click', () => {{
      const c = el.dataset.catJump;
      state.filter = state.filter === c ? 'all' : c;
      render();
    }}));
    searchInput.addEventListener('input', e => {{ state.query = e.target.value; render(); }});
    viewModeBtn.addEventListener('click', () => {{ state.groupByCategory = !state.groupByCategory; if (state.groupByCategory) state.filter = 'all'; render(); }});
    expandAllBtn.addEventListener('click', () => {{
      const items = getFilteredItems();
      const allExp = items.length > 0 && items.every(i => state.expanded.has(i.id));
      items.forEach(i => allExp ? state.expanded.delete(i.id) : state.expanded.add(i.id));
      render();
    }});
    newsContainer.addEventListener('click', e => {{
      const btn = e.target.closest('[data-action]');
      if (!btn) return;
      const {{ action, id }} = btn.dataset;
      if (action === 'toggle-expand') state.expanded.has(id) ? state.expanded.delete(id) : state.expanded.add(id);
      if (action === 'toggle-save') state.saved.has(id) ? state.saved.delete(id) : state.saved.add(id);
      if (action === 'toggle-read') state.read.has(id) ? state.read.delete(id) : state.read.add(id);
      render();
    }});
    copyMdBtn.addEventListener('click', async () => {{
      const lines = [MD_HEADING, ''];
      NEWS_ITEMS.forEach(item => {{
        const cat = (CATEGORY_META[item.category] || {{}}).short || item.category;
        lines.push(`**${{item.rank}}. [${{cat}}] ${{item.title}}**（${{item.metric}}）`);
        lines.push(`- 事实：${{item.summary}}`);
        lines.push(`- 点评：${{item.impact}}`);
        lines.push(`- 来源：${{(item.sources || []).map(s => `[${{s.name}}](${{s.url}})`).join(' / ')}}`);
        lines.push('');
      }});
      const md = lines.join('\\n');
      try {{ await navigator.clipboard.writeText(md); }} catch {{
        const ta = document.createElement('textarea'); ta.value = md; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
      }}
      copyMdLabel.textContent = '已复制 Markdown';
      setTimeout(() => {{ copyMdLabel.textContent = '复制简报'; }}, 2000);
    }});

    render();
  </script>
</body>
</html>
"""


def render_markdown_archive(report_date: str, global_data: dict, social_data: dict) -> str:
    cat_labels = {
        "tech": "科技/AI",
        "finance": "财经市场",
        "geo": "地缘政治",
        "culture": "人文文化",
        "health": "健康青少年",
        "climate": "气候环境",
        "livelihood": "民生基建",
    }
    lines = [
        f"# 全球热点双榜每日归档（{report_date} · 温哥华 09:00）",
        "",
        "## 一、全球热点新闻榜 Top 10（科技/AI 4 · 财经 3 · 地缘政治 3）",
        "",
    ]
    for it in global_data["items"]:
        src = " / ".join(f"[{s['name']}]({s['url']})" for s in it["sources"])
        lines.append(f"{it['rank']}. **[{cat_labels.get(it['category'], it['category'])}] {it['title']}**（{it['metric']}）")
        lines.append(f"   - {it['summary']}")
        lines.append(f"   - 点评：{it['impact']}")
        lines.append(f"   - 来源：{src}")
    lines.extend(["", "## 二、全球社会热点新闻 Top 10", ""])
    for it in social_data["items"]:
        src = " / ".join(f"[{s['name']}]({s['url']})" for s in it["sources"])
        lines.append(f"{it['rank']}. **[{cat_labels.get(it['category'], it['category'])}] {it['title']}**（{it['metric']}）")
        lines.append(f"   - {it['summary']}")
        lines.append(f"   - 解读：{it['impact']}")
        lines.append(f"   - 来源：{src}")
    lines.append("")
    return "\n".join(lines)


# --- Google Drive API v3 Helpers (Pure Stdlib) ---

def gdrive_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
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
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    token = data.get("access_token")
    if not token:
        raise RuntimeError(f"Drive OAuth response missing access_token: {data}")
    return token


def gdrive_find_item(access_token: str, name: str, parent_id: str, is_folder: bool = False) -> str | None:
    safe = name.replace("\\", "\\\\").replace("'", "\\'")
    q = f"name = '{safe}' and '{parent_id}' in parents and trashed = false"
    if is_folder:
        q += " and mimeType = 'application/vnd.google-apps.folder'"
    params = urllib.parse.urlencode({"q": q, "fields": "files(id,name)", "pageSize": "5"})
    req = urllib.request.Request(
        f"https://www.googleapis.com/drive/v3/files?{params}",
        headers={"Authorization": f"Bearer {access_token}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        files = json.loads(resp.read().decode("utf-8")).get("files") or []
    return files[0]["id"] if files else None


def gdrive_ensure_folder(access_token: str, name: str, parent_id: str) -> str:
    existing = gdrive_find_item(access_token, name, parent_id, is_folder=True)
    if existing:
        return existing
    meta = json.dumps(
        {
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent_id],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://www.googleapis.com/drive/v3/files?fields=id,name",
        data=meta,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))["id"]


def gdrive_upload_file(access_token: str, local_path: Path, parent_id: str) -> dict:
    filename = local_path.name
    content_bytes = local_path.read_bytes()
    ext = local_path.suffix.lower()
    mime = {
        ".html": "text/html; charset=utf-8",
        ".zip": "application/zip",
        ".md": "text/markdown",
        ".json": "application/json",
    }.get(ext, "application/octet-stream")

    existing_id = gdrive_find_item(access_token, filename, parent_id, is_folder=False)
    metadata: dict = {"name": filename}
    if existing_id:
        init_url = f"https://www.googleapis.com/upload/drive/v3/files/{existing_id}?uploadType=resumable&fields=id,name,webViewLink"
        method = "PATCH"
    else:
        metadata["parents"] = [parent_id]
        init_url = "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&fields=id,name,webViewLink"
        method = "POST"

    init_req = urllib.request.Request(
        init_url,
        data=json.dumps(metadata, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": mime,
            "X-Upload-Content-Length": str(len(content_bytes)),
        },
        method=method,
    )
    with urllib.request.urlopen(init_req, timeout=45) as resp:
        upload_url = resp.headers.get("Location") or resp.headers.get("location")
    if not upload_url:
        raise RuntimeError(f"Missing Location header uploading {filename}")

    put_req = urllib.request.Request(
        upload_url,
        data=content_bytes,
        headers={"Content-Type": mime, "Content-Length": str(len(content_bytes))},
        method="PUT",
    )
    with urllib.request.urlopen(put_req, timeout=180) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate and upload dual Top 10 interactive HTML daily reports.")
    parser.add_argument("--date", default="", help="Report date YYYY-MM-DD (default: today in America/Vancouver)")
    parser.add_argument("--out-dir", default="/tmp/global_daily_top10", help="Output directory for HTML & ZIP")
    parser.add_argument("--md-out", default="", help="Optional Markdown summary archive output path")
    parser.add_argument("--upload-gdrive", action="store_true", help="Upload HTMLs & ZIP to Google Drive")
    parser.add_argument("--gdrive-parent-id", default="", help="Google Drive parent folder ID (每日交互式日报)")
    args = parser.parse_args()

    now_van = datetime.now(TZ_VANCOUVER)
    report_date = args.date.strip() or now_van.strftime("%Y-%m-%d")
    dt_obj = datetime.strptime(report_date, "%Y-%m-%d")
    weekday_zh = WEEKDAYS_ZH[dt_obj.weekday()]

    print(f"=== Running Global Daily Top 10 Pipeline for {report_date} ({weekday_zh}) ===")
    global_pool = fetch_rss_pool(GLOBAL_FEEDS, lookback_hours=48, max_per_feed=8)
    social_pool = fetch_rss_pool(SOCIAL_FEEDS, lookback_hours=48, max_per_feed=8)
    print(
        f"Fetched RSS candidates: global={sum(len(v) for v in global_pool.values())}, "
        f"social={sum(len(v) for v in social_pool.values())}"
    )

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            raw_global = call_gemini_json(api_key, build_global_prompt(report_date, global_pool))
        except Exception as exc:
            print(f"Warning: Gemini global Top 10 failed, using deterministic fallback: {exc}", file=sys.stderr)
            raw_global = {}
        try:
            raw_social = call_gemini_json(api_key, build_social_prompt(report_date, social_pool))
        except Exception as exc:
            print(f"Warning: Gemini social Top 10 failed, using deterministic fallback: {exc}", file=sys.stderr)
            raw_social = {}
    else:
        print("Warning: GEMINI_API_KEY not set; using deterministic RSS fallback.", file=sys.stderr)
        raw_global = {}
        raw_social = {}

    global_data = normalize_report_data(
        raw_global,
        global_pool,
        valid_categories=["tech", "finance", "geo"],
        strict_quotas={"tech": 4, "finance": 3, "geo": 3},
        report_date=report_date,
    )
    social_data = normalize_report_data(
        raw_social,
        social_pool,
        valid_categories=["culture", "health", "climate", "livelihood"],
        strict_quotas=None,
        report_date=report_date,
    )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    global_html_path = out_dir / f"{report_date}-全球热点Top10-定制权重日报.html"
    social_html_path = out_dir / f"{report_date}-社会热点Top10-可视化日报.html"
    zip_path = out_dir / f"{report_date}_每日热点双榜可视化日报.zip"

    global_html = render_interactive_html(
        report_date=report_date,
        weekday_zh=weekday_zh,
        page_title="全球每日热点新闻榜 Top 10",
        badge_text="全球每日热点 · 定制权重版",
        heading="全球热点新闻榜 Top 10",
        subtitle="均衡偏科技配置：科技/AI（40%）· 财经市场（30%）· 地缘政治（30%），每日温哥华时间 09:00 自动生成。",
        bar_label="今日权重分布（点击色块可快速筛选）",
        impact_heading="影响点评与趋势判断",
        group_btn_label="按领域分组",
        footer_left=f"数据截至 {report_date}（温哥华时间 09:00） · 科技/AI 40% · 财经 30% · 地缘政治 30%",
        category_meta={
            "tech": {"label": "科技 / AI", "short": "科技/AI", "colorVar": "--chart-1", "showPct": True},
            "finance": {"label": "财经市场", "short": "财经", "colorVar": "--chart-2", "showPct": True},
            "geo": {"label": "地缘政治", "short": "地缘政治", "colorVar": "--chart-3", "showPct": True},
        },
        data=global_data,
        include_standalone_theme=True,
    )
    social_html = render_interactive_html(
        report_date=report_date,
        weekday_zh=weekday_zh,
        page_title="全球社会热点新闻 Top 10",
        badge_text="全球社会民生 · 每日热榜",
        heading="全球社会热点新闻 Top 10",
        subtitle="聚焦人文动物与文化热点、公共健康与青少年保护、极端气候与民生实事，每日温哥华时间 09:00 自动生成。",
        bar_label="今日社会议题分布（点击色块可快速筛选）",
        impact_heading="背景脉络与社会影响",
        group_btn_label="按议题分组",
        footer_left=f"数据截至 {report_date}（温哥华时间 09:00） · 全球社会热点 Top 10 交互式日报",
        category_meta={
            "culture": {"label": "人文与文化", "short": "人文文化", "colorVar": "--chart-1", "showPct": False},
            "health": {"label": "健康与青少年", "short": "健康青少年", "colorVar": "--chart-2", "showPct": False},
            "climate": {"label": "气候与环境", "short": "气候环境", "colorVar": "--chart-3", "showPct": False},
            "livelihood": {"label": "民生基建", "short": "民生", "colorVar": "--chart-4", "showPct": False},
        },
        data=social_data,
        include_standalone_theme=True,
    )

    global_html_path.write_text(global_html, encoding="utf-8")
    social_html_path.write_text(social_html, encoding="utf-8")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(global_html_path, arcname=f"{report_date}/{global_html_path.name}")
        zf.write(social_html_path, arcname=f"{report_date}/{social_html_path.name}")

    print(f"Wrote: {global_html_path} ({global_html_path.stat().st_size} B)")
    print(f"Wrote: {social_html_path} ({social_html_path.stat().st_size} B)")
    print(f"Wrote: {zip_path} ({zip_path.stat().st_size} B)")

    if args.md_out:
        md_path = Path(args.md_out)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_markdown_archive(report_date, global_data, social_data), encoding="utf-8")
        print(f"Wrote Markdown archive: {md_path}")

    if args.upload_gdrive:
        client_id = os.environ.get("GDRIVE_CLIENT_ID", "").strip()
        client_secret = os.environ.get("GDRIVE_CLIENT_SECRET", "").strip()
        refresh_token = os.environ.get("GDRIVE_REFRESH_TOKEN", "").strip()
        if not (client_id and client_secret and refresh_token):
            print("Warning: Google Drive OAuth secrets not configured; skipping Drive upload.", file=sys.stderr)
            return

        parent_id = (
            args.gdrive_parent_id.strip()
            or os.environ.get("GDRIVE_DAILY_TOP10_FOLDER_ID", "").strip()
            or DEFAULT_DAILY_ROOT_FOLDER_ID
        )
        token = gdrive_access_token(client_id, client_secret, refresh_token)
        date_folder_id = gdrive_ensure_folder(token, report_date, parent_id)
        folder_url = f"https://drive.google.com/drive/folders/{date_folder_id}"
        uploaded = []
        for path in (global_html_path, social_html_path, zip_path):
            res = gdrive_upload_file(token, path, date_folder_id)
            uploaded.append(res)
            print(f"Uploaded to Drive ({report_date}/): {res.get('name')} -> {res.get('webViewLink', res.get('id'))}")

        summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as sf:
                sf.write(f"\n## 全球热点双榜交互式日报已上传（{report_date}）\n\n")
                sf.write(f"- **Google Drive 目录**：{folder_url}\n")
                for res in uploaded:
                    sf.write(f"- **{res.get('name')}**：{res.get('webViewLink', res.get('id'))}\n")


if __name__ == "__main__":
    main()
