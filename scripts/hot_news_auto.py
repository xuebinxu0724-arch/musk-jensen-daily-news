#!/usr/bin/env python3
"""One-click 《社会热点新闻》 short-video pipeline (no Antigravity agent required).

news text -> (optional) Gemini Google-Search fact brief -> Gemini storyboard JSON
-> Gemini / Imagen 9:16 documentary photos -> scripts/hot_news_video_builder.py
-> keywords.md -> Google Drive `全球每日热点新闻榜前十/社会热点新闻/<YYYY-MM-DD_主题>/`
   (3 deliverables + `_voice_swap/` sidecar so the Mac M5 swaps in the user's own voice).

Env:
  GEMINI_API_KEY                       (required)
  GDRIVE_CLIENT_ID / GDRIVE_CLIENT_SECRET / GDRIVE_REFRESH_TOKEN  (for --upload-gdrive)
  HOT_NEWS_GDRIVE_FOLDER_ID            (optional, defaults to 社会热点新闻 folder)
  FISH_* / MINIMAX_*                   (optional cloud voice clone, see voice_tts.py)
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from global_daily_top10_pipeline import call_gemini_json  # noqa: E402

DEFAULT_HOT_NEWS_FOLDER_ID = "1ReeCnwSCZL4ooZLHwsH72RsDAscHdks0"  # 全球每日热点新闻榜前十/社会热点新闻
API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
TZ = ZoneInfo("America/Vancouver")


# ----------------------------------------------------------------------------- Gemini helpers
def _post_json(url: str, payload: dict, timeout: int = 120) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _list_models(api_key: str) -> list[dict]:
    url = f"{API_ROOT}/models?pageSize=200&key={urllib.parse.quote(api_key)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8")).get("models") or []
    except Exception as exc:  # pragma: no cover - network
        print(f"Warning: could not list models: {exc}", file=sys.stderr)
        return []


def gemini_text(api_key: str, prompt: str, *, grounded: bool = False, models: list[str] | None = None) -> str:
    """Plain-text Gemini call with optional Google Search grounding and model fallback."""
    candidates = models or ["gemini-flash-latest", "gemini-2.5-flash", "gemini-flash-lite-latest", "gemini-2.5-flash-lite"]
    last_err: Exception | None = None
    for model in candidates:
        payload: dict = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.4},
        }
        if grounded:
            payload["tools"] = [{"google_search": {}}]
        url = f"{API_ROOT}/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
        for attempt in range(2):
            try:
                data = _post_json(url, payload)
                parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
                if text:
                    print(f"Gemini text OK (model={model}, grounded={grounded})")
                    return text
                last_err = RuntimeError(f"{model}: empty response")
                break
            except urllib.error.HTTPError as exc:
                last_err = RuntimeError(f"{model} HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}")
                print(f"Warning: {last_err}", file=sys.stderr)
                if exc.code in {429, 500, 502, 503, 504} and attempt == 0:
                    time.sleep(3)
                    continue
                break
            except Exception as exc:
                last_err = exc
                print(f"Warning: {model} failed: {exc}", file=sys.stderr)
                break
    raise RuntimeError(f"All Gemini text models failed: {last_err}")


# ----------------------------------------------------------------------------- Image generation
def _image_model_candidates(api_key: str) -> tuple[list[str], list[str]]:
    gemini_img: list[str] = []
    imagen: list[str] = []
    for m in _list_models(api_key):
        name = (m.get("name") or "").removeprefix("models/")
        methods = m.get("supportedGenerationMethods") or []
        low = name.lower()
        if "imagen" in low and "predict" in methods:
            imagen.append(name)
        elif "gemini" in low and "image" in low and "generateContent" in methods:
            gemini_img.append(name)
    # Prefer GA over preview, newest first
    key = lambda n: ("preview" in n or "exp" in n, [-int(x) for x in re.findall(r"\d+", n)[:2]])  # noqa: E731
    gemini_img.sort(key=key)
    imagen.sort(key=key)
    return gemini_img, imagen


def generate_image(api_key: str, prompt: str, out_base: Path, models: tuple[list[str], list[str]]) -> Path | None:
    full_prompt = (
        f"{prompt}\n\nStyle: authentic editorial documentary photograph, The Economist / BBC / Reuters photojournalism, "
        "natural light, realistic, cinematic depth of field, vertical 9:16 composition, no text, no captions, "
        "no watermarks, no logos."
    )
    gemini_img, imagen = models
    for model in gemini_img:
        url = f"{API_ROOT}/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
        for cfg in (
            {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "9:16"}},
            {"responseModalities": ["TEXT", "IMAGE"]},
        ):
            try:
                data = _post_json(url, {"contents": [{"parts": [{"text": full_prompt}]}], "generationConfig": cfg}, 180)
                for part in (data.get("candidates") or [{}])[0].get("content", {}).get("parts", []):
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        ext = ".png" if "png" in inline.get("mimeType", inline.get("mime_type", "")) else ".jpg"
                        out = out_base.with_suffix(ext)
                        out.write_bytes(base64.b64decode(inline["data"]))
                        print(f"  image OK via {model}")
                        return out
            except urllib.error.HTTPError as exc:
                print(f"  Warning: {model} HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:200]}", file=sys.stderr)
                if exc.code in {403, 404, 429}:
                    break
            except Exception as exc:
                print(f"  Warning: {model} failed: {exc}", file=sys.stderr)
    for model in imagen:
        url = f"{API_ROOT}/models/{model}:predict?key={urllib.parse.quote(api_key)}"
        try:
            data = _post_json(
                url,
                {"instances": [{"prompt": full_prompt}], "parameters": {"sampleCount": 1, "aspectRatio": "9:16"}},
                180,
            )
            preds = data.get("predictions") or []
            if preds and preds[0].get("bytesBase64Encoded"):
                out = out_base.with_suffix(".png")
                out.write_bytes(base64.b64decode(preds[0]["bytesBase64Encoded"]))
                print(f"  image OK via {model}")
                return out
        except urllib.error.HTTPError as exc:
            print(f"  Warning: {model} HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:200]}", file=sys.stderr)
        except Exception as exc:
            print(f"  Warning: {model} failed: {exc}", file=sys.stderr)
    return None


def fallback_image(out_base: Path, idx: int) -> Path:
    """Dark editorial gradient used only when no image model is available."""
    from PIL import Image, ImageDraw, ImageFilter

    palettes = [((18, 24, 38), (74, 32, 28)), ((14, 30, 36), (40, 62, 70)), ((28, 22, 18), (90, 70, 40))]
    top, bottom = palettes[idx % len(palettes)]
    img = Image.new("RGB", (1080, 1920))
    draw = ImageDraw.Draw(img)
    for y in range(1920):
        r = y / 1919
        draw.line([(0, y), (1080, y)], fill=tuple(int(top[i] * (1 - r) + bottom[i] * r) for i in range(3)))
    img = img.filter(ImageFilter.GaussianBlur(2))
    out = out_base.with_suffix(".jpg")
    img.save(out, quality=92)
    return out


# ----------------------------------------------------------------------------- Prompts
STORYBOARD_PROMPT = """你是《经济学人》/BBC 风格的中文短视频新闻编导。请根据下面的新闻素材，制作一条 9:16 竖屏《社会热点新闻》短视频分镜（时长约 90–120 秒）。

