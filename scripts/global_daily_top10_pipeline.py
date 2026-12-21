#!/usr/bin/env python3
"""Daily Global Top 10 (Custom Weights) & Social Top 10 Text Report Generator + Drive Uploader.

Generates clean, device-friendly plain-text and Markdown daily reports every day:
  1. Global Hot News Top 10 (Custom Weights, .txt):
     - Tech / AI: 4 items (40%)
     - Finance / Markets: 3 items (30%)
     - Geopolitics: 3 items (30%)
  2. Global Social Hot News Top 10 (.txt):
     - Human-interest & Culture, Public Health & Youth, Climate & Environment, Livelihood
  3. Combined Daily Dual-Board Digest (.md)

Optionally uploads all text reports directly to Google Drive under:
  全球每日热点新闻榜前十 / 每日文本日报 / <YYYY-MM-DD>/

Pure Python 3.12 standard library (zero external pip dependencies).
"""

from __future__ import annotations

import argparse
import email.utils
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
from zoneinfo import ZoneInfo

TZ_BEIJING = ZoneInfo("Asia/Shanghai")
TZ_VANCOUVER = ZoneInfo("America/Vancouver")
DEFAULT_DAILY_ROOT_FOLDER_ID = "19171W8f7qQQOSXKWE8LviEkSZnousIzn"  # 全球每日热点新闻榜前十/每日文本日报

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
        ("Guardian Culture", "https://www.theguardian.com/culture/rss"),
        ("Culture/Human Interest Global", "https://news.google.com/rss/search?q=(viral+OR+zoo+OR+museum+OR+auction+OR+festival+OR+social+media+OR+heritage)+when:2d&hl=en-US&gl=US&ceid=US:en"),
    ],
    "health": [
        ("BBC Health", "https://feeds.bbci.co.uk/news/health/rss.xml"),
        ("Guardian Society", "https://www.theguardian.com/society/rss"),
        ("Health/Youth Global", "https://news.google.com/rss/search?q=(public+health+OR+clinical+trial+OR+teens+ban+OR+hospital+OR+WHO+OR+medicine+OR+education)+when:2d&hl=en-US&gl=US&ceid=US:en"),
    ],
    "climate": [
        ("BBC Science/Environment", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml"),
        ("Guardian Environment", "https://www.theguardian.com/environment/rss"),
        ("Climate/Disaster Global", "https://news.google.com/rss/search?q=(storm+OR+earthquake+OR+flood+OR+wildfire+OR+air+pollution+OR+El+Nino+OR+climate)+when:2d&hl=en-US&gl=US&ceid=US:en"),
    ],
    "livelihood": [
        ("Livelihood/Housing Global", "https://news.google.com/rss/search?q=(housing+crisis+OR+cost+of+living+OR+airline+passengers+OR+rail+strike+OR+pension+OR+labor+market+OR+food+prices)+when:2d&hl=en-US&gl=US&ceid=US:en"),
        ("Guardian Life & Style", "https://www.theguardian.com/lifeandstyle/rss"),
        ("China Social/Livelihood ZH", "https://news.google.com/rss/search?q=(社会热点+OR+民生+OR+公共卫生+OR+文化)+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"),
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
                        "published": pub_dt.astimezone(TZ_BEIJING).strftime("%m月%d日")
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

    skip_tokens = (
        "image",
        "tts",
        "audio",
        "embedding",
        "robotics",
        "computer-use",
        "live",
        "omni",
        "veo",
        "imagen",
    )
    flash_ga: list[str] = []
    flash_preview: list[str] = []
    pro_models: list[str] = []
    for entry in data.get("models") or []:
        methods = entry.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        name = (entry.get("name") or "").removeprefix("models/")
        lower = name.lower()
        if not name or name in exclude:
            continue
        if "gemini" not in lower:
            continue
        if any(tok in lower for tok in skip_tokens):
            continue
        if "flash" in lower:
            if "preview" in lower or "exp" in lower:
                flash_preview.append(name)
            else:
                flash_ga.append(name)
        elif "pro" in lower:
            pro_models.append(name)
    flash_ga.sort(reverse=True)
    flash_preview.sort(reverse=True)
    pro_models.sort(reverse=True)
    return flash_ga + flash_preview + pro_models


def call_gemini_json(
    api_key: str,
    prompt: str,
    preferred_model: str | None = None,
    return_model: bool = False,
):
    seed_models = [
        "gemini-2.5-flash",
        "gemini-flash-latest",
        "gemini-2.5-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-2.5-pro",
    ]
    models: list[str] = []
    if preferred_model:
        models.append(preferred_model)
    for m in seed_models:
        if m not in models:
            models.append(m)
    discovered = list_available_gemini_flash_models(api_key, exclude=set(models))
    models.extend(discovered[:6])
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
        for attempt in range(2):
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=45) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
                raw = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
                if raw:
                    parsed = extract_json_object(raw)
                    print(f"Gemini JSON succeeded with model={model}")
                    return (parsed, model) if return_model else parsed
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
                if exc.code == 404:
                    break
                if exc.code in {429, 500, 502, 503, 504} and attempt < 1:
                    time.sleep(2.5)
                    continue
                break
            except Exception as exc:
                last_err = exc
                print(f"Warning: {model} attempt {attempt + 1} failed: {exc}", file=sys.stderr)
                if attempt < 1:
                    time.sleep(2.0)
                    continue
                break
        if account_blocked:
            break
    raise RuntimeError(f"All Gemini models failed: {last_err}")


def count_chinese_titles(data: dict) -> int:
    items = data.get("items") or []
    return sum(
        1
        for it in items
        if isinstance(it, dict) and bool(re.search(r"[\u4e00-\u9fff]", str(it.get("title") or "")))
    )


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
    return f"""你是一位资深全球财经与科技新闻主编。今天是 {report_date}（北京时间）。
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


CHINA_REGION_KEYWORDS = (
    "中国", "中华", "全国", "国内", "内地",
    "北京", "上海", "广州", "深圳", "杭州", "成都", "西安", "重庆", "武汉", "南京", "天津",
    "香港", "澳门", "台湾", "穗港澳", "粤港澳", "大湾区", "长三角", "京津冀",
    "春运", "医保", "交通运输部", "卫健委", "教育部", "文旅部", "人民政府", "泰康",
    "新华网", "新华社", "中新网", "中国新闻网", "中国科技网", "中国经营网",
    "人民网", "央视", "澎湃", "财新", "界面新闻", "证券时报", "光明日报", "环球时报",
)

CHINA_REGION_EN_PATTERNS = (
    r"\bchina\b", r"\bchinese\b", r"\bbeijing\b", r"\bshanghai\b",
    r"\bguangzhou\b", r"\bshenzhen\b", r"\bhong kong\b", r"\btaiwan\b",
    r"\bmacau\b", r"\bxinhua\b",
)


def is_china_item(item: dict) -> bool:
    """Detect whether a candidate or generated news item is China-focused."""
    region = str(item.get("region") or "").strip().lower()
    if region in {"china", "cn", "zh", "中国"}:
        return True
    if item.get("isChina") is True:
        return True

    text_parts = [
        str(item.get("title") or ""),
        str(item.get("summary") or ""),
        str(item.get("metric") or ""),
        str(item.get("source") or ""),
    ]
    for s in item.get("sources") or []:
        if isinstance(s, dict):
            text_parts.append(str(s.get("name") or ""))
    blob = " ".join(text_parts)

    if any(kw in blob for kw in CHINA_REGION_KEYWORDS):
        return True
    lower = blob.lower()
    if any(re.search(pat, lower) for pat in CHINA_REGION_EN_PATTERNS):
        return True
    return False


def build_social_prompt(report_date: str, pool: dict[str, list[dict]]) -> str:
    cand_text = format_candidates_for_prompt(pool)
    return f"""你是一位资深全球社会民生新闻主编。今天是 {report_date}（北京时间）。
请严格基于下方提供的最新一手新闻候选池（不要编造候选池以外的事件或虚假 URL），遴选并撰写今天的《全球社会热点新闻 Top 10》。

分类标签要求（总计恰好 10 条，尽量均衡覆盖四类）：
- "culture"（人文与文化：动物暖闻、文化人物、艺术奇闻、社交文化热点）
- "health"（健康与青少年：公共卫生、医疗突破、青少年保护立法、教育）
- "climate"（气候与环境：极端天气、自然灾害、空气质量与生态）
- "livelihood"（民生基建：就业、住房、生活成本、交通出行、粮食、养老与社会保障）

【地域均衡硬性规定（必须严格遵守，违反视为不合格）】：
- 本榜为「全球视野」社会热点榜，涉及中国（含中国大陆、港澳台及中国国内政策、展会、地方民生）的新闻**严格不得超过 2 条**（0–2 条均可，最多 2 条）。
- 其余**至少 8 条**必须精选自欧洲、北美、日韩、东南亚、澳新、拉美、中东、非洲或全球跨国社会民生议题，覆盖至少 4 个不同国家或地区，严禁扎堆中国国内新闻。
- 每条必须如实填写 `"region"` 字段：发生地/主体为中国填 `"china"`，其余国家或全球议题填 `"global"`。

输出严格的 JSON 对象，结构如下：
{{
  "pulses": [
    {{"label": "短标题(6-10字)", "value": "核心数字或关键词", "sub": "简短补充(6-10字)", "tone": "error|success|warning|neutral"}}
  ],
  "items": [
    {{
      "rank": 1,
      "category": "culture|health|climate|livelihood",
      "region": "global|china",
      "heat": 99,
      "timeLabel": "12月13日",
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
1. pulses 必须恰好 4 条，提炼今天全球最受关注的社会与民生焦点。
2. items 必须恰好 10 条，按全球社会热度和讨论度从 1 到 10 降序排列，不得重复；其中中国相关新闻**最多 2 条**。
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
    max_china_items: int | None = None,
) -> dict:
    """Guarantee a valid 10-item report even if no LLM API is available."""
    selected: list[dict] = []
    used_links: set[str] = set()
    china_count = 0

    def can_add(entry: dict) -> bool:
        if entry["link"] in used_links:
            return False
        if max_china_items is not None and is_china_item(entry) and china_count >= max_china_items:
            return False
        return True

    for cat, count in quotas.items():
        for entry in pool.get(cat, []):
            if len([x for x in selected if x["category"] == cat]) >= count:
                break
            if not can_add(entry):
                continue
            used_links.add(entry["link"])
            if is_china_item(entry):
                china_count += 1
            selected.append(entry)

    # Top up to 10 from any remaining items
    for cat in default_categories:
        for entry in pool.get(cat, []):
            if len(selected) >= 10:
                break
            if not can_add(entry):
                continue
            used_links.add(entry["link"])
            if is_china_item(entry):
                china_count += 1
            selected.append(entry)

    items = []
    for i, entry in enumerate(selected[:10], start=1):
        items.append(
            {
                "rank": i,
                "category": entry["category"],
                "region": "china" if is_china_item(entry) else "global",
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
        {"label": "时区基准", "value": "北京 18:00", "sub": "Asia/Shanghai", "tone": "neutral"},
    ]
    return {"pulses": pulses, "items": items}


def normalize_report_data(
    raw: dict,
    fallback_pool: dict[str, list[dict]],
    valid_categories: list[str],
    strict_quotas: dict[str, int] | None,
    report_date: str,
    max_china_items: int | None = None,
) -> dict:
    """Validate and repair LLM JSON output so rendered reports always satisfy quotas and caps."""
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list) or len(items) == 0:
        return build_deterministic_fallback(
            report_date,
            fallback_pool,
            strict_quotas or {c: 3 for c in valid_categories},
            valid_categories,
            max_china_items=max_china_items,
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

        entry_obj = {
            "id": f"item_{idx}",
            "rank": idx,
            "category": cat,
            "region": str(it.get("region") or "").strip().lower(),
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
        entry_obj["region"] = "china" if is_china_item(entry_obj) else "global"
        cleaned.append(entry_obj)

    def make_fallback_item(entry: dict, cat: str, rank_num: int) -> dict:
        return {
            "id": f"fill_{cat}_{rank_num}",
            "rank": rank_num,
            "category": cat,
            "region": "china" if is_china_item(entry) else "global",
            "heat": max(80, 96 - rank_num * 2),
            "timeLabel": entry.get("published") or report_date,
            "title": entry["title"],
            "summary": f"{entry['source']} 最新报道：{entry['title']}。",
            "metric": f"信源 · {entry['source'][:14]}",
            "metricTone": "warning",
            "impact": "该条为当日实时补充的一手国际报道，建议点击原链接查看详细内容。",
            "signals": [f"发布时间：{entry.get('published') or report_date}"],
            "sources": [{"name": entry["source"], "url": entry["link"]}],
        }

    # Enforce strict category quotas for custom-weight global board if needed
    if strict_quotas:
        kept: list[dict] = []
        counts = {c: 0 for c in valid_categories}
        for it in cleaned:
            c = it["category"]
            if counts[c] < strict_quotas.get(c, 0):
                kept.append(it)
                counts[c] += 1
        used_titles = {it["title"] for it in kept}
        for c, req_n in strict_quotas.items():
            for entry in fallback_pool.get(c, []):
                if counts[c] >= req_n:
                    break
                if entry["title"] in used_titles:
                    continue
                used_titles.add(entry["title"])
                kept.append(make_fallback_item(entry, c, len(kept) + 1))
                counts[c] += 1
        cleaned = kept[:10]
    else:
        # Enforce hard China-item cap (e.g., max 2 China items in global social Top 10)
        if max_china_items is not None:
            kept = []
            china_used = 0
            used_urls = set()
            used_titles = set()
            for it in cleaned:
                if len(kept) >= 10:
                    break
                if is_china_item(it):
                    if china_used >= max_china_items:
                        continue
                    china_used += 1
                kept.append(it)
                used_titles.add(it["title"])
                for s in it.get("sources") or []:
                    used_urls.add(s.get("url"))

            # Top up to 10 strictly with non-China international stories from fallback_pool
            if len(kept) < 10:
                for cat in valid_categories:
                    for entry in fallback_pool.get(cat, []):
                        if len(kept) >= 10:
                            break
                        if is_china_item(entry):
                            continue
                        if entry["link"] in used_urls or entry["title"] in used_titles:
                            continue
                        used_urls.add(entry["link"])
                        used_titles.add(entry["title"])
                        kept.append(make_fallback_item(entry, cat, len(kept) + 1))
            cleaned = kept[:10]
            final_china = sum(1 for it in cleaned if is_china_item(it))
            print(f"Geographic cap enforced: China items = {final_china}/{len(cleaned)} (max={max_china_items})")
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


def render_text_report(
    *,
    report_date: str,
    weekday_zh: str,
    heading: str,
    subtitle: str,
    impact_heading: str,
    footer_left: str,
    category_meta: dict[str, dict],
    data: dict,
) -> str:
    items = data["items"]
    pulses = data["pulses"]
    total = max(1, len(items))

    dist_parts = []
    for cat, meta in category_meta.items():
        cnt = sum(1 for it in items if it["category"] == cat)
        pct = round(cnt * 100 / total)
        part = f"{meta['label']}（{cnt}条 · {pct}%）" if meta.get("showPct") else f"{meta['label']}（{cnt}条）"
        dist_parts.append(part)

    sep_double = "=" * 72
    sep_single = "-" * 72

    lines = [
        sep_double,
        f"【{heading}】",
        f"日期：{report_date}（{weekday_zh}）｜ 北京时间 18:00 自动生成",
        f"说明：{subtitle}",
        f"分布：{' ｜ '.join(dist_parts)}",
        sep_double,
        "",
        "【今日核心脉搏】",
    ]
    for p in pulses[:4]:
        sub_txt = f"（{p['sub']}）" if p.get("sub") else ""
        lines.append(f"  • {p['label']}：{p['value']}{sub_txt}")
    lines.append("")

    for it in items:
        cat_label = category_meta.get(it["category"], {}).get("short", it["category"])
        rank_str = f"{it['rank']:02d}"
        lines.append(sep_single)
        lines.append(f"{rank_str}. [{cat_label}] {it['title']}（{it['metric']}）")
        lines.append(f"    热度：{it['heat']} ｜ 时间：{it['timeLabel']}")
        lines.append(f"    【事实】{it['summary']}")
        lines.append(f"    【{impact_heading}】{it['impact']}")
        if it.get("signals"):
            lines.append("    【关键信号】")
            for sig in it["signals"]:
                lines.append(f"      - {sig}")
        if it.get("sources"):
            src_lines = [f"{s['name']}：{s['url']}" for s in it["sources"]]
            lines.append(f"    【原文来源】{' ｜ '.join(src_lines)}")
    lines.append(sep_single)
    lines.append("")
    lines.append(footer_left)
    lines.append("")
    return "\n".join(lines)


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
        f"# 全球热点双榜每日文本归档（{report_date} · 北京 18:00）",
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
        ".txt": "text/plain; charset=utf-8",
        ".md": "text/markdown; charset=utf-8",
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
    parser = argparse.ArgumentParser(description="Generate and upload dual Top 10 text daily reports.")
    parser.add_argument("--date", default="", help="Report date YYYY-MM-DD (default: today in Asia/Shanghai)")
    parser.add_argument("--out-dir", default="/tmp/global_daily_top10", help="Output directory for text daily reports")
    parser.add_argument("--md-out", default="", help="Optional Markdown summary archive output path")
    parser.add_argument("--upload-gdrive", action="store_true", help="Upload text reports to Google Drive")
    parser.add_argument("--gdrive-parent-id", default="", help="Google Drive parent folder ID (每日文本日报)")
    parser.add_argument(
        "--require-llm",
        action="store_true",
        help="Fail instead of publishing English RSS fallback if Gemini fails or outputs non-Chinese titles",
    )
    args = parser.parse_args()

    now_bj = datetime.now(TZ_BEIJING)
    report_date = args.date.strip() or now_bj.strftime("%Y-%m-%d")
    dt_obj = datetime.strptime(report_date, "%Y-%m-%d")
    weekday_zh = WEEKDAYS_ZH[dt_obj.weekday()]

    print(f"=== Running Global Daily Top 10 Text Pipeline for {report_date} ({weekday_zh}) ===")
    global_pool = fetch_rss_pool(GLOBAL_FEEDS, lookback_hours=48, max_per_feed=8)
    social_pool = fetch_rss_pool(SOCIAL_FEEDS, lookback_hours=48, max_per_feed=8)
    print(
        f"Fetched RSS candidates: global={sum(len(v) for v in global_pool.values())}, "
        f"social={sum(len(v) for v in social_pool.values())}"
    )

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    working_model: str | None = None
    global_llm_ok = False
    social_llm_ok = False
    if api_key:
        try:
            raw_global, working_model = call_gemini_json(
                api_key,
                build_global_prompt(report_date, global_pool),
                return_model=True,
            )
            global_llm_ok = True
        except Exception as exc:
            print(f"Warning: Gemini global Top 10 failed, using deterministic fallback: {exc}", file=sys.stderr)
            raw_global = {}
        try:
            raw_social, working_model = call_gemini_json(
                api_key,
                build_social_prompt(report_date, social_pool),
                preferred_model=working_model,
                return_model=True,
            )
            social_llm_ok = True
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
        max_china_items=2,
    )

    global_zh_count = count_chinese_titles(global_data)
    social_zh_count = count_chinese_titles(social_data)
    print(
        f"Title language check: global_zh={global_zh_count}/10 (llm_ok={global_llm_ok}), "
        f"social_zh={social_zh_count}/10 (llm_ok={social_llm_ok})"
    )
    if args.require_llm and (not global_llm_ok or not social_llm_ok or global_zh_count < 7 or social_zh_count < 7):
        raise RuntimeError(
            "Aborting publish because LLM Chinese generation was incomplete "
            f"(global_llm_ok={global_llm_ok}, social_llm_ok={social_llm_ok}, "
            f"global_zh={global_zh_count}/10, social_zh={social_zh_count}/10). "
            "Skipping Drive upload and dedup archive commit so backup trigger can retry cleanly."
        )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    global_txt_path = out_dir / f"{report_date}-全球热点Top10-定制权重文本日报.txt"
    social_txt_path = out_dir / f"{report_date}-社会热点Top10-文本日报.txt"
    combined_md_path = out_dir / f"{report_date}-每日热点双榜合集.md"

    global_txt = render_text_report(
        report_date=report_date,
        weekday_zh=weekday_zh,
        heading="全球热点新闻榜 Top 10 · 定制权重版",
        subtitle="均衡偏科技配置：科技/AI（40%）· 财经市场（30%）· 地缘政治（30%）",
        impact_heading="影响点评",
        footer_left=f"数据截至 {report_date}（北京时间 18:00） · 科技/AI 40% · 财经 30% · 地缘政治 30%",
        category_meta={
            "tech": {"label": "科技/AI", "short": "科技/AI", "showPct": True},
            "finance": {"label": "财经市场", "short": "财经市场", "showPct": True},
            "geo": {"label": "地缘政治", "short": "地缘政治", "showPct": True},
        },
        data=global_data,
    )
    social_txt = render_text_report(
        report_date=report_date,
        weekday_zh=weekday_zh,
        heading="全球社会热点新闻 Top 10",
        subtitle="全球视野（中国新闻严格≤2条）：聚焦人文文化、健康青少年、气候环境与民生基建",
        impact_heading="社会解读",
        footer_left=f"数据截至 {report_date}（北京时间 18:00） · 全球社会热点 Top 10 文本日报（中国新闻≤2条）",
        category_meta={
            "culture": {"label": "人文文化", "short": "人文文化", "showPct": False},
            "health": {"label": "健康青少年", "short": "健康青少年", "showPct": False},
            "climate": {"label": "气候环境", "short": "气候环境", "showPct": False},
            "livelihood": {"label": "民生基建", "short": "民生基建", "showPct": False},
        },
        data=social_data,
    )
    combined_md = render_markdown_archive(report_date, global_data, social_data)

    global_txt_path.write_text(global_txt, encoding="utf-8")
    social_txt_path.write_text(social_txt, encoding="utf-8")
    combined_md_path.write_text(combined_md, encoding="utf-8")

    print(f"Wrote: {global_txt_path} ({global_txt_path.stat().st_size} B)")
    print(f"Wrote: {social_txt_path} ({social_txt_path.stat().st_size} B)")
    print(f"Wrote: {combined_md_path} ({combined_md_path.stat().st_size} B)")

    if args.md_out:
        md_path = Path(args.md_out)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(combined_md, encoding="utf-8")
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
        for path in (global_txt_path, social_txt_path, combined_md_path):
            res = gdrive_upload_file(token, path, date_folder_id)
            uploaded.append(res)
            print(f"Uploaded to Drive ({report_date}/): {res.get('name')} -> {res.get('webViewLink', res.get('id'))}")

        summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as sf:
                sf.write(f"\n## 全球热点双榜文本日报已上传（{report_date}）\n\n")
                sf.write(f"- **Google Drive 目录**：{folder_url}\n")
                for res in uploaded:
                    sf.write(f"- **{res.get('name')}**：{res.get('webViewLink', res.get('id'))}\n")


if __name__ == "__main__":
    main()
