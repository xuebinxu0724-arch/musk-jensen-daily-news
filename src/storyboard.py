"""Generate a Warm Print Editorial (WSJ / FT style) vertical short-video storyboard
plus WeChat Channels & YouTube Shorts publish copy.
"""

from __future__ import annotations

import html as html_lib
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
VALID_INSET_KEYS = {
    "musk",
    "jensen",
    "jensen_stage",
    "nvidia_hq",
    "spacex_launch",
    "tesla_modely",
}

_EDITORIAL_ACCENT_HEX: list[str] = [
    "#C8281E",  # WSJ / Economist editorial crimson
    "#1F5B8C",  # Broadsheet deep slate blue
    "#1E6B3A",  # Financial Times / NVIDIA deep pine green
    "#9E2A2B",  # Archival burgundy
]

_STORY_ACCENTS: list[tuple[int, int, int]] = [
    (200, 40, 30),
    (31, 91, 140),
    (30, 107, 58),
    (158, 42, 43),
]

_DEFAULT_THEMES = ["orbital", "robotics", "datacenter"]

_DEFAULT_INSET_BY_THEME = {
    "orbital": ("jensen_stage", "JENSEN HUANG · NVIDIA"),
    "robotics": ("musk", "ELON MUSK · TESLA"),
    "datacenter": ("nvidia_hq", "NVIDIA HQ · SANTA CLARA"),
}

_DEFAULT_CAPTION_BY_THEME = {
    "orbital": "SPACEX LAUNCH ARCHIVE",
    "robotics": "TESLA MODEL Y",
    "datacenter": "NVIDIA SILICON ARCHITECTURE",
}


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
    # Version A Warm Print Editorial fields (optional, auto-populated with clean defaults)
    section: str = ""
    location: str = ""
    headline: str = ""
    highlight_phrase: str = ""
    stat_num: str = ""
    stat_label: str = ""
    photo_query: str = ""
    inset_key: str = ""
    photo_caption: str = ""
    inset_caption: str = ""
    accent_hex: str = "#C8281E"
    subtitle_lines: list[str] = field(default_factory=list)


@dataclass
class PublishCopy:
    wechat_title: str
    wechat_cover_subtitle: str
    wechat_description: str
    youtube_title: str
    youtube_description: str
    youtube_tags: list[str] = field(default_factory=list)

    def format_wechat_text_file(self, report_date: str, video_url: str = "", cover_url: str = "") -> str:
        lines = [
            f"=== 微信视频号一键发布素材（{report_date}） ===",
            "",
            "【短标题 / 封面大字】",
            self.wechat_title,
            "",
            "【正文描述 + 话题标签（直接全选复制粘贴到视频号发布框）】",
            self.wechat_description,
            "",
        ]
        if video_url:
            lines.extend(["【今日 MP4 视频直链】", video_url, ""])
        if cover_url:
            lines.extend(["【今日 9:16 封面图直链】", cover_url, ""])
        return "\n".join(lines).strip() + "\n"


@dataclass
class VideoStoryboard:
    report_date: str
    date_dot: str
    total_raw_hint: int
    cover_tags: list[str]
    cover_narration: list[str]
    stories: list[StorySlide] = field(default_factory=list)
    outro_headline: str = "算力扩张与产业变局"
    outro_quote: str = ""
    outro_narration: list[str] = field(default_factory=list)
    publish_copy: PublishCopy | None = None
    # Version A Warm Print Editorial cover & outro metadata
    cover_headline: str = ""
    cover_highlight: str = ""
    cover_stat_num: str = ""
    cover_stat_label: str = ""
    cover_stat_desc: str = ""
    cover_subtitle_lines: list[str] = field(default_factory=list)
    outro_highlight: str = ""
    outro_stat_num: str = "A / B"
    outro_stat_label: str = ""
    outro_subtitle_lines: list[str] = field(default_factory=list)