要求：
- 只使用素材中的事实，数字、时间、机构名必须准确，不得编造；素材没有的就不写。
- 6–8 幕（scenes），每幕 2–3 句口播台词（lines），全片共 16–20 句；每句 14–28 个汉字，口语化、有节奏。
- 第 1 幕是强钩子（核心数字/反差），最后一幕以一个 A/B 互动提问收尾，引导评论区留言。
- 口播中的阿拉伯数字请写成适合朗读的中文（如“十九点一亿欧元”）；html 字段可保留阿拉伯数字，并用 <b>…</b> 高亮 1 个关键词。
- image_prompt 用英文描述一张与该幕内容贴合的纪实新闻照片场景（不要出现文字、logo、可识别的真实名人面孔）。
- slug 用英文小写下划线，结尾加 _news_{date_compact}；topic 是 6–16 个汉字的简短主题（用于文件夹名）。

只输出 JSON，结构如下：
{{
  "slug": "eu_tiktok_fine_news_{date_compact}",
  "topic": "欧盟重罚TikTok",
  "brand_title": "全球财经纪实",
  "masthead_right": "{date_dot} · 社会热点",
  "bgm_volume": 0.22,
  "cover": {{
    "badge": "深度纪实", "brand": "全球财经速报", "date": "{date_dot}", "kicker": "GLOBAL BRIEFING",
    "big_num": "封面大数字，如 19.1亿€", "title_html": "封面标题，可用<br>换行与<em>强调</em>",
    "card1_k": "要点1标签", "card1_v": "要点1数值", "card2_k": "要点2标签", "card2_v": "要点2数值"
  }},
  "scenes": [
    {{
      "location": "地点/机构（英文大写或中文）", "headline": "本幕事实卡片标题（≤18字）",
      "stat_num": "本幕关键数字", "stat_desc": "数字说明（≤14字）", "source": "信源，如 Reuters",
      "image_prompt": "English documentary photo description",
      "lines": [{{"spoken": "朗读用台词", "html": "字幕用台词，可含<b>高亮</b>"}}]
    }}
  ]
}}

