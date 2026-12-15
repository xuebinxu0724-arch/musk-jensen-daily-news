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
    models = ["gemini-flash-lite-latest", "gemini-flash-latest"]
    discovered = list_available_gemini_flash_models(api_key, exclude=set(models))
    models.extend(discovered[:3])
    last_err: Exception | None = None

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
        payload: dict = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.35},
        }
        if expect_json:
            payload["generationConfig"]["responseMimeType"] = "application/json"
        if use_search_grounding and not expect_json:
            payload["tools"] = [{"google_search": {}}]

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        account_blocked = False
        for attempt in range(4):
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
            except urllib.error.HTTPError as exc:
                err_txt = exc.read().decode("utf-8", errors="replace")[:400]
                has_tools = "tools" in payload
                last_err = RuntimeError(f"{model} (grounding={has_tools}) HTTP {exc.code}: {err_txt}")
                print(f"Warning: {last_err}", file=sys.stderr)
                # Free-tier AI Studio keys return HTTP 429 (or 400/403) when google_search grounding has 0 quota.
                # Strip tools immediately and retry the exact same model without grounding before giving up.
                if has_tools and exc.code in {400, 403, 429}:
                    print(f"Retrying {model} without google_search grounding...", file=sys.stderr)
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


def build_rss_fallback_storyboard(report_date: str, rss_items: list[dict]) -> tuple[dict, dict]:
    date_label = report_date.replace("-", " · ")
    picked = rss_items[:6]
    cards_1 = []
    cards_2 = []
    for idx, it in enumerate(picked):
        clean_title = _clean_rss_title(it["title"], it["source"])
        snippet = clean_title if len(clean_title) <= 64 else clean_title[:61].rstrip() + "..."
        card = {"tag": it["source"].upper()[:28], "body": snippet}
        if idx < 3:
            cards_1.append(card)
        else:
            cards_2.append(card)

    if not cards_1:
        cards_1 = [{"tag": "SILICON VALLEY AI", "body": f"{report_date} 硅谷前沿 AI 动态汇总"}]
    if not cards_2:
        cards_2 = cards_1[:2]

    first_src = html.escape(picked[0]["source"]) if picked else "公开科技媒体"
    total_cnt = len(rss_items)
    storyboard = {
        "brand": "硅谷 AI 前沿快报",
        "date_label": date_label,
        "scenes": [
            {
                "layout": "stat_hero",
                "kicker": "SILICON VALLEY DAILY",
                "title_html": f"硅谷 AI <span style=\"color:#38bdf8\">今日情报速览</span>",
                "color": [56, 189, 248],
                "source": f"硅谷 AI 前沿情报 | {report_date}",
                "flash": False,
                "pre_pause": 0.15,
                "data": {
                    "stat_label": "过去 48 小时重点监控线索",
                    "stat_value": f"{max(total_cnt, 1)} 条",
                    "stat_sub": "覆盖 OpenAI · DeepMind · Anthropic · Meta · NVIDIA",
                    "bullets": [
                        f"✓ 首发信源包含 {first_src} 等硅谷一线媒体",
                        "✓ 完整双语原始信源已同步至每日早报文档",
                    ],
                },
                "lines": [
                    {"spoken": f"欢迎收看{report_date}硅谷AI前沿每日速报。", "html": f"欢迎收看 <span class=\"kw-cyan\">{report_date}</span> 硅谷 AI 前沿速报。"},
                    {"spoken": "过去二十四小时，硅谷大模型阵营又有密集新动态。", "html": "过去 24 小时，硅谷大模型阵营迎来<span class=\"kw-gold\">密集新动态</span>。"},
                    {"spoken": "我们从一线公开信源筛选出最值得关注的核心焦点。", "html": "我们从一线信源筛选出最值得关注的核心焦点。"},
                ],
            },
            {
                "layout": "headline_cards",
                "kicker": "FRONTIER MODELS · 大模型一线",
                "title_html": "头部实验室<span style=\"color:#fde047\">最新动向</span>",
                "color": [250, 204, 21],
                "source": f"来源：Google News RSS 公开信源 ({report_date})",
                "flash": False,
                "pre_pause": 0.2,
                "data": {"cards": cards_1},
                "lines": [
                    {"spoken": "先看OpenAI、Anthropic和DeepMind阵营最新消息。", "html": "先看 <span class=\"kw-cyan\">OpenAI / Anthropic / DeepMind</span> 阵营动态。"},
                    {"spoken": "屏幕上方展示了今天外媒报道最集中的三条一线头条。", "html": "屏幕上方展示了今天外媒最集中的三条一线头条。"},
                    {"spoken": "前沿能力竞赛与安全合规博弈，正在同步加速推进。", "html": "前沿能力竞赛与<span class=\"kw-gold\">安全合规博弈</span>正同步加速。"},
                ],
            },
            {
                "layout": "headline_cards",
                "kicker": "ECOSYSTEM · 算力与产业生态",
                "title_html": "算力基建与<span style=\"color:#34f5c5\">商业落地</span>",
                "color": [0, 240, 181],
                "source": f"来源：硅谷科技媒体实时聚合 ({report_date})",
                "flash": False,
                "pre_pause": 0.2,
                "data": {"cards": cards_2},
                "lines": [
                    {"spoken": "再看微软、Meta和英伟达所在的算力与产品生态。", "html": "再看 <span class=\"kw-green\">微软、Meta 与英伟达</span> 的算力与产品生态。"},
                    {"spoken": "企业级智能体标准、基础设施投入和真实回报成为焦点。", "html": "企业级 Agent 标准与<span class=\"kw-cyan\">真实回报</span>成为焦点。"},
                    {"spoken": "完整原始链接已归档在今日硅谷AI早报中方便查阅。", "html": "完整原始链接已归档在今日硅谷 AI 早报中。"},
                ],
            },
            {
                "layout": "poll_cta",
                "kicker": "INTERACTIVE POLL · 你怎么看？",
                "title_html": "你最看好哪条主线？",
                "color": [255, 46, 76],
                "source": "关注获取每晚 22:30 硅谷 AI 硬核情报",
                "flash": False,
                "pre_pause": 0.2,
                "data": {
                    "option_a": "前沿基础模型持续突破上限",
                    "option_b": "企业级 Agent 标准与真实落地",
                    "cta": "评论区留下 A 或 B 👇 · 明晚继续盯紧硅谷",
                },
                "lines": [
                    {"spoken": "接下来你更看好模型突破上限，还是智能体真实落地？", "html": "你更看好<span class=\"kw-cyan\">模型突破上限</span>，还是 <span class=\"kw-green\">Agent 真实落地</span>？"},
                    {"spoken": "评论区留下你的判断，明晚继续盯紧硅谷一线。", "html": "评论区留下判断，明晚继续盯紧硅谷一线。"},
                ],
            },
        ],
    }

    desc_lines = [f"【硅谷 AI 前沿每日情报 | {report_date}】", "", "本期自动聚合过去 24-48 小时硅谷 AI 一线公开信源："]
    for idx, it in enumerate(picked, start=1):
        desc_lines.append(f"{idx}. {_clean_rss_title(it['title'], it['source'])} ({it['source']})")
    desc_lines.append("")
    desc_lines.append("#AI新闻 #硅谷AI #大模型 #人工智能 #科技早报 #Shorts")
    yt_meta = {
        "title": f"硅谷 AI 前沿每日情报速览（{report_date}）#Shorts",
        "description": "\n".join(desc_lines),
        "tags": ["AI新闻", "硅谷AI", "大模型", "人工智能", "科技早报", "Shorts"],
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
    date_label = report_date.replace("-", " · ")
    return f"""你是硅谷 AI 科技赛道的短视频编导。请把下面这份《硅谷 AI 前沿每日情报 | {report_date}》改写成一套可直接渲染成 **65–85 秒 9:16 竖屏短视频** 的 JSON 方案（严格 JSON 输出，不要解释文字）。

核心编导规则：
1. 精选 **1–2 个最有反差、影响最大或与开发者/行业最相关** 的核心事件深挖，不要流水账堆砌全部新闻。
2. 前 3 秒直接抛反差、悬念或关键数字，禁止寒暄。
3. 把专业黑话翻译成生活化类比，讲清“是什么、为什么重要、对谁有影响”，严格忠于早报事实，绝不夸大或绝对化。
4. **节奏与时长硬指标**：设计 **6 到 7 个场景**，每个场景严格写 **3 句** `lines`（结尾投票场景 2 句），全片共 **18–21 句**、每句 `spoken` 约 **16–22 个汉字**、全片口播总字数 **360–440 字**（在 `+14%` 语速下刚好 **60–80 秒**，不要短于 55 秒也不要超过 88 秒）；`spoken` 里英文缩写可直接写，数字写成中文读法更自然（如 `3.4%` 写 `百分之三点四`），而 `html` 字幕中保持直观数字并用 `<span class="kw-gold">`/`<span class="kw-red">`/`<span class="kw-cyan">`/`<span class="kw-green">` 高亮核心词。
5. **语言要求**：所有画面标题、卡片正文（`body`/`bullets`/`option_a`/`option_b`/`cta`）、字幕与口播**必须全部使用简体中文**（仅公司名/模型名如 OpenAI、Claude、Gemini、NVIDIA 等专有名词保留英文），严禁把整句英文新闻标题直接放上画面！
6. 每个场景从以下 5 种 `layout` 中选择最贴合内容的一种：
   - `"split_vs"`: `data` = `{{"left_label","left_value","left_sub","right_label","right_value","right_sub"}}`
   - `"stat_hero"`: `data` = `{{"stat_label","stat_value","stat_sub","bullets":["...","..."]}}`
   - `"benchmark_bar"`: `data` = `{{"bar_label","bar_value","percent":35,"bar_note","cards":[{{"label","title","value"}}]}}`
   - `"headline_cards"`: `data` = `{{"cards":[{{"tag","body"}}]}}`（2–3张卡片）
   - `"poll_cta"`: `data` = `{{"option_a","option_b","cta"}}`（用于最后一个结尾互动场景）

必须返回严格符合以下结构的 JSON 对象：
{{
  "storyboard": {{
    "brand": "硅谷 AI 前沿快报",
    "date_label": "{date_label}",
    "scenes": [
      {{
        "layout": "split_vs",
        "kicker": "SILICON VALLEY BREAKING",
        "title": "标题不超过14字",
        "color": [255, 46, 76],
        "source": "来源：...",
        "flash": false,
        "pre_pause": 0.15,
        "data": {{}},
        "lines": [
          {{"spoken": "口播句子", "html": "带高亮的字幕句子"}}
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
    "title": "吸睛短标题(10-16字，适合做微信视频号短标题与封面大字，不要带#Shorts)",
    "description": "适合微信视频号的发布文案(60-110字，精炼概括今日硅谷AI核心反差/看点，结尾附5个中文热门话题标签如 #硅谷AI #人工智能 #大模型 #AI前沿 #科技早报，不要带#Shorts)"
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
    raw_title = ""
    raw_desc = ""
    if isinstance(wechat_meta, dict):
        raw_title = str(wechat_meta.get("title") or "").strip()
        raw_desc = str(wechat_meta.get("description") or "").strip()

    if not raw_title:
        yt_title = str(yt_meta.get("title") or "").strip()
        yt_title = re.sub(r"\s*#Shorts\b", "", yt_title, flags=re.IGNORECASE).strip()
        raw_title = yt_title
    raw_title = re.sub(r"\s*#Shorts\b", "", raw_title, flags=re.IGNORECASE).strip()
    if len(raw_title) > 16:
        # Prefer first clause before punctuation if still meaningful, else trim to 16 chars
        first_clause = re.split(r"[！？!?，,。|｜]", raw_title)[0].strip()
        raw_title = first_clause[:16] if len(first_clause) >= 6 else raw_title[:16]
    if not raw_title:
        raw_title = f"硅谷AI前沿每日情报{report_date[5:].replace('-', '')}"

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
                bullets.append(cleaned)
                if len(bullets) >= 3:
                    break
        if bullets:
            summary = "；".join(b.rstrip("。；;") for b in bullets)
            if len(summary) > 130:
                summary = summary[:127].rstrip("，、；;") + "…"
            raw_desc = f"{report_date[5:].replace('-', '月')}日硅谷AI前沿看点：{summary}。#硅谷AI #人工智能 #大模型 #AI前沿 #科技早报"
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
