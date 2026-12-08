"""AI summarization (Gemini / OpenAI-compatible) with graceful RSS fallback."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime

from .config import AppConfig
from .fetcher import NewsItem

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_MODEL = "gemini-flash-lite-latest"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"


def build_news_prompt(
    news_by_category: dict[str, list[NewsItem]],
    config: AppConfig,
    report_date: str,
) -> str:
    sections: list[str] = []
    for cat in config.categories:
        items = news_by_category.get(cat.id, [])
        lines = [f"### {cat.name}（{cat.description}）"]
        if not items:
            lines.append("- 今日暂无抓取到相关新闻。")
        else:
            for idx, item in enumerate(items, start=1):
                pub = item.published_local_str(config.tz)
                lines.append(
                    f"{idx}. [{item.tag}] {item.title}\n"
                    f"   - 来源: {item.source} | 时间: {pub}\n"
                    f"   - 链接: {item.link}"
                )
        sections.append("\n".join(lines))

    raw_feed_text = "\n\n".join(sections)

    return f"""你是一位资深科技与资本市场资讯编辑。请根据以下在 {report_date}（北京时间）抓取到的最新 RSS 新闻列表，为我撰写一份简洁、高信息密度的**中文每日动态简报**。

要求：
1. **严格基于提供的新闻素材**，不要编造未出现的事实或数据；若某条新闻是英文标题，请自然准确地翻译并提炼核心动态。
2. 合并高度重复的同一事件报道，优先保留最具信息量的进展（产品发布、财报/股价异动、算力与芯片进展、航天发射、AI 模型、监管与合作等）。
3. 每条重点动态都必须保留原始 Markdown 超链接 `[来源](链接)`，方便点击查看原文。
4. 使用以下 Markdown 结构输出（不要包裹在 ```markdown 代码块里）：

## 今日核心要点
用 3~5 条简短要点概括今天最值得关注的事件（每条 1~2 句话）。

## 一、马斯克及旗下公司动态
按公司/主题分组（如 Tesla、SpaceX / Starlink、xAI / Grok、X / Neuralink / 马斯克本人，仅列出今天有新闻的分组），每条用精炼中文概括事件核心并附上原文链接。

## 二、黄仁勋及英伟达动态
概括黄仁勋个人发言/动向及 NVIDIA 在 AI 芯片（Blackwell/Rubin 等）、合作生态、财报/市场方面的最新进展，并附上原文链接。

## 三、关联观察
用 2~3 句话简评今日动态对 AI 算力、自动驾驶或科技行业格局的潜在影响（如果今日无明显关联，可简短总结今日整体信号）。

以下是今日原始新闻素材：

{raw_feed_text}
"""


_RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}


def _post_json(
    url: str,
    payload: dict,
    headers: dict[str, str],
    timeout: int = 60,
    retries: int = 3,
    backoff_seconds: float = 3.0,
) -> dict:
    data = json.dumps(payload).encode("utf-8")
    last_err: Exception | None = None

    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:400]
            except Exception:  # noqa: BLE001
                pass
            err = RuntimeError(f"HTTP {exc.code} {exc.reason}: {body}")
            if exc.code in _RETRYABLE_HTTP_CODES and attempt < retries:
                delay = backoff_seconds * (2**attempt)
                logger.warning(
                    "Transient AI API error (HTTP %d); retrying in %.1fs (%d/%d)...",
                    exc.code,
                    delay,
                    attempt + 1,
                    retries,
                )
                time.sleep(delay)
                last_err = err
                continue
            raise err from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt < retries:
                delay = backoff_seconds * (2**attempt)
                logger.warning(
                    "Transient AI network error (%s); retrying in %.1fs (%d/%d)...",
                    exc,
                    delay,
                    attempt + 1,
                    retries,
                )
                time.sleep(delay)
                last_err = exc
                continue
            raise

    assert last_err is not None
    raise last_err


def call_gemini(
    prompt: str,
    api_key: str,
    model: str,
    retries: int = 2,
) -> str:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.3,
        },
    }
    resp = _post_json(
        url,
        payload,
        headers={"Content-Type": "application/json"},
        retries=retries,
    )
    candidates = resp.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini returned no candidates: {resp}")
    parts = candidates[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts).strip()
    if not text:
        raise RuntimeError(f"Gemini returned empty text: {resp}")
    return text


def list_available_gemini_flash_models(api_key: str, exclude: str = "") -> list[str]:
    """Query Gemini /v1beta/models to discover available generateContent flash models."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not list Gemini models for fallback: %s", exc)
        return []

    skip_tokens = ("image", "tts", "audio", "embedding", "robotics", "computer-use", "live", "omni")
    candidates: list[str] = []
    for entry in data.get("models") or []:
        methods = entry.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        raw_name = entry.get("name", "")
        name = raw_name.removeprefix("models/")
        lower = name.lower()
        if not name or name == exclude:
            continue
        if "gemini" not in lower or "flash" not in lower:
            continue
        if any(tok in lower for tok in skip_tokens):
            continue
        candidates.append(name)

    # Prefer newest version names first (e.g., gemini-3.8-flash-lite before older models)
    candidates.sort(reverse=True)
    return candidates


def call_gemini_with_fallback(
    prompt: str,
    api_key: str,
    primary_model: str,
    allow_fallback: bool = True,
) -> tuple[str, str]:
    """Try primary Gemini model, then auto-discovered flash models on 404/503."""
    try:
        return call_gemini(prompt, api_key, primary_model, retries=2), primary_model
    except Exception as primary_err:  # noqa: BLE001
        if not allow_fallback:
            raise
        logger.warning(
            "Primary Gemini model %s failed (%s); discovering fallback models...",
            primary_model,
            primary_err,
        )
        fallbacks = list_available_gemini_flash_models(api_key, exclude=primary_model)
        logger.info("Discovered Gemini fallback candidates: %s", fallbacks[:5])
        last_err: Exception = primary_err
        for model in fallbacks[:4]:
            try:
                logger.info("Retrying summary via Gemini fallback model (%s)...", model)
                return call_gemini(prompt, api_key, model, retries=1), model
            except Exception as err:  # noqa: BLE001
                logger.warning("Gemini fallback model %s failed: %s", model, err)
                last_err = err
        raise last_err


def call_openai(prompt: str, api_key: str, base_url: str, model: str) -> str:
    url = f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.3,
        "messages": [
            {
                "role": "system",
                "content": "你是一位专业的科技与商业资讯编辑，擅长撰写简洁准确的中文每日新闻简报。",
            },
            {"role": "user", "content": prompt},
        ],
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    resp = _post_json(url, payload, headers=headers)
    choices = resp.get("choices") or []
    if not choices:
        raise RuntimeError(f"OpenAI returned no choices: {resp}")
    text = (choices[0].get("message", {}).get("content") or "").strip()
    if not text:
        raise RuntimeError(f"OpenAI returned empty content: {resp}")
    return text


def build_fallback_summary(
    news_by_category: dict[str, list[NewsItem]],
    config: AppConfig,
    reason: str,
) -> str:
    lines = [
        f"> **说明**：当前未启用 AI 摘要（{reason}），以下为自动抓取并去重后的原始新闻速览。"
        "在 GitHub Repository Secrets 中配置 `GEMINI_API_KEY` 或 `OPENAI_API_KEY` 后即可自动生成中文 AI 摘要。",
        "",
    ]
    for cat in config.categories:
        items = news_by_category.get(cat.id, [])
        lines.append(f"## {cat.name}")
        lines.append("")
        if not items:
            lines.append("- 今日暂无抓取到相关新闻。")
        else:
            for item in items:
                pub = item.published_local_str(config.tz)
                lines.append(
                    f"- **[{item.tag}]** [{item.title}]({item.link}) — *{item.source}*（{pub}）"
                )
        lines.append("")
    return "\n".join(lines).strip()


def resolve_ai_provider(config: AppConfig) -> tuple[str, str]:
    """Return (provider, model). Provider is 'gemini', 'openai', or 'none'."""
    explicit = config.ai_provider
    if explicit == "gemini" and config.gemini_api_key:
        return "gemini", config.ai_model or DEFAULT_GEMINI_MODEL
    if explicit == "openai" and config.openai_api_key:
        return "openai", config.ai_model or DEFAULT_OPENAI_MODEL

    if config.gemini_api_key:
        return "gemini", config.ai_model or DEFAULT_GEMINI_MODEL
    if config.openai_api_key:
        return "openai", config.ai_model or DEFAULT_OPENAI_MODEL
    return "none", ""


def summarize_news(
    news_by_category: dict[str, list[NewsItem]],
    config: AppConfig,
    report_date: str | None = None,
) -> tuple[str, str]:
    """Return (summary_markdown, ai_engine_label)."""
    total_items = sum(len(v) for v in news_by_category.values())
    if total_items == 0:
        return (
            "今日未能从 RSS 源抓取到新资讯，请检查网络状态或稍后手动重新触发工作流。",
            "None (No items)",
        )

    date_str = report_date or datetime.now(config.tz).strftime("%Y-%m-%d")
    provider, model = resolve_ai_provider(config)

    if provider == "none":
        logger.info("No AI API key configured; using fallback RSS digest.")
        return build_fallback_summary(news_by_category, config, "未检测到 API Key"), "Fallback (RSS)"

    prompt = build_news_prompt(news_by_category, config, date_str)
    try:
        if provider == "gemini":
            logger.info("Generating summary via Gemini (%s)...", model)
            text, used_model = call_gemini_with_fallback(
                prompt,
                config.gemini_api_key,
                primary_model=model,
                allow_fallback=not bool(config.ai_model),
            )
            return text, f"Gemini ({used_model})"
        if provider == "openai":
            logger.info("Generating summary via OpenAI-compatible API (%s)...", model)
            text = call_openai(
                prompt,
                config.openai_api_key,
                config.openai_base_url,
                model,
            )
            return text, f"OpenAI ({model})"
    except (urllib.error.URLError, TimeoutError, OSError, RuntimeError, KeyError, ValueError) as exc:
        logger.error("AI summarization failed (%s/%s): %s", provider, model, exc)
        return (
            build_fallback_summary(news_by_category, config, f"AI 调用失败: {exc}"),
            f"Fallback (AI error: {provider})",
        )

    return build_fallback_summary(news_by_category, config, "未识别的 AI 提供商"), "Fallback (RSS)"