今天日期：{date_cn}
新闻素材：
<<<
{news}
>>>
"""

KEYWORDS_PROMPT = """你是中文短视频运营专家。根据下面的视频分镜（JSON）和事实素材，写一份 Markdown 格式的《视频发布关键字与运营文档》，严格按以下结构：

# 《{{视频标题}}》视频发布关键字与运营文档
- **对应视频**：`{video}`（9:16 竖屏高清 `1080×1920`，30fps，时长约 `{duration}`，财经纪实实拍风）
- **对应封面**：`{cover}`
- **事件时间**：…
---
## 一、微信视频号一键发布素材（可直接复制）
（短标题 ≤16 字；正文+话题标签放在 ```text 代码块里）
---
## 二、全平台标题备选（按平台调性）
（表格：微信视频号/新闻资讯、抖音/快手、B站/西瓜视频、小红书、YouTube Shorts（中文）、YouTube/TikTok（英文出海））
---
## 三、分级关键词矩阵（SEO / 推荐算法加权）
（1. 核心高热主词 2. 事件长尾词 3. 行业泛流量词 4. 外文跨语种 SEO 关键词，关键词用反引号）
---
## 四、各平台一键复制标签包
（抖音/视频号、小红书、B站、YouTube Tags，各放一个 ```text 代码块）
---
## 五、视频简介文案模板
（1. 中文完整简介，含核心事实信源；2. 中文短简介，结尾互动提问）
---
## 六、口播台词全文（核对用）
（按顺序编号列出全部口播台词）

只输出 Markdown 正文，不要额外解释。事实只能来自素材。

分镜 JSON：
{storyboard}

事实素材：
{facts}
"""

RESEARCH_PROMPT = """请用 Google 搜索核实并补充下面这条新闻，输出一份简洁的中文事实简报（400–800 字）：
时间、地点、涉及机构/人物、关键数字、各方回应、背景与影响，并在末尾列出 3–6 个可靠信源名称（如 Reuters、BBC、AP、官方通告）。
只写可核实的事实，不确定的不写。