def _build_storyboard_prompt(report_date: str, summary_md: str) -> str:
    cn_md = _cn_month_day(report_date)
    return f"""你是《华尔街日报》/《金融时报》风格的资深中文科技财经短视频编导。请把下面 {report_date} 的《马斯克 & 黄仁勋每日动态简报》改写为一条 **暖纸报刊拼贴风（9:16 竖屏）深度速报短视频脚本**，并生成可直接发布的微信视频号与 YouTube Shorts 文案。严格只输出合法 JSON（不要 Markdown 代码块，不要任何多余解释）。

核心去“AI味”风格要求：
- 像真实财经专栏记者娓娓道来，**严禁使用**“AI主播”“30秒速览”“第一条，关注……”“每天晚间，简报自动送达”“Powered by AI”等机械模板腔。
- 严格基于简报事实，不得编造数字、机构或引语。
- **字数硬红线（超长会被截断，必须严格遵守且每项都是完整句）**：
  - `cover_headline`：**12–16 字**完整短标题（严禁超 16 字，避免单字换行）。
  - `cover_stat_desc`：**14–26 字**完整一句话（严禁超 28 字）。
  - 每幕 `headline`：**12–16 字**完整短标题；`body`：**18–30 字**完整一句话。
  - `publish.wechat_title`：**8–16 字完整短句**（微信视频号硬性上限 16 字，绝不能超过 16 字，不要用“：”拼接后半句）。
  - `publish.wechat_cover_subtitle`：**10–18 字完整短句**（绝不能超过 20 字）。
  - `publish.wechat_description`：**60–110 字**，必须与本视频 `stories` 实际讲到的核心事件一一对应（严禁漏掉封面重点或与视频脱节），结尾附 5 个热门话题标签。
- **数字格式区分**：**仅 `narration_lines` 口播台词**把数字写成中文读法（如“十五点二”“九十三万”）；其余所有画面文字（`headline`、`body`、`stat_desc`、`subtitle_lines`、`wechat_title`、`wechat_description`）必须使用简洁阿拉伯数字（如“15.2”“93万”“370万”）。

JSON 结构如下：
{{
  "cover_headline": "开篇双雄封面大标题(严格12-16字完整句，点出今日两大焦点反差)",
  "cover_highlight": "cover_headline中需要荧光笔高亮的4-7字短语",
  "cover_stat_num": "封面大数字或关键词(2-6字符，如 370万 / 93万 / 双线)",
  "cover_stat_label": "封面数字短标签(8-14字)",
  "cover_stat_desc": "封面一句话副标(严格14-26字完整句，用阿拉伯数字)",
  "cover_tags": ["今日焦点1(<=8字)", "今日焦点2(<=8字)", "今日焦点3(<=8字)"],
  "cover_narration": [
    "{cn_md}，马斯克和黄仁勋，再次站上风暴眼。",
    "一句话点出今天最核心的看点与反差。"
  ],
  "cover_subtitle_lines": [
    "{cn_md}，<b>马斯克</b>和<b>黄仁勋</b>再次站上风暴眼",
    "对应第二句的精炼字幕，可用<b>高亮</b>"
  ],
  "stories": [
    {{
      "section": "栏目名 · ENGLISH TAG（如 航天与算力 · SPACEX × NVIDIA）",
      "location": "机构或地点大写英文（如 WALL STREET · WEDBUSH）",
      "badge": "01 · 四个字主题",
      "headline": "报纸卡片标题(严格12-16字完整句，用阿拉伯数字)",
      "highlight_phrase": "headline中用荧光笔高亮的4-7字短语",
      "title_lines": ["第一行(6-8字)", "第二行(6-8字)"],
      "stat_num": "卡片大数字(2-6字符，如 370万 / $112 / 93万)",
      "stat_label": "大数字主说明(8-14字)",
      "body": "一句精炼事实补充(严格18-30字完整句，用阿拉伯数字)",
      "metrics": [["标签1(4字)", "关键词1(<=10字)"], ["标签2(4字)", "关键词2(<=10字)"]],
      "footer": "信源：媒体1 / 媒体2",
      "theme": "orbital",
      "photo_query": "2-3 concise English documentary photo keywords (e.g. 'SpaceX Falcon 9 launch', 'Tesla Model Y', 'Singapore skyline', 'semiconductor wafer')",
      "photo_caption": "UPPERCASE SHORT PHOTO CAPTION (<=28 chars)",
      "inset_key": "jensen_stage",
      "inset_caption": "JENSEN HUANG · NVIDIA",
      "narration_lines": [
        "自然口语切入句(10-20字，数字用中文读法)",
        "核心事实展开句(16-30字，数字用中文读法)",
        "延展背景或影响句(14-26字，数字用中文读法)"
      ],
      "subtitle_lines": [
        "对应第1句精炼字幕(<=20字，用阿拉伯数字)",
        "对应第2句字幕，含<b>关键词</b>(<=22字，用阿拉伯数字)",
        "对应第3句字幕，含<b>关键词</b>(<=22字，用阿拉伯数字)"
      ]
    }}
  ],
  "outro_headline": "收尾观察问句(严格12-16字完整句，引发思考)",
  "outro_highlight": "outro_headline中高亮的4-7字短语",
  "outro_stat_num": "A / B",
  "outro_stat_label": "A：观点一(<=9字)  |  B：观点二(<=9字)",
  "outro_quote": "欢迎在评论区留下你的判断（12-26字）",
  "outro_narration": [
    "一句总结今日两大主线反差(16-26字)",
    "一句自然抛出 A/B 互动提问并引导评论区聊聊(16-28字)"
  ],
  "outro_subtitle_lines": [
    "对应第1句字幕，含<b>高亮</b>(<=22字)",
    "对应第2句互动问句字幕(<=22字)"
  ],
  "publish": {{
    "wechat_title": "吸睛完整短标题(严格8-16字，绝不超16字，直接做视频号短标题与封面大字)",
    "wechat_cover_subtitle": "完整封面副标题(严格10-18字，与stories核心一致)",
    "wechat_description": "微信视频号发布文案(60-110字完整句，准确涵盖视频内全部stories重点，用阿拉伯数字，结尾附5个话题标签如 #马斯克 #黄仁勋 #英伟达 #特斯拉 #SpaceX)",
    "youtube_title": "YouTube Shorts 吸睛标题(30-75字，中英关键词结合，结尾必须包含 #Shorts)",
    "youtube_description": "YouTube Shorts 简介(对应视频全部stories的3-4条要点总结 + #Shorts #ElonMusk #JensenHuang #NVIDIA #SpaceX #AI)",
    "youtube_tags": ["马斯克", "黄仁勋", "英伟达", "特斯拉", "SpaceX", "Elon Musk", "Jensen Huang", "NVIDIA", "Tesla", "AI", "Shorts"]
  }}
}}

严格约束：
1. stories 包含 **3 到 4 条**核心新闻（必须同时覆盖马斯克旗下与黄仁勋/英伟达的当日重点）。
2. theme 只能从 "orbital"（SpaceX/星链/航天）、"robotics"（特斯拉/FSD/机器人/xAI）、"datacenter"（英伟达/芯片/合规/算力）中选择。
3. inset_key 只能从 "musk"、"jensen"、"jensen_stage"、"nvidia_hq"、"spacex_launch"、"tesla_modely" 中选择，尽量各幕不重复。
4. publish.youtube_title 必须以 `#Shorts` 结尾且不超过 95 字符；publish.wechat_title 绝对不能超过 16 字。

以下是今日简报正文：
{summary_md[:4800]}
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


def _clean_narration(lines: list[Any], fallback: list[str], max_len: int = 44) -> list[str]:
    cleaned: list[str] = []
    for line in lines or []:
        s = re.sub(r"https?://\S+", "", str(line)).strip()
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
        s = re.sub(r"</?b>", "", s, flags=re.IGNORECASE)
        s = re.sub(r"[*_`#]", "", s).strip()
        if s:
            cleaned.append(s[:max_len])
    return cleaned if cleaned else fallback


def sanitize_subtitle_html(raw: str) -> str:
    """Escape arbitrary HTML while preserving only safe <b>...</b> keyword highlights."""
    cleaned = re.sub(r"https?://\S+", "", str(raw or "")).strip()
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    tokens = re.split(r"(<b>.*?</b>)", cleaned, flags=re.IGNORECASE)
    parts: list[str] = []
    for tok in tokens:
        m = re.fullmatch(r"<b>(.*?)</b>", tok, flags=re.IGNORECASE)
        if m:
            inner = html_lib.escape(re.sub(r"<[^>]+>", "", m.group(1)).strip())
            if inner:
                parts.append(f"<b>{inner}</b>")
        else:
            parts.append(html_lib.escape(re.sub(r"<[^>]+>", "", tok)))
    return "".join(parts).strip()


def _align_subtitle_lines(
    raw_subs: list[Any] | None,
    narration_lines: list[str],
) -> list[str]:
    cleaned_subs = [sanitize_subtitle_html(str(s)) for s in (raw_subs or []) if str(s).strip()]
    out: list[str] = []
    for i, spoken in enumerate(narration_lines):
        if i < len(cleaned_subs) and cleaned_subs[i]:
            out.append(cleaned_subs[i])
        else:
            out.append(html_lib.escape(spoken[:26]))
    return out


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
    """Trim Chinese editorial text cleanly at clause boundaries; never leave dangling punctuation or half-words."""
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    text = re.sub(r"\s*#Shorts\b", "", text, flags=re.IGNORECASE).strip()
    dangling = " ：:，,、；;—-·（(《“【|"
    text = text.rstrip(dangling)
    if not text:
        return fallback[:max_len] if fallback else ""
    if len(text) <= max_len:
        return text

    # First strip trailing parenthetical suffixes like "（2026-12-29）" if that makes it fit cleanly
    no_paren = re.sub(r"[（(][^）)]*[）)]\s*$", "", text).rstrip(dangling)
    if min_len <= len(no_paren) <= max_len:
        return no_paren

    # Split into clauses preserving internal punctuation so we can pick the longest complete prefix <= max_len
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

    # Check if splitting before opening bracket yields a clean phrase
    before_paren = re.split(r"[（(]", text)[0].rstrip(dangling)
    if min_len <= len(before_paren) <= max_len:
        return before_paren

    if fallback:
        fb = fallback.strip().rstrip(dangling)
        if len(fb) <= max_len:
            return fb

    return text[:max_len].rstrip(dangling)


def _build_default_publish_copy(
    report_date: str,
    stories: list[StorySlide],
) -> PublishCopy:
    cn_md = _cn_month_day(report_date)
    h1 = (stories[0].headline or "".join(stories[0].title_lines)) if stories else "马斯克与黄仁勋最新动态"
    h2 = (stories[1].headline or "".join(stories[1].title_lines)) if len(stories) > 1 else "SpaceX 与 Tesla 进展"
    h3 = (stories[2].headline or "".join(stories[2].title_lines)) if len(stories) > 2 else "英伟达 AI 算力动态"

    wechat_title = _smart_trim_cn(h1, 16, min_len=6, fallback=f"{cn_md}马斯克黄仁勋速报")
    wechat_cover_subtitle = f"{cn_md} · 马斯克 & 黄仁勋速报"
    wechat_description = (
        f"【{cn_md}双雄速报】马斯克与黄仁勋今日核心动态：\n"
        f"1. {h1}\n2. {h2}\n3. {h3}\n"
        "#马斯克 #黄仁勋 #英伟达 #特斯拉 #SpaceX #AI前沿"
    )
    yt_title = f"{cn_md}双雄速报：{h1[:42]} | 马斯克 & 黄仁勋 #Shorts"
    yt_desc = (
        f"{report_date} 马斯克 & 黄仁勋每日科技财经速报：\n"
        f"• {h1}\n• {h2}\n• {h3}\n\n"
        "#Shorts #马斯克 #黄仁勋 #ElonMusk #JensenHuang #NVIDIA #Tesla #SpaceX #AI"
    )
    yt_tags = [
        "马斯克", "黄仁勋", "英伟达", "特斯拉", "SpaceX",
        "Elon Musk", "Jensen Huang", "NVIDIA", "Tesla", "AI", "Shorts",
    ]
    return PublishCopy(
        wechat_title=wechat_title,
        wechat_cover_subtitle=wechat_cover_subtitle,
        wechat_description=wechat_description,
        youtube_title=yt_title[:95],
        youtube_description=yt_desc,
        youtube_tags=yt_tags,
    )


def _parse_publish_copy(
    pub_raw: dict[str, Any] | None,
    report_date: str,
    stories: list[StorySlide],
) -> PublishCopy:
    default = _build_default_publish_copy(report_date, stories)
    if not isinstance(pub_raw, dict):
        return default

    wechat_title = _smart_trim_cn(
        str(pub_raw.get("wechat_title") or default.wechat_title),
        16,
        min_len=6,
        fallback=default.wechat_title,
    )
    wechat_sub = _smart_trim_cn(
        str(pub_raw.get("wechat_cover_subtitle") or default.wechat_cover_subtitle),
        22,
        min_len=6,
        fallback=default.wechat_cover_subtitle,
    )
    wechat_desc = str(pub_raw.get("wechat_description") or default.wechat_description).strip()[:500]
    if "#" not in wechat_desc:
        wechat_desc += "\n#马斯克 #黄仁勋 #英伟达 #SpaceX #AI前沿"

    yt_title = str(pub_raw.get("youtube_title") or default.youtube_title).strip()
    if "#shorts" not in yt_title.lower():
        yt_title = f"{yt_title[:86]} #Shorts"
    yt_title = yt_title[:98]

    yt_desc = str(pub_raw.get("youtube_description") or default.youtube_description).strip()[:2000]
    if "#shorts" not in yt_desc.lower():
        yt_desc += "\n\n#Shorts #ElonMusk #JensenHuang #NVIDIA #SpaceX #AI"

    raw_tags = pub_raw.get("youtube_tags") or default.youtube_tags
    yt_tags = [str(t).strip().lstrip("#")[:30] for t in raw_tags if str(t).strip()][:15]
    if not yt_tags:
        yt_tags = default.youtube_tags

    return PublishCopy(
        wechat_title=wechat_title,
        wechat_cover_subtitle=wechat_sub,
        wechat_description=wechat_desc,
        youtube_title=yt_title,
        youtube_description=yt_desc,
        youtube_tags=yt_tags,
    )


def _parse_storyboard_dict(
    data: dict[str, Any],
    report_date: str,
    total_items: int,
) -> VideoStoryboard:
    date_dot = report_date.replace("-", ".")
    cn_md = _cn_month_day(report_date)

    raw_tags = [str(t).strip()[:12] for t in (data.get("cover_tags") or []) if str(t).strip()]
    while len(raw_tags) < 3:
        raw_tags.append(f"焦点0{len(raw_tags) + 1}")
    cover_tags = raw_tags[:3]

    cover_narration = _clean_narration(
        data.get("cover_narration") or [],
        [f"{cn_md}，马斯克和黄仁勋再次站上焦点。", "一起来看看今天最值得关注的两大变化。"],
    )
    cover_subtitle_lines = _align_subtitle_lines(data.get("cover_subtitle_lines"), cover_narration)

    stories_raw = data.get("stories") or []
    if len(stories_raw) < 3:
        raise ValueError(f"Expected at least 3 stories, got {len(stories_raw)}")

    stories: list[StorySlide] = []
    for idx, entry in enumerate(stories_raw[:4]):
        title_lines = [str(t).strip()[:14] for t in (entry.get("title_lines") or []) if str(t).strip()]
        headline = _smart_trim_cn(str(entry.get("headline") or ""), 20, min_len=6)
        if not headline:
            headline = "".join(title_lines) if title_lines else "今日科技核心动态"
        if not title_lines:
            mid = max(6, len(headline) // 2)
            title_lines = [headline[:mid], headline[mid:]] if len(headline) > 10 else [headline]
        title_lines = title_lines[:2]

        highlight_phrase = str(entry.get("highlight_phrase") or "").strip()[:12]
        if highlight_phrase and highlight_phrase not in headline:
            highlight_phrase = ""

        body_raw = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", str(entry.get("body", ""))).strip()
        body = _smart_trim_cn(re.sub(r"[*_`]", "", body_raw), 64, min_len=8) or "核心进展详见今日深度文字简报。"

        metrics: list[tuple[str, str]] = []
        for pair in (entry.get("metrics") or [])[:2]:
            if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                metrics.append((str(pair[0]).strip()[:10], str(pair[1]).strip()[:14]))

        theme = str(entry.get("theme", "")).strip().lower()
        if theme not in VALID_THEMES:
            theme = _DEFAULT_THEMES[idx % len(_DEFAULT_THEMES)]

        badge = str(entry.get("badge") or f"0{idx + 1} · 焦点动态").strip()[:16]
        section = str(entry.get("section") or badge).strip()[:28]
        location = str(entry.get("location") or f"BRIEFING · {date_dot}").strip()[:32]
        stat_num = str(entry.get("stat_num") or (metrics[0][1] if metrics else f"0{idx + 1}")).strip()[:10]
        stat_label = str(entry.get("stat_label") or (metrics[0][0] if metrics else "关键进展")).strip()[:24]

        default_inset_key, default_inset_cap = _DEFAULT_INSET_BY_THEME[theme]
        inset_key = str(entry.get("inset_key") or "").strip().lower()
        if inset_key not in VALID_INSET_KEYS:
            inset_key = default_inset_key
        inset_caption = str(entry.get("inset_caption") or default_inset_cap).strip()[:28]

        photo_query = re.sub(r"[^A-Za-z0-9\s\-]", "", str(entry.get("photo_query") or "")).strip()[:48]
        photo_caption = str(entry.get("photo_caption") or _DEFAULT_CAPTION_BY_THEME[theme]).strip()[:32]

        footer = str(entry.get("footer") or "信源：公开报道整理").strip()[:48]
        narr = _clean_narration(
            entry.get("narration_lines") or [],
            [headline, body[:28]],
        )
        sub_lines = _align_subtitle_lines(entry.get("subtitle_lines"), narr)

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
                section=section,
                location=location,
                headline=headline,
                highlight_phrase=highlight_phrase,
                stat_num=stat_num,
                stat_label=stat_label,
                photo_query=photo_query,
                inset_key=inset_key,
                photo_caption=photo_caption,
                inset_caption=inset_caption,
                accent_hex=_EDITORIAL_ACCENT_HEX[idx % len(_EDITORIAL_ACCENT_HEX)],
                subtitle_lines=sub_lines,
            )
        )

    cover_headline = _smart_trim_cn(
        str(data.get("cover_headline") or ""),
        18,
        min_len=6,
        fallback=f"马斯克与黄仁勋：{stories[0].headline[:8]}",
    )
    cover_highlight = str(data.get("cover_highlight") or "").strip()[:12]
    if cover_highlight and cover_highlight not in cover_headline:
        cover_highlight = ""
    cover_stat_num = str(data.get("cover_stat_num") or report_date[:4]).strip()[:8]
    cover_stat_label = _smart_trim_cn(str(data.get("cover_stat_label") or ""), 20, min_len=4, fallback=f"{cn_md}双雄焦点速览")
    cover_stat_desc = _smart_trim_cn(
        str(data.get("cover_stat_desc") or ""),
        32,
        min_len=8,
        fallback=" · ".join(cover_tags[:2]),
    )

    outro_headline = _smart_trim_cn(
        str(data.get("outro_headline") or ""),
        20,
        min_len=6,
        fallback="算力扩张与产业变局，你怎么看？",
    )
    outro_highlight = str(data.get("outro_highlight") or "").strip()[:12]
    if outro_highlight and outro_highlight not in outro_headline:
        outro_highlight = ""
    outro_stat_num = str(data.get("outro_stat_num") or "A / B").strip()[:8]
    outro_stat_label = str(data.get("outro_stat_label") or "A：算力需求继续爆发  |  B：监管风险先兑现").strip()[:34]
    outro_quote = str(data.get("outro_quote") or "").strip()[:180]
    if not outro_quote:
        outro_quote = "欢迎在评论区留下你的判断。"

    outro_narration = _clean_narration(
        data.get("outro_narration") or [],
        ["一边是算力与航天加速落地，一边是市场与监管双重考验。", "你更看好哪一边？欢迎评论区聊聊。"],
    )
    outro_subtitle_lines = _align_subtitle_lines(data.get("outro_subtitle_lines"), outro_narration)

    publish_copy = _parse_publish_copy(data.get("publish"), report_date, stories)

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
        publish_copy=publish_copy,
        cover_headline=cover_headline,
        cover_highlight=cover_highlight,
        cover_stat_num=cover_stat_num,
        cover_stat_label=cover_stat_label,
        cover_stat_desc=cover_stat_desc,
        cover_subtitle_lines=cover_subtitle_lines,
        outro_highlight=outro_highlight,
        outro_stat_num=outro_stat_num,
        outro_stat_label=outro_stat_label,
        outro_subtitle_lines=outro_subtitle_lines,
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

    m1_t, m1_s = _pick(musk_items, 0, "SpaceX 与星链最新产业进展", "公开报道")
    m2_t, m2_s = _pick(musk_items, 1, "特斯拉自动驾驶与机器人布局", "公开报道")
    j1_t, j1_s = _pick(jensen_items, 0, "黄仁勋与英伟达 AI 算力动向", "公开报道")

    stories = [
        StorySlide(
            badge="01 · 马斯克焦点",
            title_lines=["SpaceX 与星链", "今日核心进展"],
            body=m1_t[:60],
            metrics=[("核心板块", "SpaceX"), ("主要信源", m1_s[:12])],
            footer=f"信源：{m1_s}",
            theme="orbital",
            accent_rgb=_STORY_ACCENTS[0],
            narration_lines=["先看马斯克旗下的航天板块。", "SpaceX 与星链今日迎来最新业务进展。"],
            section="航天与星链 · SPACEX",
            location="SPACEX · ORBITAL BRIEF",
            headline="SpaceX 与星链迎来最新产业进展",
            highlight_phrase="最新产业进展",
            stat_num="SpaceX",
            stat_label="航天发射与卫星网络动态",
            photo_query="SpaceX Falcon 9 launch",
            inset_key="musk",
            photo_caption="SPACEX LAUNCH ARCHIVE",
            inset_caption="ELON MUSK",
            accent_hex=_EDITORIAL_ACCENT_HEX[0],
            subtitle_lines=["先看马斯克旗下的<b>航天板块</b>", "SpaceX 与星链迎来最新产业进展"],
        ),
        StorySlide(
            badge="02 · 特斯拉动态",
            title_lines=["特斯拉与 xAI", "前沿布局速览"],
            body=m2_t[:60],
            metrics=[("核心赛道", "Tesla / xAI"), ("主要信源", m2_s[:12])],
            footer=f"信源：{m2_s}",
            theme="robotics",
            accent_rgb=_STORY_ACCENTS[1],
            narration_lines=["再看特斯拉与人工智能生态。", "自动驾驶与人形机器人仍是资本市场的核心关注点。"],
            section="自动驾驶 · TESLA",
            location="TESLA · AUTONOMY",
            headline="特斯拉自动驾驶与机器人持续推进",
            highlight_phrase="自动驾驶与机器人",
            stat_num="Tesla",
            stat_label="FSD 与人形机器人生态",
            photo_query="Tesla Model Y",
            inset_key="spacex_launch",
            photo_caption="TESLA MODEL Y",
            inset_caption="MUSK ECOSYSTEM",
            accent_hex=_EDITORIAL_ACCENT_HEX[1],
            subtitle_lines=["再看<b>特斯拉</b>与人工智能生态", "自动驾驶与机器人持续推进"],
        ),
        StorySlide(
            badge="03 · 黄仁勋 & 英伟达",
            title_lines=["英伟达 AI 算力", "与芯片生态动向"],
            body=j1_t[:60],
            metrics=[("关注主体", "NVIDIA"), ("主要信源", j1_s[:12])],
            footer=f"信源：{j1_s}",
            theme="datacenter",
            accent_rgb=_STORY_ACCENTS[2],
            narration_lines=["最后看黄仁勋与英伟达这边。", "全球算力需求与芯片供应链依然牵动市场神经。"],
            section="算力格局 · NVIDIA",
            location="SANTA CLARA · NVIDIA",
            headline="英伟达 AI 芯片与算力生态最新信号",
            highlight_phrase="AI 芯片与算力生态",
            stat_num="NVIDIA",
            stat_label="全球数据中心与芯片风向",
            photo_query="NVIDIA headquarters Santa Clara",
            inset_key="jensen",
            photo_caption="NVIDIA SILICON ARCHITECTURE",
            inset_caption="JENSEN HUANG · CEO",
            accent_hex=_EDITORIAL_ACCENT_HEX[2],
            subtitle_lines=["最后看<b>黄仁勋与英伟达</b>这边", "全球算力需求牵动市场神经"],
        ),
    ]

    cover_narr = [f"{cn_md}，马斯克和黄仁勋再次成为焦点。", "一起拆解今天最关键的三条产业信号。"]
    outro_narr = ["一边是马斯克的航天与电动车版图，一边是英伟达的算力底座。", "你更关注哪一条主线？评论区聊聊。"]

    return VideoStoryboard(
        report_date=report_date,
        date_dot=date_dot,
        total_raw_hint=total,
        cover_tags=["SpaceX 进展", "特斯拉 FSD", "英伟达算力"],
        cover_narration=cover_narr,
        stories=stories,
        outro_headline="航天、电动车与算力，谁先迎来拐点？",
        outro_quote="欢迎在评论区留下你的判断。",
        outro_narration=outro_narr,
        publish_copy=_build_default_publish_copy(report_date, stories),
        cover_headline="马斯克与黄仁勋：今日核心产业信号",
        cover_highlight="核心产业信号",
        cover_stat_num=report_date[:4],
        cover_stat_label=f"{cn_md}双雄深度速报",
        cover_stat_desc="SpaceX · Tesla · NVIDIA 重点拆解",
        cover_subtitle_lines=[f"{cn_md}，<b>马斯克</b>和<b>黄仁勋</b>再成焦点", "一起拆解今日三条关键产业信号"],
        outro_highlight="迎来拐点",
        outro_stat_num="A / B",
        outro_stat_label="A：算力需求继续领跑  |  B：应用落地提速",
        outro_subtitle_lines=["一边是航天与电动车，一边是<b>算力底座</b>", "你更关注哪一条主线？评论区聊聊"],
    )


def generate_storyboard(
    report_date: str,
    summary_md: str,
    news_by_category: dict[str, list[NewsItem]],
    config: AppConfig,
) -> VideoStoryboard:
    """Ask the configured AI model for a Warm Print Editorial storyboard + publish copy."""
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
            logger.info("Generated editorial storyboard + publish copy via Gemini (%s).", used)
        else:
            raw = call_openai(
                prompt,
                config.openai_api_key,
                config.openai_base_url,
                model,
            )
            logger.info("Generated editorial storyboard + publish copy via OpenAI (%s).", model)
        parsed = _extract_json_object(raw)
        return _parse_storyboard_dict(parsed, report_date=report_date, total_items=total_items)
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI storyboard generation failed (%s); using fallback storyboard.", exc)
        return build_fallback_storyboard(report_date, news_by_category, summary_md)
