"""Generate a 5-scene vertical short-video storyboard from the daily news report."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from .config import AppConfig
from .fetcher import NewsItem
from .summarizer import call_gemini_with_fallback, call_openai, resolve_ai_provider

logger = logging.getLogger(__name__)

VALID_THEMES = {"orbital", "robotics", "datacenter"}


@dataclass
class StorySlide:
    badge: str
    title_lines: list[str]
    body: str
    metrics: list[tuple[str, str]]
    footer: str
    theme: str
    accent_rgb: tuple[int, int, int]
    narration_lines: list[str]


@dataclass
class VideoStoryboard:
    report_date: str
    date_dot: str
    total_raw_hint: int
    cover_tags: list[str]
    cover_narration: list[str]
    stories: list[StorySlide] = field(default_factory=list)
    outro_headline: str = "AI 算力与产业前沿"
    outro_quote: str = ""
    outro_narration: list[str] = field(default_factory=list)


_STORY_ACCENTS: list[tuple[int, int, int]] = [
    (118, 185, 0),   # NVIDIA emerald
    (56, 189, 248),  # Tesla / SpaceX sky blue
    (250, 204, 21),  # Editorial amber gold
]

_DEFAULT_THEMES = ["orbital", "robotics", "datacenter"]


def _build_storyboard_prompt(report_date: str, summary_md: str) -> str:
    return f"""你是顶级科技短视频编导。请把下面 {report_date} 的《马斯克 & 黄仁勋每日动态简报》改写为一条 **5 分镜竖屏口播短视频脚本**，严格只输出合法 JSON（不要 Markdown 代码块，不要任何多余解释）。

JSON 格式要求：
{{
  "cover_tags": ["01 四个字标签", "02 四个字标签", "03 四个字标签"],
  "cover_narration": ["12月1日科技简报", "30秒速览马斯克与黄仁勋最新动态"],
  "stories": [
    {{
      "badge": "01 · 四个字主题",
      "title_lines": ["第一行标题(6-9字)", "第二行标题(6-9字)"],
      "body": "精炼中文摘要，60到85字之间，事实严格来自简报",
      "metrics": [["标签1(4字)", "关键词1(<=10字)"], ["标签2(4字)", "关键词2(<=10字)"]],
      "footer": "来源：媒体1 · 媒体2 · 每日科技简报",
      "theme": "orbital",
      "narration_lines": [
        "第一条，简短主题(<=16字)",
        "核心事件第一句(<=20字)",
        "核心进展第二句(<=20字)"
      ]
    }}
  ],
  "outro_headline": "总结短标题(8-12字)",
  "outro_quote": "2到3段精炼关联观察，总计70-110字，用\\n\\n分段",
  "outro_narration": [
    "总结句第一句(<=20字)",
    "总结句第二句(<=20字)",
    "每天上午九点，简报自动送达"
  ]
}}

严格约束：
1. stories 必须恰好包含 **3 条**（覆盖今日最重磅的马斯克/SpaceX/Tesla 与 黄仁勋/NVIDIA 动态）。
2. theme 只能从 "orbital"（太空/SpaceX/算力上星）、"robotics"（特斯拉/机器人/汽车/马斯克）、"datacenter"（英伟达/芯片/AI基建/听证会）中选择，尽量 3 条不重复。
3. **每一条 narration_lines（用于同步单行字幕与语音播报）必须控制在 6~20 个字以内**，口语化自然顺口，不要带括号或链接。
4. cover_narration 里的日期请使用 {report_date} 对应的中文月日（如“12月1日科技简报”）。