新闻：
{news}
"""


# ----------------------------------------------------------------------------- Pipeline
def _safe_folder_name(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "", text)[:24] or "热点新闻"


def upload_outputs(out_dir: Path, folder_name: str, parent_id: str) -> str:
    from upload_to_gdrive import ensure_subfolder, get_access_token, upload_file_resumable

    cid, csec, rtok = (os.environ.get(k, "").strip() for k in ("GDRIVE_CLIENT_ID", "GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN"))
    if not (cid and csec and rtok):
        raise RuntimeError("GDRIVE_CLIENT_ID / GDRIVE_CLIENT_SECRET / GDRIVE_REFRESH_TOKEN not configured")
    token = get_access_token(cid, csec, rtok)
    folder_id = ensure_subfolder(token, folder_name, parent_id)
    for f in sorted(out_dir.iterdir()):
        if f.is_file():
            print(f"  ↑ {f.name}")
            upload_file_resumable(token, f, folder_id)
    swap_dir = out_dir / "_voice_swap"
    if swap_dir.is_dir():
        swap_id = ensure_subfolder(token, "_voice_swap", folder_id)
        for f in sorted(swap_dir.iterdir()):
            if f.is_file():
                print(f"  ↑ _voice_swap/{f.name}")
                upload_file_resumable(token, f, swap_id)
    return f"https://drive.google.com/drive/folders/{folder_id}"


def run(news: str, out_root: Path, *, date: str, topic: str, research: bool, provider: str, upload: bool, workers: int) -> dict:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("GEMINI_API_KEY is required")
    d = datetime.strptime(date, "%Y-%m-%d")
    fmt = {
        "date_compact": d.strftime("%Y%m%d"),
        "date_dot": d.strftime("%Y.%m.%d"),
        "date_cn": f"{d.year}年{d.month}月{d.day}日",
    }

    facts = news
    if research:
        print("0/5 Researching facts with Google Search grounding...", flush=True)
        try:
            brief = gemini_text(api_key, RESEARCH_PROMPT.format(news=news), grounded=True)
            facts = f"{news}\n\n【联网核实补充】\n{brief}"
        except Exception as exc:
            print(f"Warning: research step failed, using provided text only: {exc}", file=sys.stderr)

    print("1/5 Writing storyboard with Gemini...", flush=True)
    spec = call_gemini_json(api_key, STORYBOARD_PROMPT.format(news=facts, **fmt))
    if not spec.get("scenes"):
        raise RuntimeError("Gemini storyboard has no scenes")
    slug = re.sub(r"[^a-z0-9_]+", "_", str(spec.get("slug") or f"hot_news_{fmt['date_compact']}").lower()).strip("_")
    spec["slug"] = slug
    topic = topic.strip() or str(spec.get("topic") or "热点新闻")
    folder_name = f"{date}_{_safe_folder_name(topic)}"

    work = out_root / "work"
    out_dir = out_root / folder_name
    work.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"2/5 Generating {len(spec['scenes'])} documentary photos...", flush=True)
    img_models = _image_model_candidates(api_key)
    print(f"  image models: gemini={img_models[0][:3]} imagen={img_models[1][:3]}")
    fallbacks = 0
    for i, scene in enumerate(spec["scenes"]):
        prompt = scene.get("image_prompt") or scene.get("headline") or topic
        img = generate_image(api_key, prompt, work / f"scene_{i + 1:02d}", img_models)
        if img is None:
            fallbacks += 1
            img = fallback_image(work / f"scene_{i + 1:02d}", i)
        scene["image"] = str(img)
    storyboard_path = work / "storyboard.json"
    storyboard_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    print("3/5 Building video with hot_news_video_builder...", flush=True)
    from hot_news_video_builder import build_hot_news_video

    result = build_hot_news_video(storyboard_path, out_dir, provider=provider, workers=workers)
    cover_dst = Path(result["cover"])

    print("4/5 Writing keywords.md...", flush=True)
    dur = float(result["duration_sec"])
    kw = gemini_text(
        api_key,
        KEYWORDS_PROMPT.format(
            video=Path(result["video"]).name,
            cover=cover_dst.name,
            duration=f"{int(dur // 60):02d}:{int(dur % 60):02d}",
            storyboard=json.dumps({k: v for k, v in spec.items() if k != "scenes"} | {
                "scenes": [{k: v for k, v in s.items() if k not in {"image", "image_prompt"}} for s in spec["scenes"]]
            }, ensure_ascii=False),
            facts=facts,
        ),
    )
    kw = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", kw.strip())
    (out_dir / f"{slug}_keywords.md").write_text(kw + "\n", encoding="utf-8")

    summary = {
        "folder": folder_name,
        "video": Path(result["video"]).name,
        "cover": cover_dst.name,
        "duration_sec": dur,
        "voice_provider": result["voice_provider"],
        "needs_local_voice_swap": result["needs_local_voice_swap"],
        "fallback_images": fallbacks,
    }
    if upload:
        print("5/5 Uploading to Google Drive...", flush=True)
        parent = os.environ.get("HOT_NEWS_GDRIVE_FOLDER_ID", "").strip() or DEFAULT_HOT_NEWS_FOLDER_ID
        summary["drive_url"] = upload_outputs(out_dir, folder_name, parent)
    print("SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(f"## 🎬 {folder_name}\n\n")
            for k, v in summary.items():
                fh.write(f"- **{k}**: {v}\n")
            if fallbacks:
                fh.write(f"\n> ⚠️ {fallbacks} 幕未能生成 AI 实拍图，已用纯色渐变底图代替。\n")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="One-click 《社会热点新闻》 video: news text -> MP4 + cover + keywords -> Drive")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--news", help="News text / summary (Chinese or English)")
    src.add_argument("--news-file", help="Path to a text file with the news")
    ap.add_argument("--date", default="", help="YYYY-MM-DD (default: today, Vancouver)")
    ap.add_argument("--topic", default="", help="Short Chinese topic for the Drive folder name (default: AI picks)")
    ap.add_argument("--out-root", default="/tmp/hot_news_auto")
    ap.add_argument("--no-research", action="store_true", help="Skip Google Search fact enrichment")
    ap.add_argument("--provider", default="auto", choices=["auto", "edge", "fish", "minimax"])
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--upload-gdrive", action="store_true")
    args = ap.parse_args()

    news = args.news if args.news else Path(args.news_file).read_text(encoding="utf-8")
    if not news.strip():
        raise SystemExit("News text is empty")
    run(
        news.strip(),
        Path(args.out_root),
        date=args.date or datetime.now(TZ).strftime("%Y-%m-%d"),
        topic=args.topic,
        research=not args.no_research,
        provider=args.provider,
        upload=args.upload_gdrive,
        workers=args.workers,
    )


if __name__ == "__main__":
    main()