以下是今日简报正文：
{summary_md[:4500]}
"""


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in AI storyboard response")
    return json.loads(text[start : end + 1])


def _clean_narration(lines: list[Any], fallback: list[str]) -> list[str]:
    cleaned: list[str] = []
    for line in lines or []:
        s = re.sub(r"https?://\S+", "", str(line)).strip()
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
        s = re.sub(r"[*_`#]", "", s).strip()
        if s:
            cleaned.append(s[:26])
    return cleaned if cleaned else fallback


def _cn_month_day(report_date: str) -> str:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", report_date)
    if not m:
        return report_date
    return f"{int(m.group(2))}月{int(m.group(3))}日"


def _parse_storyboard_dict(
    data: dict[str, Any],
    report_date: str,
    total_items: int,
) -> VideoStoryboard:
    date_dot = report_date.replace("-", ".")
    cn_md = _cn_month_day(report_date)

    raw_tags = [str(t).strip()[:12] for t in (data.get("cover_tags") or []) if str(t).strip()]
    while len(raw_tags) < 3:
        raw_tags.append(f"0{len(raw_tags) + 1} 前沿动态")
    cover_tags = raw_tags[:3]

    cover_narration = _clean_narration(
        data.get("cover_narration") or [],
        [f"{cn_md}科技简报", "30秒速览马斯克与黄仁勋最新动态"],
    )

    stories_raw = data.get("stories") or []
    if len(stories_raw) < 3:
        raise ValueError(f"Expected 3 stories, got {len(stories_raw)}")

    stories: list[StorySlide] = []
    for idx, entry in enumerate(stories_raw[:3]):
        title_lines = [str(t).strip()[:14] for t in (entry.get("title_lines") or []) if str(t).strip()]
        if not title_lines:
            title_lines = ["今日科技重磅动态"]
        title_lines = title_lines[:2]

        body = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", str(entry.get("body", ""))).strip()
        body = re.sub(r"[*_`]", "", body)[:110] or "详见今日完整文字简报。"

        metrics: list[tuple[str, str]] = []
        for pair in (entry.get("metrics") or [])[:2]:
            if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                metrics.append((str(pair[0]).strip()[:8], str(pair[1]).strip()[:14]))

        theme = str(entry.get("theme", "")).strip().lower()
        if theme not in VALID_THEMES:
            theme = _DEFAULT_THEMES[idx % len(_DEFAULT_THEMES)]

        badge = str(entry.get("badge") or f"0{idx + 1} · 焦点动态").strip()[:16]
        footer = str(entry.get("footer") or "来源：每日科技简报 · 自动聚合").strip()[:48]
        narr = _clean_narration(
            entry.get("narration_lines") or [],
            [badge.replace("·", "，"), title_lines[0]],
        )

        stories.append(
            StorySlide(
                badge=badge,
                title_lines=title_lines,
                body=body,
                metrics=metrics,
                footer=footer,
                theme=theme,
                accent_rgb=_STORY_ACCENTS[idx % len(_STORY_ACCENTS)],
                narration_lines=narr,
            )
        )

    outro_headline = str(data.get("outro_headline") or "前沿算力 × 产业趋势").strip()[:16]
    outro_quote = str(data.get("outro_quote") or "").strip()[:180]
    if not outro_quote:
        outro_quote = "马斯克旗下企业与英伟达正在人工智能算力、航天与机器人赛道持续加速演进。"

    outro_narration = _clean_narration(
        data.get("outro_narration") or [],
        ["以上就是今日马斯克与黄仁勋核心动态", "每天上午九点，简报自动送达"],
    )

    return VideoStoryboard(
        report_date=report_date,
        date_dot=date_dot,
        total_raw_hint=total_items,
        cover_tags=cover_tags,
        cover_narration=cover_narration,
        stories=stories,
        outro_headline=outro_headline,
        outro_quote=outro_quote,
        outro_narration=outro_narration,
    )


def build_fallback_storyboard(
    report_date: str,
    news_by_category: dict[str, list[NewsItem]],
    summary_md: str = "",
) -> VideoStoryboard:
    """Deterministic fallback storyboard built directly from fetched RSS items."""
    date_dot = report_date.replace("-", ".")
    cn_md = _cn_month_day(report_date)
    musk_items = news_by_category.get("musk", [])
    jensen_items = news_by_category.get("jensen", [])
    total = len(musk_items) + len(jensen_items)

    def _pick(items: list[NewsItem], idx: int, default_title: str, default_src: str) -> tuple[str, str]:
        if idx < len(items):
            return items[idx].title, items[idx].source
        return default_title, default_src

    m1_t, m1_s = _pick(musk_items, 0, "SpaceX 与 Tesla 最新产业进展", "综合资讯")
    m2_t, m2_s = _pick(musk_items, 1, "xAI 与马斯克旗下公司最新动态", "综合资讯")
    j1_t, j1_s = _pick(jensen_items, 0, "黄仁勋与英伟达 AI 算力最新动态", "综合资讯")

    stories = [
        StorySlide(
            badge="01 · 马斯克焦点",
            title_lines=["马斯克旗下公司", "今日核心动向"],
            body=f"{m1_t[:88]}",
            metrics=[("关注主体", "SpaceX / Tesla"), ("主要来源", m1_s[:12])],
            footer=f"来源：{m1_s} · 每日科技简报",
            theme="orbital",
            accent_rgb=_STORY_ACCENTS[0],
            narration_lines=["第一条，关注马斯克最新动态", "旗下航天与电动车板块今日迎来重要进展"],
        ),
        StorySlide(
            badge="02 · 产业与创新",
            title_lines=["特斯拉与 xAI", "前沿布局速览"],
            body=f"{m2_t[:88]}",
            metrics=[("核心赛道", "AI / 机器人"), ("主要来源", m2_s[:12])],
            footer=f"来源：{m2_s} · 每日科技简报",
            theme="robotics",
            accent_rgb=_STORY_ACCENTS[1],
            narration_lines=["第二条，特斯拉与AI布局", "自动驾控与智能算力基础设施持续推进"],
        ),
        StorySlide(
            badge="03 · 黄仁勋 & 英伟达",
            title_lines=["英伟达 AI 芯片", "与生态最新消息"],
            body=f"{j1_t[:88]}",
            metrics=[("关注主体", "NVIDIA"), ("主要来源", j1_s[:12])],
            footer=f"来源：{j1_s} · 每日科技简报",
            theme="datacenter",
            accent_rgb=_STORY_ACCENTS[2],
            narration_lines=["第三条，黄仁勋与英伟达动态", "全球AI算力生态与市场动向备受瞩目"],
        ),
    ]

    return VideoStoryboard(
        report_date=report_date,
        date_dot=date_dot,
        total_raw_hint=total,
        cover_tags=["01 马斯克动态", "02 产业前沿", "03 英伟达算力"],
        cover_narration=[f"{cn_md}科技简报", "30秒速览马斯克与黄仁勋最新动态"],
        stories=stories,
        outro_headline="前沿算力 × 科技格局",
        outro_quote=(
            "完整原文链接与深度摘要已同步归档至 GitHub 仓库与邮箱。\n\n"
            "持续追踪马斯克与黄仁勋及其核心企业的一线变化。"
        ),
        outro_narration=["以上就是今日核心科技简报", "每天上午九点，简报自动送达"],
    )


def generate_storyboard(
    report_date: str,
    summary_md: str,
    news_by_category: dict[str, list[NewsItem]],
    config: AppConfig,
) -> VideoStoryboard:
    """Ask the configured AI model for a crisp 5-scene storyboard, falling back cleanly."""
    total_items = sum(len(v) for v in news_by_category.values())
    provider, model = resolve_ai_provider(config)

    if provider == "none" or not summary_md.strip():
        return build_fallback_storyboard(report_date, news_by_category, summary_md)

    prompt = _build_storyboard_prompt(report_date, summary_md)
    try:
        if provider == "gemini":
            raw, used = call_gemini_with_fallback(
                prompt,
                config.gemini_api_key,
                primary_model=model,
                allow_fallback=not bool(config.ai_model),
            )
            logger.info("Generated video storyboard via Gemini (%s).", used)
        else:
            raw = call_openai(
                prompt,
                config.openai_api_key,
                config.openai_base_url,
                model,
            )
            logger.info("Generated video storyboard via OpenAI (%s).", model)
        parsed = _extract_json_object(raw)
        return _parse_storyboard_dict(parsed, report_date=report_date, total_items=total_items)
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI storyboard generation failed (%s); using fallback storyboard.", exc)
        return build_fallback_storyboard(report_date, news_by_category, summary_md)
