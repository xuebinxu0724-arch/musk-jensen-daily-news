#!/usr/bin/env python3
"""Production 1080x1920 (9:16) Swiss Tech Magazine (Version A — MIT Tech Review / Wired style)
video & cover builder for 《硅谷 AI 前沿每日情报》.

Features:
  - Archival Swiss stone paper (#F4F3EF) + subtle architectural grid + pre-rendered matte grain
  - Real press & documentary photography (live optional Pexels / Wikimedia Commons + 18-photo
    curated watermark-free library under assets/photos/)
  - Hero documentary photo plate + numbered KEY FIGURE portrait inset + real-time yellow highlighter
  - 4-photo asymmetric Swiss Tech Magazine mosaic cover poster
  - Studio FluidSynth Minimalist Marimba + Grand Piano + Upright Bass score with sidechain ducking
  - Pluggable TTS via `scripts/voice_tts.py` (Fish/MiniMax cloud voice clone if configured, else
    `zh-CN-YunyangNeural` +6% news anchor voice) + optional `_voice_swap/` sidecar (`manifest.json`,
    `timeline.json`, `bgm.m4a`) for $0 local Apple Silicon MLX voice cloning on MacBook Pro M5.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import html as html_lib
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
ASSETS_PHOTOS_DIR = ROOT_DIR / "assets" / "photos"

W, H = 1080, 1920
SAMPLE_RATE = 44100
DEFAULT_VOICE = "zh-CN-YunyangNeural"
DEFAULT_RATE = "+6%"
DEFAULT_BGM_VOLUME = 0.20

_USER_AGENT = "SiliconValleyAIEditorialBot/2.0 (https://github.com/xuebinxu0724-arch/musk-jensen-daily-news)"

_CHROME_CANDIDATES = (
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/local/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)

_SOUNDFONT_CANDIDATES = (
    "/usr/share/sounds/sf2/FluidR3_GM.sf2",
    "/usr/share/sounds/sf2/default-GM.sf2",
    "/usr/share/sounds/sf2/TimGM6mb.sf2",
)

_SWISS_ACCENTS = ("#D9381E", "#1450B0", "#0D6B4A", "#9E2A2B")

_CURATED_PHOTOS: dict[str, tuple[str, str]] = {
    "sf_bridge": ("sf_bridge.jpg", "SAN FRANCISCO BAY"),
    "googleplex": ("googleplex.jpg", "GOOGLEPLEX · MOUNTAIN VIEW"),
    "hassabis": ("hassabis.jpg", "DEMIS HASSABIS · DEEPMIND"),
    "frontier_sc": ("frontier_sc.jpg", "EXASCALE AI COMPUTE INFRA"),
    "musk": ("musk.jpg", "ELON MUSK · xAI"),
    "openai_hq": ("openai_hq.jpg", "OPENAI HQ · MISSION BAY"),
    "altman": ("altman.jpg", "SAM ALTMAN · OPENAI"),
    "nyse": ("nyse.jpg", "NEW YORK STOCK EXCHANGE"),
    "amodei": ("amodei.jpg", "DARIO AMODEI · ANTHROPIC"),
    "singapore": ("singapore.jpg", "SINGAPORE · GLOBAL COMPLIANCE"),
    "paris": ("paris.jpg", "PARIS · EUROPEAN AI"),
    "jensen": ("jensen.jpg", "JENSEN HUANG · NVIDIA"),
    "jensen_stage": ("jensen_stage.jpg", "JENSEN HUANG · NVIDIA"),
    "nvidia_hq": ("nvidia_hq.jpg", "NVIDIA HQ · SANTA CLARA"),
    "nvidia_gpu": ("nvidia_gpu.jpg", "NVIDIA SILICON ARCHITECTURE"),
    "spacex_launch": ("spacex_launch.jpg", "SPACEX LAUNCH"),
    "spacex_day": ("spacex_day.jpg", "SPACEX LAUNCH"),
    "tesla_modely": ("tesla_modely.jpg", "TESLA AUTONOMY"),
}

_FALLBACK_MAIN_ROTATION = [
    "googleplex",
    "frontier_sc",
    "nyse",
    "singapore",
    "openai_hq",
    "nvidia_hq",
    "nvidia_gpu",
    "paris",
    "sf_bridge",
]

_FALLBACK_INSET_ROTATION = [
    "hassabis",
    "altman",
    "amodei",
    "musk",
    "jensen",
    "nvidia_hq",
]

_BAD_PHOTO_TITLE_WORDS = (
    "logo",
    "icon",
    "diagram",
    "chart",
    "graph",
    "map",
    "caricature",
    "cartoon",
    "meme",
    "screenshot",
    "signature",
    "flag",
    "coat of arms",
    "geekerwan",
    "极客湾",
    "poster",
    "banner",
    "svg",
)


def _find_first_existing(candidates: tuple[str, ...]) -> str | None:
    for path in candidates:
        if Path(path).exists():
            return path
    return None


def _find_chrome() -> str | None:
    env_path = os.environ.get("PLAYWRIGHT_CHROME_PATH", "").strip()
    if env_path and Path(env_path).is_file():
        return env_path
    found = _find_first_existing(_CHROME_CANDIDATES)
    if found:
        return found
    return shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")


def _strip_tags(raw: str) -> str:
    return re.sub(r"<[^>]+>", "", str(raw or "")).strip()


def sanitize_subtitle_html(raw: str) -> str:
    """Escape HTML while preserving <b>...</b> and mapping legacy <span class='kw-*'> to <b>."""
    txt = str(raw or "").strip()
    txt = re.sub(r'<span[^>]*class=["\'][^"\']*kw-[^"\']*["\'][^>]*>(.*?)</span>', r"<b>\1</b>", txt, flags=re.IGNORECASE)
    txt = re.sub(r"https?://\S+", "", txt).strip()
    tokens = re.split(r"(<b>.*?</b>)", txt, flags=re.IGNORECASE)
    parts: list[str] = []
    for tok in tokens:
        m = re.fullmatch(r"<b>(.*?)</b>", tok, flags=re.IGNORECASE)
        if m:
            inner = html_lib.escape(_strip_tags(m.group(1)))
            if inner:
                parts.append(f"<b>{inner}</b>")
        else:
            parts.append(html_lib.escape(_strip_tags(tok)))
    return "".join(parts).strip()


def _format_cover_title_html(headline: str) -> str:
    clean = re.sub(r"\s+", " ", headline).strip()
    vis_len = sum(0.55 if ord(ch) < 128 else 1.0 for ch in clean)
    if vis_len <= 8.5:
        return f'<span class="hl">{html_lib.escape(clean)}</span>'
    for sep in ("？", "?", "：", ":", "，", ",", "！", "!", "｜", "|"):
        pos = clean.find(sep)
        if pos > 0:
            keep_sep = sep in ("？", "?", "！", "!")
            left = clean[: pos + (1 if keep_sep else 0)].strip()
            right = clean[pos + 1 :].strip()
            left_w = sum(0.55 if ord(ch) < 128 else 1.0 for ch in left)
            if 3.0 <= left_w <= 9.5 and right:
                return f'{html_lib.escape(left)}<br><span class="hl">{html_lib.escape(right)}</span>'
    tokens = re.findall(r"[A-Za-z0-9_.-]+|\s+|.", clean)
    target = vis_len / 2.0
    acc = 0.0
    split_idx = 0
    for i, tok in enumerate(tokens):
        w = sum(0.55 if ord(ch) < 128 else 1.0 for ch in tok)
        if acc + w >= target and acc > 0:
            split_idx = i + (1 if abs(acc + w - target) < abs(acc - target) else 0)
            break
        acc += w
    if split_idx <= 0 or split_idx >= len(tokens):
        split_idx = max(1, len(tokens) // 2)
    line1 = "".join(tokens[:split_idx]).strip()
    line2 = "".join(tokens[split_idx:]).strip()
    if not line2:
        return f'<span class="hl">{html_lib.escape(line1)}</span>'
    return f'{html_lib.escape(line1)}<br><span class="hl">{html_lib.escape(line2)}</span>'


def _infer_date_and_issue(spec: dict[str, Any]) -> tuple[str, str]:
    date_dot = str(spec.get("date_dot") or "").strip()
    if not date_dot:
        raw_label = str(spec.get("date_label") or "")
        m = re.search(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})", raw_label)
        if m:
            date_dot = f"{m.group(1)}.{int(m.group(2)):02d}.{int(m.group(3)):02d}"
        else:
            date_dot = datetime.now().strftime("%Y.%m.%d")

    issue = str(spec.get("issue_label") or "").strip()
    if not issue:
        try:
            dt = datetime.strptime(date_dot, "%Y.%m.%d")
            issue = f"ISSUE {dt.timetuple().tm_yday:03d}"
        except ValueError:
            issue = "DAILY ISSUE"
    return date_dot, issue


# ---------------------------------------------------------------------------
# Studio FluidSynth Minimalist Marimba + Grand Piano + Upright Bass BGM
# ---------------------------------------------------------------------------
def _vlq(value: int) -> bytes:
    buf = [value & 0x7F]
    value >>= 7
    while value:
        buf.append((value & 0x7F) | 0x80)
        value >>= 7
    buf.reverse()
    return bytes(buf)


def _encode_midi_track(events: list[tuple[int, bytes]]) -> bytes:
    events_sorted = sorted(events, key=lambda e: e[0])
    body = bytearray()
    last_tick = 0
    for tick, msg in events_sorted:
        delta = max(0, tick - last_tick)
        body += _vlq(delta)
        body += msg
        last_tick = tick
    body += b"\x00\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(body)) + bytes(body)


def compose_swiss_tech_midi(out_midi: Path, duration_sec: float) -> Path:
    """Compose a crisp Radiolab/Vox-Tech style Marimba + Grand Piano + Upright Bass MIDI track."""
    tpq = 480
    bpm = 90
    us_per_beat = int(60_000_000 / bpm)
    total_beats = int(duration_sec * bpm / 60.0) + 12
    events: list[tuple[int, bytes]] = [(0, b"\xff\x51\x03" + us_per_beat.to_bytes(3, "big"))]

    for ch, prog, vol, pan, rev in [
        (0, 12, 88, 72, 46),  # Marimba
        (1, 0, 86, 54, 58),   # Acoustic Grand Piano
        (2, 32, 84, 62, 42),  # Acoustic Upright Bass
    ]:
        events.append((0, bytes([0xC0 | ch, prog])))
        events.append((0, bytes([0xB0 | ch, 7, vol])))
        events.append((0, bytes([0xB0 | ch, 10, pan])))
        events.append((0, bytes([0xB0 | ch, 91, rev])))

    def add(ch: int, pitch: int, st: float, dur: float, vel: int) -> None:
        events.append((int(round(st * tpq)), bytes([0x90 | ch, pitch, max(1, min(127, vel))])))
        events.append((int(round((st + dur) * tpq)), bytes([0x80 | ch, pitch, 0])))

    progression = [
        (48, [60, 64, 67, 71], [67, 71, 74, 71, 67, 71, 76, 71]),  # Cmaj9
        (45, [57, 60, 64, 67], [64, 67, 72, 67, 64, 67, 71, 67]),  # Am7
        (41, [53, 57, 60, 64], [60, 64, 69, 64, 60, 64, 67, 64]),  # Fmaj7
        (43, [55, 59, 62, 67], [62, 67, 71, 67, 62, 67, 74, 71]),  # G6
    ]
    n_bars = (total_beats // 4) + 1
    for bar in range(n_bars):
        b0 = bar * 4.0
        root, chord, marimba = progression[bar % len(progression)]
        add(2, root, b0, 1.8, 56)
        add(2, root + 7, b0 + 2.0, 1.8, 48)
        for idx, n in enumerate(chord):
            add(1, n, b0 + idx * 0.04, 2.2, 44 - idx * 2)
        for step, p in enumerate(marimba):
            vel = 52 if step % 2 == 0 else 38
            add(0, p, b0 + step * 0.5, 0.28, vel)

    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, tpq)
    out_midi.write_bytes(header + _encode_midi_track(events))
    return out_midi


def render_bgm_wav(out_wav: Path, duration_sec: float) -> Path | None:
    fluidsynth = shutil.which("fluidsynth")
    sf2 = _find_first_existing(_SOUNDFONT_CANDIDATES)
    if fluidsynth and sf2:
        midi_path = out_wav.with_suffix(".mid")
        compose_swiss_tech_midi(midi_path, duration_sec + 3.0)
        subprocess.run(
            [
                fluidsynth,
                "-ni",
                "-g",
                "0.62",
                "-r",
                str(SAMPLE_RATE),
                "-R",
                "1",
                "-C",
                "1",
                sf2,
                str(midi_path),
                "-F",
                str(out_wav),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return out_wav

    # Gentle clean harmonic pad fallback if FluidSynth is absent
    import numpy as np

    n = int(math.ceil((duration_sec + 2.0) * SAMPLE_RATE))
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    sig = np.zeros(n, dtype=np.float64)
    for freq, amp in [(130.81, 0.10), (196.0, 0.08), (246.94, 0.06), (329.63, 0.04)]:
        sig += amp * np.sin(2.0 * math.pi * freq * t)
    pcm = (np.clip(sig, -0.95, 0.95) * 32767.0).astype(np.int16)
    stereo = np.repeat(pcm[:, None], 2, axis=1)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(stereo.tobytes())
    return out_wav


# ---------------------------------------------------------------------------
# Real Photo Resolution (Pexels -> Wikimedia Commons -> curated assets/photos/)
# ---------------------------------------------------------------------------
def _curated_photo_path(key: str) -> Path | None:
    entry = _CURATED_PHOTOS.get(key)
    if entry:
        p = ASSETS_PHOTOS_DIR / entry[0]
        if p.is_file():
            return p
    return None


def _is_acceptable_wikimedia_title(title: str) -> bool:
    low = title.lower()
    return not any(bad in low for bad in _BAD_PHOTO_TITLE_WORDS)


def _download_verified_photo(url: str, out_path: Path, min_width: int = 800) -> Path | None:
    from PIL import Image

    try:
        req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status != 200:
                return None
            raw = resp.read()
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            w, h = im.size
            if w < min_width or h < 500:
                return None
            ratio = w / float(max(h, 1))
            if ratio < 0.50 or ratio > 2.35:
                return None
            rgb = im.convert("RGB")
            if max(rgb.size) > 1500:
                rgb.thumbnail((1500, 1500), Image.Resampling.LANCZOS)
            rgb.save(out_path, format="JPEG", quality=90)
            return out_path
    except Exception:  # noqa: BLE001
        return None


def _try_pexels_photo(query: str, out_path: Path, used_urls: set[str]) -> Path | None:
    api_key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not api_key or not query:
        return None
    url = "https://api.pexels.com/v1/search?" + urllib.parse.urlencode(
        {"query": query, "orientation": "landscape", "per_page": 6}
    )
    try:
        req = urllib.request.Request(url, headers={"Authorization": api_key, "User-Agent": _USER_AGENT})
        with urllib.request.urlopen(req, timeout=18) as resp:
            photos = json.loads(resp.read().decode("utf-8")).get("photos") or []
        for photo in photos:
            src = (photo.get("src") or {}).get("large2x") or (photo.get("src") or {}).get("large")
            if src and src not in used_urls:
                saved = _download_verified_photo(src, out_path)
                if saved:
                    used_urls.add(src)
                    return saved
    except Exception:  # noqa: BLE001
        pass
    return None


def _try_wikimedia_photo(query: str, out_path: Path, used_urls: set[str]) -> Path | None:
    if not query:
        return None
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(
        {
            "action": "query",
            "generator": "search",
            "gsrsearch": query,
            "gsrnamespace": "6",
            "gsrlimit": "8",
            "prop": "imageinfo",
            "iiprop": "url|size|mime",
            "iiurlwidth": "1400",
            "format": "json",
        }
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        with urllib.request.urlopen(req, timeout=18) as resp:
            pages = list((json.loads(resp.read().decode("utf-8")).get("query") or {}).get("pages", {}).values())
        for page in pages:
            title = str(page.get("title") or "")
            if not _is_acceptable_wikimedia_title(title):
                continue
            ii = (page.get("imageinfo") or [{}])[0]
            if ii.get("mime") not in {"image/jpeg", "image/png"} or (ii.get("width") or 0) < 900:
                continue
            img_url = ii.get("thumburl") or ii.get("url") or ""
            if not img_url or img_url in used_urls:
                continue
            saved = _download_verified_photo(img_url, out_path)
            if saved:
                used_urls.add(img_url)
                return saved
    except Exception:  # noqa: BLE001
        pass
    return None


def _img_to_data_uri(path: Path, max_dim: int = 1500) -> str:
    from PIL import Image

    with Image.open(path) as im:
        rgb = im.convert("RGB")
        if max(rgb.size) > max_dim:
            rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=90)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _fallback_solid_image(out_path: Path) -> Path:
    from PIL import Image

    if not out_path.exists():
        Image.new("RGB", (1200, 900), (34, 38, 46)).save(out_path, format="JPEG", quality=88)
    return out_path


def _make_grain_data_uri(size: int = 256, seed: int = 301) -> str:
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(seed)
    noise = rng.normal(128, 34, (size, size)).clip(0, 255).astype(np.uint8)
    im = Image.fromarray(noise, mode="L")
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def normalize_storyboard_scenes(
    spec: dict[str, Any],
    work_dir: Path,
) -> tuple[list[dict[str, Any]], dict[str, str], list[list[tuple[str, str]]]]:
    """Normalize either new Version A JSON or legacy SV-AI storyboard JSON into Swiss Tech Magazine scenes."""
    raw_scenes = list(spec.get("scenes") or [])
    if not raw_scenes:
        raise ValueError("Storyboard contains no scenes.")

    date_dot, _ = _infer_date_and_issue(spec)
    allow_live = os.environ.get("DISABLE_LIVE_PHOTO_FETCH", "").strip().lower() not in {"1", "true", "yes"}
    used_urls: set[str] = set()
    used_main_keys: set[str] = set()
    photos_uri: dict[str, str] = {}

    def _register_curated(key: str, fallback: str = "googleplex") -> str:
        chosen = key if key in _CURATED_PHOTOS else fallback
        if chosen not in photos_uri:
            p = _curated_photo_path(chosen) or _curated_photo_path(fallback) or _fallback_solid_image(work_dir / f"solid_{chosen}.jpg")
            photos_uri[chosen] = _img_to_data_uri(p)
        return chosen

    motion_presets = [
        ({"s0": 1.02, "s1": 1.09, "x0": -10, "x1": 10, "y0": 0, "y1": -6}, {"s0": 1.08, "s1": 1.02, "x0": 8, "x1": -8, "y0": 0, "y1": -4}),
        ({"s0": 1.02, "s1": 1.10, "x0": -12, "x1": 12, "y0": 8, "y1": -10}, {"s0": 1.03, "s1": 1.08, "x0": 0, "x1": -6, "y0": 0, "y1": -6}),
        ({"s0": 1.09, "s1": 1.02, "x0": 14, "x1": -14, "y0": 0, "y1": -6}, {"s0": 1.02, "s1": 1.08, "x0": -4, "x1": 4, "y0": 0, "y1": -6}),
        ({"s0": 1.02, "s1": 1.10, "x0": -10, "x1": 12, "y0": 6, "y1": -8}, {"s0": 1.04, "s1": 1.09, "x0": 4, "x1": -4, "y0": 0, "y1": -6}),
        ({"s0": 1.02, "s1": 1.10, "x0": 12, "x1": -12, "y0": 0, "y1": -8}, {"s0": 1.03, "s1": 1.08, "x0": 0, "x1": -6, "y0": 4, "y1": -6}),
        ({"s0": 1.02, "s1": 1.08, "x0": 0, "x1": -8, "y0": 6, "y1": -8}, {"s0": 1.08, "s1": 1.02, "x0": -8, "x1": 8, "y0": 0, "y1": 0}),
    ]

    scenes: list[dict[str, Any]] = []
    narration_pairs: list[list[tuple[str, str]]] = []
    total = len(raw_scenes)

    for idx, s in enumerate(raw_scenes):
        raw_layout = str(s.get("layout") or "").strip().lower()
        if raw_layout in {"dual_cover", "hero_inset", "dual_outro"}:
            layout = raw_layout
        elif idx == 0:
            layout = "dual_cover"
        elif idx == total - 1 or raw_layout == "poll_cta":
            layout = "dual_outro"
        else:
            layout = "hero_inset"

        accent = str(s.get("accent") or "").strip()
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", accent):
            accent = _SWISS_ACCENTS[idx % len(_SWISS_ACCENTS)]

        d = s.get("data") or {}
        headline = str(s.get("headline") or _strip_tags(s.get("title_html") or s.get("title") or "") or "硅谷 AI 前沿动态").strip()
        highlight_phrase = str(s.get("highlight_phrase") or "").strip()
        if highlight_phrase and highlight_phrase not in headline:
            highlight_phrase = ""

        stat_num = str(s.get("stat_num") or d.get("stat_value") or d.get("bar_value") or d.get("left_value") or (f"0{idx + 1}" if layout != "dual_outro" else "A / B")).strip()[:12]
        stat_label = str(
            s.get("stat_label")
            or d.get("stat_label")
            or d.get("bar_label")
            or (f"A：{d.get('option_a', '')} | B：{d.get('option_b', '')}" if d.get("option_a") else "")
            or "硅谷前沿核心进展"
        ).strip()[:36]
        stat_desc = str(
            s.get("stat_desc")
            or d.get("stat_sub")
            or d.get("bar_note")
            or d.get("cta")
            or ((d.get("cards") or [{}])[0].get("body", "") if isinstance(d.get("cards"), list) and d.get("cards") else "")
            or "详情见今日硅谷 AI 前沿每日情报"
        ).strip()[:58]

        section = str(s.get("section") or s.get("kicker") or f"硅谷前沿 · SCENE {idx + 1:02d}").strip()[:32]
        location = str(s.get("location") or f"SILICON VALLEY · {date_dot}").strip()[:36]
        source = str(s.get("source") or "硅谷 AI 前沿每日情报").strip()[:54]

        # Resolve main photo (live fetch for hero_inset when photo_query provided, else curated photo_key)
        pref_main = str(s.get("photo_key") or "").strip().lower()
        photo_query = re.sub(r"[^A-Za-z0-9\s\-]", "", str(s.get("photo_query") or "")).strip()[:48]
        main_uri_key = ""
        if layout == "hero_inset" and allow_live and photo_query:
            live_out = work_dir / f"sv_live_{idx + 1}.jpg"
            fetched = _try_pexels_photo(photo_query, live_out, used_urls)
            if fetched is None:
                fetched = _try_wikimedia_photo(photo_query, live_out, used_urls)
            if fetched is not None:
                main_uri_key = f"live_{idx + 1}"
                photos_uri[main_uri_key] = _img_to_data_uri(fetched)

        if not main_uri_key:
            if pref_main in _CURATED_PHOTOS and pref_main not in used_main_keys:
                chosen_main = pref_main
            else:
                chosen_main = next(
                    (k for k in ([pref_main] + _FALLBACK_MAIN_ROTATION) if k in _CURATED_PHOTOS and k not in used_main_keys),
                    _FALLBACK_MAIN_ROTATION[idx % len(_FALLBACK_MAIN_ROTATION)],
                )
            used_main_keys.add(chosen_main)
            main_uri_key = _register_curated(chosen_main)
            default_cap_main = _CURATED_PHOTOS.get(chosen_main, ("", "SILICON VALLEY"))[1]
        else:
            default_cap_main = photo_query.upper()[:28] or "EDITORIAL ARCHIVE"

        pref_inset = str(s.get("inset_key") or "").strip().lower()
        chosen_inset = pref_inset if pref_inset in _CURATED_PHOTOS else _FALLBACK_INSET_ROTATION[idx % len(_FALLBACK_INSET_ROTATION)]
        alt_uri_key = _register_curated(chosen_inset, fallback="altman")
        default_cap_alt = _CURATED_PHOTOS.get(chosen_inset, ("", "KEY FIGURE"))[1]

        cap_main = str(s.get("caption_main") or default_cap_main).strip().upper()[:32]
        cap_alt = str(s.get("caption_alt") or default_cap_alt).strip().upper()[:30]

        m_main, m_alt = motion_presets[idx % len(motion_presets)]
        raw_lines = list(s.get("lines") or [])
        pairs: list[tuple[str, str]] = []
        for ln in raw_lines:
            spoken = str(ln.get("spoken") or "").strip()
            if not spoken:
                continue
            sub_html = sanitize_subtitle_html(ln.get("html") or spoken)
            pairs.append((spoken, sub_html))
        if not pairs:
            pairs = [(headline, html_lib.escape(headline))]

        scenes.append(
            {
                "num": f"{idx + 1:02d}",
                "fig": f"FIG. {idx + 1:02d}",
                "section": section,
                "location": location,
                "headline": headline,
                "highlight_phrase": highlight_phrase,
                "stat_num": stat_num,
                "stat_label": stat_label,
                "stat_desc": stat_desc,
                "source": source,
                "accent": accent,
                "layout": layout,
                "photo_main": main_uri_key,
                "photo_alt": alt_uri_key,
                "caption_main": cap_main,
                "caption_alt": cap_alt,
                "motion_main": m_main,
                "motion_alt": m_alt,
                "pre_pause": float(s.get("pre_pause", 0.32)),
            }
        )
        narration_pairs.append(pairs)

    return scenes, photos_uri, narration_pairs


# =============================================================================
# Version A: Swiss Tech Magazine HTML Templates
# =============================================================================
SWISS_VIDEO_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=1080, height=1920, initial-scale=1.0">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 1080px; height: 1920px; overflow: hidden;
    background: #F4F3EF; color: #111214;
    font-family: "Noto Sans CJK SC", "PingFang SC", sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  #stage {
    position: relative; width: 1080px; height: 1920px; overflow: hidden;
    background:
      radial-gradient(circle at 18% 12%, rgba(255,255,255,0.92) 0%, rgba(244,243,239,0) 50%),
      #F4F3EF;
  }
  .swiss-grid {
    position: absolute; inset: 0; pointer-events: none; z-index: 1;
    background-image:
      linear-gradient(to right, rgba(17,18,20,0.04) 1px, transparent 1px),
      linear-gradient(to bottom, rgba(17,18,20,0.04) 1px, transparent 1px);
    background-size: 72px 72px;
  }
  .paper-grain {
    position: absolute; inset: 0; pointer-events: none; z-index: 60; opacity: 0.042;
    mix-blend-mode: multiply;
    background-image: url(__GRAIN_URI__); background-repeat: repeat;
  }
  .progress-track {
    position: absolute; top: 0; left: 0; right: 0; height: 8px;
    background: rgba(17,18,20,0.09); z-index: 50;
  }
  #progress-fill { height: 100%; width: 0%; background: #D9381E; }

  .masthead {
    position: absolute; top: 44px; left: 54px; right: 54px; z-index: 40;
    display: flex; align-items: center; justify-content: space-between;
    padding-bottom: 18px; border-bottom: 3px solid #111214;
  }
  .brand-left { display: flex; align-items: center; gap: 18px; }
  .swiss-mark { width: 18px; height: 42px; background: #D9381E; flex-shrink: 0; }
  .brand-zh {
    font-family: "Noto Serif CJK SC", serif;
    font-size: 36px; font-weight: 900; letter-spacing: 2px; color: #111214;
  }
  .brand-en {
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 16px; font-weight: 700; letter-spacing: 2px; color: #636770;
    margin-top: 2px;
  }
  .masthead-right {
    text-align: right;
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 20px; font-weight: 700; color: #3D4047; line-height: 1.35;
  }

  .sec-row {
    position: absolute; top: 148px; left: 54px; right: 54px; z-index: 35;
    display: flex; align-items: center; justify-content: space-between;
  }
  .sec-tag {
    display: inline-flex; align-items: center; gap: 10px;
    background: #111214; color: #F4F3EF;
    padding: 7px 18px;
    font-size: 21px; font-weight: 800; letter-spacing: 1.5px;
  }
  .sec-tag-bar { width: 8px; height: 22px; background: #D9381E; display: inline-block; }
  .sec-fig {
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 22px; font-weight: 700; color: #636770; letter-spacing: 1.5px;
  }

  #photo-stage {
    position: absolute; top: 214px; left: 54px; right: 54px; height: 775px; z-index: 15;
  }
  .dual-plates {
    width: 100%; height: 100%; display: grid; grid-template-rows: 374px 374px; gap: 22px;
  }
  .plate {
    position: relative; width: 100%; height: 100%;
    background: #FFFFFF; padding: 12px;
    border: 1.5px solid #181A1F;
    box-shadow: 8px 8px 0 rgba(17,18,20,0.08);
  }
  .plate-view { position: relative; width: 100%; height: 100%; overflow: hidden; background: #191B1F; }
  .plate-img {
    width: 100%; height: 100%; object-fit: cover; object-position: center center;
    filter: contrast(1.04) saturate(0.95);
  }
  .plate-label {
    position: absolute; left: 16px; bottom: 16px;
    background: rgba(17,18,20,0.86); color: #F7F6F2;
    padding: 6px 14px;
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 16px; font-weight: 700; letter-spacing: 1.5px;
  }

  .hero-outer { position: relative; width: 100%; height: 100%; }
  .hero-plate {
    position: relative; width: 100%; height: 675px;
    background: #FFFFFF; padding: 12px 12px 46px;
    border: 1.5px solid #181A1F;
    box-shadow: 10px 10px 0 rgba(17,18,20,0.09);
  }
  .hero-cap {
    position: absolute; left: 16px; right: 16px; bottom: 12px;
    display: flex; justify-content: space-between;
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 17px; font-weight: 700; color: #4A4D55; letter-spacing: 1px;
  }
  .inset-card {
    position: absolute; right: 16px; bottom: 4px; width: 320px; height: 348px;
    background: #FFFFFF; padding: 10px 10px 42px;
    border: 2px solid #111214;
    box-shadow: 0 22px 48px rgba(17,18,20,0.28);
    z-index: 25;
  }
  .inset-tab {
    position: absolute; top: -18px; left: 14px;
    background: #D9381E; color: #FFFFFF;
    padding: 4px 12px;
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 15px; font-weight: 700; letter-spacing: 1.5px;
  }
  .inset-card .plate-img { object-position: center 18%; }
  .inset-cap {
    position: absolute; left: 10px; right: 10px; bottom: 10px; text-align: center;
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 15px; font-weight: 700; color: #22242A;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }

  #intel-card {
    position: absolute; top: 1018px; left: 54px; right: 54px; z-index: 25;
    background: #FFFFFF;
    border-top: 6px solid #D9381E;
    border-left: 1.5px solid #181A1F;
    border-right: 1.5px solid #181A1F;
    border-bottom: 1.5px solid #181A1F;
    padding: 30px 34px 28px;
    box-shadow: 10px 10px 0 rgba(17,18,20,0.08);
  }
  .ic-loc {
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 19px; font-weight: 700; letter-spacing: 2px; color: #636770;
    margin-bottom: 12px;
  }
  .ic-headline {
    font-family: "Noto Serif CJK SC", serif;
    font-size: 46px; font-weight: 900; line-height: 1.28; color: #111214;
    margin-bottom: 24px;
  }
  .hl-sweep {
    display: inline;
    background-image: linear-gradient(transparent 58%, rgba(250, 204, 67, 0.65) 58%, rgba(250, 204, 67, 0.65) 95%, transparent 95%);
    background-repeat: no-repeat;
    background-size: var(--hl-pct, 0%) 100%;
    padding: 0 4px;
  }
  .ic-grid {
    display: grid; grid-template-columns: auto 1fr; gap: 24px; align-items: center;
    padding-top: 20px; border-top: 1.5px solid rgba(17,18,20,0.14);
  }
  .ic-num {
    font-family: "Noto Serif CJK SC", serif;
    font-size: 48px; font-weight: 900; line-height: 1; white-space: nowrap;
    color: #D9381E;
  }
  .ic-label { font-size: 26px; font-weight: 800; color: #111214; margin-bottom: 6px; }
  .ic-desc { font-size: 22px; font-weight: 500; color: #52565E; line-height: 1.38; }

  #subtitle-zone {
    position: absolute; left: 50px; right: 50px; bottom: 215px; height: 185px; z-index: 45;
    display: flex; align-items: center; justify-content: center; text-align: center;
  }
  #subtitle-box {
    display: inline-block; max-width: 970px;
    padding: 18px 30px;
    background: rgba(17, 18, 20, 0.93);
    border-left: 5px solid #D9381E;
    box-shadow: 0 14px 36px rgba(17,18,20,0.25);
    font-size: 40px; font-weight: 700; line-height: 1.40; color: #F8F7F4;
  }
  #subtitle-box b { color: #FACC43; font-weight: 900; }

  #source-bar {
    position: absolute; left: 54px; right: 54px; bottom: 146px; z-index: 35;
    display: flex; justify-content: space-between;
    border-top: 1px solid rgba(17,18,20,0.18); padding-top: 14px;
    font-size: 21px; font-weight: 600; color: #5C6068;
  }
</style>
</head>
<body>
<div id="stage">
  <div class="swiss-grid"></div>
  <div class="paper-grain"></div>
  <div class="progress-track"><div id="progress-fill"></div></div>

  <div class="masthead">
    <div class="brand-left">
      <div class="swiss-mark" id="swiss-mark"></div>
      <div>
        <div class="brand-zh">__BRAND_ZH__</div>
        <div class="brand-en">__BRAND_EN__</div>
      </div>
    </div>
    <div class="masthead-right">__DATE_DOT__<br>__ISSUE_LABEL__</div>
  </div>

  <div class="sec-row">
    <div class="sec-tag"><span class="sec-tag-bar" id="sec-bar"></span><span id="sec-text"></span></div>
    <div class="sec-fig" id="sec-fig">FIG. 01 · 01/06</div>
  </div>

  <div id="photo-stage"></div>

  <div id="intel-card">
    <div class="ic-loc" id="ic-loc"></div>
    <div class="ic-headline" id="ic-headline"></div>
    <div class="ic-grid">
      <div class="ic-num" id="ic-num"></div>
      <div>
        <div class="ic-label" id="ic-label"></div>
        <div class="ic-desc" id="ic-desc"></div>
      </div>
    </div>
  </div>

  <div id="subtitle-zone"><div id="subtitle-box"></div></div>
  <div id="source-bar"><span id="src-left"></span><span>FRONTIER INTELLIGENCE</span></div>
</div>
<script>
const CFG = __CONFIG_JSON__;
const PHOTOS = __PHOTOS_JSON__;

const progressFill = document.getElementById('progress-fill');
const swissMark = document.getElementById('swiss-mark');
const secBar = document.getElementById('sec-bar');
const secText = document.getElementById('sec-text');
const secFig = document.getElementById('sec-fig');
const photoStage = document.getElementById('photo-stage');
const intelCard = document.getElementById('intel-card');
const icLoc = document.getElementById('ic-loc');
const icHeadline = document.getElementById('ic-headline');
const icNum = document.getElementById('ic-num');
const icLabel = document.getElementById('ic-label');
const icDesc = document.getElementById('ic-desc');
const subBox = document.getElementById('subtitle-box');
const srcLeft = document.getElementById('src-left');

let activeIdx = -1;

function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
function easeOutCubic(x) { return 1 - Math.pow(1 - clamp(x, 0, 1), 3); }
function esc(s) {
  return String(s || '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function buildStage(s) {
  if (s.layout === 'dual_cover' || s.layout === 'dual_outro') {
    return `
      <div class="dual-plates">
        <div class="plate">
          <div class="plate-view"><img class="plate-img" id="img-main" src="${PHOTOS[s.photo_main]}"/></div>
          <div class="plate-label">${esc(s.caption_main)}</div>
        </div>
        <div class="plate">
          <div class="plate-view"><img class="plate-img" id="img-alt" src="${PHOTOS[s.photo_alt]}"/></div>
          <div class="plate-label">${esc(s.caption_alt)}</div>
        </div>
      </div>`;
  }
  return `
    <div class="hero-outer">
      <div class="hero-plate">
        <div class="plate-view"><img class="plate-img" id="img-main" src="${PHOTOS[s.photo_main]}"/></div>
        <div class="hero-cap"><span>${esc(s.caption_main)}</span><span>${esc(s.fig)}</span></div>
      </div>
      <div class="inset-card" id="inset-card">
        <div class="inset-tab" style="background:${s.accent};">KEY FIGURE</div>
        <div class="plate-view"><img class="plate-img" id="img-alt" src="${PHOTOS[s.photo_alt]}"/></div>
        <div class="inset-cap">${esc(s.caption_alt)}</div>
      </div>
    </div>`;
}

function fmtHeadline(h, p) {
  const safeH = esc(h);
  const safeP = esc(p);
  if (!safeP || !safeH.includes(safeP)) return safeH;
  return safeH.replace(safeP, `<span class="hl-sweep" id="hl-span">${safeP}</span>`);
}

window.renderFrame = function(t) {
  progressFill.style.width = `${clamp(t / CFG.duration, 0, 1) * 100}%`;
  let sIdx = CFG.scenes.length - 1;
  for (let i = 0; i < CFG.scenes.length; i++) {
    if (t >= CFG.scenes[i].start && t < CFG.scenes[i].end) { sIdx = i; break; }
  }
  const s = CFG.scenes[sIdx];
  const dt = Math.max(0, t - s.start);
  const dur = Math.max(0.1, s.end - s.start);
  const u = clamp(dt / dur, 0, 1);

  if (sIdx !== activeIdx) {
    activeIdx = sIdx;
    photoStage.innerHTML = buildStage(s);
    swissMark.style.background = s.accent;
    secBar.style.background = s.accent;
    progressFill.style.background = s.accent;
    intelCard.style.borderTopColor = s.accent;
    icNum.style.color = s.accent;
    subBox.style.borderLeftColor = s.accent;
    secText.textContent = s.section;
    secFig.textContent = `${s.fig} · ${s.num}/${CFG.total_scenes_str}`;
    icLoc.textContent = s.location;
    icHeadline.innerHTML = fmtHeadline(s.headline, s.highlight_phrase);
    icNum.textContent = s.stat_num;
    icLabel.textContent = s.stat_label;
    icDesc.textContent = s.stat_desc;
    srcLeft.textContent = s.source;
  }

  const imgMain = document.getElementById('img-main');
  const imgAlt = document.getElementById('img-alt');
  if (imgMain) {
    const m = s.motion_main;
    imgMain.style.transform = `translate3d(${(m.x0+(m.x1-m.x0)*u).toFixed(2)}px, ${(m.y0+(m.y1-m.y0)*u).toFixed(2)}px, 0) scale(${(m.s0+(m.s1-m.s0)*u).toFixed(5)})`;
  }
  if (imgAlt) {
    const m = s.motion_alt;
    imgAlt.style.transform = `translate3d(${(m.x0+(m.x1-m.x0)*u).toFixed(2)}px, ${(m.y0+(m.y1-m.y0)*u).toFixed(2)}px, 0) scale(${(m.s0+(m.s1-m.s0)*u).toFixed(5)})`;
  }

  const stIn = easeOutCubic(clamp(dt / 0.42, 0, 1));
  photoStage.style.opacity = stIn.toFixed(4);
  photoStage.style.transform = `translate3d(0, ${((1 - stIn) * 24).toFixed(2)}px, 0)`;

  const inset = document.getElementById('inset-card');
  if (inset) {
    const inP = easeOutCubic(clamp((dt - 0.45) / 0.50, 0, 1));
    inset.style.opacity = inP.toFixed(4);
    inset.style.transform = `translate3d(0, ${((1 - inP) * 34).toFixed(2)}px, 0)`;
  }

  const cardIn = easeOutCubic(clamp((dt - 0.10) / 0.45, 0, 1));
  intelCard.style.opacity = cardIn.toFixed(4);
  intelCard.style.transform = `translate3d(0, ${((1 - cardIn) * 20).toFixed(2)}px, 0)`;

  const hl = document.getElementById('hl-span');
  if (hl) {
    const p = easeOutCubic(clamp((dt - 0.42) / 0.72, 0, 1)) * 100;
    hl.style.setProperty('--hl-pct', `${p.toFixed(1)}%`);
  }

  let cap = null;
  for (let i = 0; i < CFG.captions.length; i++) {
    if (t >= CFG.captions[i].start && t <= CFG.captions[i].end) { cap = CFG.captions[i]; break; }
  }
  if (cap) {
    subBox.innerHTML = cap.html;
    subBox.style.opacity = '1';
  } else {
    subBox.style.opacity = '0';
  }
};
</script>
</body>
</html>
"""

SWISS_COVER_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { width: 1080px; height: 1920px; overflow: hidden; background: #F4F3EF; color: #111214; font-family: "Noto Sans CJK SC", sans-serif; }
  #cover { position: relative; width: 1080px; height: 1920px; padding: 54px; display: flex; flex-direction: column; justify-content: space-between; }
  .top { display: flex; justify-content: space-between; align-items: center; border-bottom: 4px solid #111214; padding-bottom: 20px; }
  .tl { display: flex; align-items: center; gap: 18px; }
  .mark { width: 20px; height: 48px; background: #D9381E; }
  .zh { font-family: "Noto Serif CJK SC", serif; font-size: 44px; font-weight: 900; letter-spacing: 3px; }
  .dt { font-family: "DejaVu Sans Mono", monospace; font-size: 22px; font-weight: 700; color: #4A4D55; }
  .mosaic { display: grid; grid-template-columns: 1.25fr 0.75fr; gap: 20px; height: 820px; margin: 24px 0; }
  .left-col, .right-col { display: grid; grid-template-rows: 400px 400px; gap: 20px; }
  .cell { background: #fff; padding: 10px; border: 1.5px solid #181A1F; box-shadow: 8px 8px 0 rgba(17,18,20,0.08); overflow: hidden; }
  .cell img { width: 100%; height: 100%; object-fit: cover; object-position: center 20%; }
  .box { background: #fff; border: 2px solid #111214; border-top: 10px solid #D9381E; padding: 36px 40px; box-shadow: 12px 12px 0 rgba(17,18,20,0.09); }
  .kicker { font-size: 25px; font-weight: 800; letter-spacing: 3px; color: #D9381E; margin-bottom: 16px; }
  .h1 { font-family: "Noto Serif CJK SC", serif; font-size: 72px; font-weight: 900; line-height: 1.22; margin-bottom: 24px; }
  .hl { background: linear-gradient(transparent 56%, rgba(250,204,67,0.72) 56%); padding: 0 6px; }
  .tags { display: flex; gap: 16px; flex-wrap: wrap; }
  .tag { font-size: 25px; font-weight: 800; padding: 10px 22px; background: #111214; color: #F4F3EF; }
  .tag.blue { background: #1450B0; }
  .foot { display: flex; justify-content: space-between; font-family: "DejaVu Sans Mono", monospace; font-size: 21px; color: #5C6068; border-top: 1.5px solid rgba(17,18,20,0.2); padding-top: 16px; }
</style>
</head>
<body>
<div id="cover">
  <div class="top">
    <div class="tl"><div class="mark"></div><div class="zh">__BRAND_ZH__</div></div>
    <div class="dt">__COVER_DATE__</div>
  </div>
  <div class="mosaic">
    <div class="left-col">
      <div class="cell"><img src="__P1__"/></div>
      <div class="cell"><img src="__P2__"/></div>
    </div>
    <div class="right-col">
      <div class="cell"><img src="__P3__"/></div>
      <div class="cell"><img src="__P4__"/></div>
    </div>
  </div>
  <div class="box">
    <div class="kicker">__COVER_KICKER__</div>
    <div class="h1">__COVER_TITLE_HTML__</div>
    <div class="tags">
      <div class="tag">__TAG1__</div>
      <div class="tag blue">__TAG2__</div>
    </div>
  </div>
  <div class="foot"><span>GOOGLE · OPENAI · xAI · ANTHROPIC · NVIDIA</span><span>SWISS TECH EDITION</span></div>
</div>
</body>
</html>
"""


def _launch_browser(playwright_obj: Any, chrome_path: str | None) -> Any:
    kwargs: dict[str, Any] = {
        "args": ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu-sandbox"],
    }
    if chrome_path:
        kwargs["executable_path"] = chrome_path
    return playwright_obj.chromium.launch(**kwargs)


def _render_chunk(
    wid: int,
    f_start: int,
    f_end: int,
    html_path: str,
    frames_dir: str,
    fps: int,
    chrome_path: str | None,
) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = _launch_browser(p, chrome_path)
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        page.goto(f"file://{html_path}", wait_until="load")
        out_p = Path(frames_dir)
        for f in range(f_start, f_end):
            page.evaluate(f"window.renderFrame({f / fps:.5f})")
            page.screenshot(path=str(out_p / f"f_{f:05d}.jpg"), type="jpeg", quality=92)
        browser.close()


def _render_cover_file(cover_html_path: Path, out_cover: Path, chrome_path: str | None) -> None:
    from playwright.sync_api import sync_playwright

    is_png = out_cover.suffix.lower() == ".png"
    with sync_playwright() as p:
        browser = _launch_browser(p, chrome_path)
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        page.goto(f"file://{cover_html_path}", wait_until="load")
        if is_png:
            page.screenshot(path=str(out_cover), type="png")
        else:
            page.screenshot(path=str(out_cover), type="jpeg", quality=94)
        browser.close()


def build_video(
    storyboard_path: Path,
    out_mp4: Path,
    out_cover: Path,
    *,
    fps: int = 30,
    voice: str = DEFAULT_VOICE,
    rate: str = DEFAULT_RATE,
    provider: str = "auto",
    workers: int = 4,
    voice_swap_dir: Path | None = None,
) -> dict[str, Any]:
    import numpy as np

    sys.path.insert(0, str(SCRIPT_DIR))
    from voice_tts import TTSConfig, is_cloned_voice_provider, synthesize_line_async

    spec = json.loads(storyboard_path.read_text(encoding="utf-8"))
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    out_cover.parent.mkdir(parents=True, exist_ok=True)

    date_dot, issue_label = _infer_date_and_issue(spec)
    brand_zh = str(spec.get("brand") or "硅谷 AI 前沿").strip()
    brand_en = str(spec.get("brand_en") or "SILICON VALLEY AI REVIEW").strip()
    bgm_volume = float(spec.get("bgm_volume", DEFAULT_BGM_VOLUME))
    chrome_path = _find_chrome()

    base_cfg = TTSConfig.from_env(provider_override=provider)
    tts_cfg = TTSConfig(
        provider=base_cfg.provider,
        edge_voice=voice or DEFAULT_VOICE,
        edge_rate=rate or DEFAULT_RATE,
        fish_api_key=base_cfg.fish_api_key,
        fish_voice_id=base_cfg.fish_voice_id,
        fish_model=base_cfg.fish_model,
        minimax_api_key=base_cfg.minimax_api_key,
        minimax_voice_id=base_cfg.minimax_voice_id,
        minimax_model=base_cfg.minimax_model,
        minimax_speed=base_cfg.minimax_speed,
        strict_provider=base_cfg.strict_provider,
    )

    with tempfile.TemporaryDirectory(prefix="sv_ai_swiss_") as td:
        tmp = Path(td)
        tts_dir = tmp / "tts"
        frames_dir = tmp / "frames"
        tts_dir.mkdir()
        frames_dir.mkdir()

        print("1/5 Resolving real Silicon Valley AI press photographs...", flush=True)
        scenes, photos_uri, narration_pairs = normalize_storyboard_scenes(spec, tmp)

        print(f"2/5 Synthesizing narration (provider={tts_cfg.provider}, edge={tts_cfg.edge_voice} {tts_cfg.edge_rate})...", flush=True)

        async def _synth_all():
            res = []
            providers_used: set[str] = set()
            idx = 0
            for pairs in narration_pairs:
                s_res = []
                for spoken, sub_html in pairs:
                    wav_p = tts_dir / f"line_{idx:03d}.wav"
                    dur, used = await synthesize_line_async(spoken, wav_p, tts_cfg, trim_silence=True)
                    providers_used.add(used)
                    s_res.append((wav_p, dur, spoken, sub_html))
                    idx += 1
                res.append(s_res)
            return res, providers_used

        by_scene, providers_used = asyncio.run(_synth_all())
        actual_provider = next(iter(providers_used)) if len(providers_used) == 1 else "mixed"
        already_cloned = bool(providers_used) and all(is_cloned_voice_provider(p) for p in providers_used)

        print(f"3/5 Building timeline & studio Marimba/Piano BGM (used={actual_provider})...", flush=True)
        t = 0.35
        voice_segs: list[tuple[float, Path]] = []
        captions: list[dict[str, Any]] = []
        timeline_lines: list[dict[str, Any]] = []
        line_idx = 0

        for s_idx, items in enumerate(by_scene):
            if s_idx > 0:
                t += float(scenes[s_idx].get("pre_pause", 0.32))
            s_start = t
            for j, (wav_p, dur, spoken, sub_html) in enumerate(items):
                st = t
                en = t + dur
                voice_segs.append((st, wav_p))
                captions.append({"start": round(st, 3), "end": round(en + 0.10, 3), "html": sub_html})
                timeline_lines.append(
                    {
                        "index": line_idx,
                        "scene": s_idx + 1,
                        "start": round(st, 3),
                        "end": round(en, 3),
                        "text": spoken,
                    }
                )
                line_idx += 1
                t = en + (0.14 if j < len(items) - 1 else 0.0)
            scenes[s_idx]["start"] = round(s_start, 3)
            scenes[s_idx]["end"] = round(t + 0.25, 3)

        total_dur = round(t + 1.0, 3)
        scenes[-1]["end"] = total_dur
        for i in range(len(scenes) - 1):
            scenes[i]["end"] = scenes[i + 1]["start"]

        total_samples = int(math.ceil(total_dur * SAMPLE_RATE))
        voice_pcm = np.zeros(total_samples, dtype=np.float32)
        for st, wav_p in voice_segs:
            with wave.open(str(wav_p), "rb") as wf:
                pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
            i0 = int(st * SAMPLE_RATE)
            i1 = min(total_samples, i0 + len(pcm))
            voice_pcm[i0:i1] += pcm[: i1 - i0]

        voice_wav = tmp / "voice_master.wav"
        with wave.open(str(voice_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes((np.clip(voice_pcm, -0.98, 0.98) * 32767.0).astype(np.int16).tobytes())

        bgm_wav = render_bgm_wav(tmp / "bgm.wav", total_dur)
        mixed_m4a = tmp / "mixed.m4a"
        fade_out_st = max(0.0, total_dur - 1.6)
        fc = (
            f"[0:a]highpass=f=80,equalizer=f=2800:width_type=o:width=1.3:g=1.8,"
            f"acompressor=threshold=-18dB:ratio=2.5:attack=10:release=110,"
            f"alimiter=limit=0.92,asplit=2[vmain][vsc];"
            f"[1:a]atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
            f"highpass=f=55,lowpass=f=11000,volume={bgm_volume:.3f},"
            f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_st:.3f}:d=1.5[bgm];"
            f"[bgm][vsc]sidechaincompress=threshold=0.020:ratio=4.5:attack=25:release=340:makeup=1[bgm_duck];"
            f"[vmain][bgm_duck]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95[aout]"
        )
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(voice_wav), "-i", str(bgm_wav),
                "-filter_complex", fc, "-map", "[aout]", "-t", f"{total_dur:.3f}",
                "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE), "-ac", "2",
                str(mixed_m4a),
            ],
            check=True,
        )

        # Write _voice_swap/ sidecar for Mac M5 $0 local voice cloning
        if voice_swap_dir is not None:
            voice_swap_dir.mkdir(parents=True, exist_ok=True)
            bgm_m4a = voice_swap_dir / "bgm.m4a"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error", "-i", str(bgm_wav), "-t", f"{total_dur + 1.0:.3f}",
                    "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE), "-ac", "2",
                    str(bgm_m4a),
                ],
                check=True,
            )
            (voice_swap_dir / "timeline.json").write_text(
                json.dumps({"total_duration": total_dur, "lines": timeline_lines}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            manifest = {
                "schema_version": 1,
                "video_filename": out_mp4.name,
                "timeline_filename": "timeline.json",
                "bgm_filename": "bgm.m4a",
                "bgm_volume": bgm_volume,
                "voice_provider": actual_provider,
                "needs_local_voice_swap": not already_cloned,
            }
            (voice_swap_dir / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

        print(f"4/5 Rendering Swiss Tech Magazine cover & {total_dur:.1f}s @ {fps}fps frames...", flush=True)
        cover_meta = spec.get("cover") or {}
        cover_photo_keys = list(cover_meta.get("photos") or ["googleplex", "frontier_sc", "altman", "amodei"])
        while len(cover_photo_keys) < 4:
            cover_photo_keys.append(["googleplex", "frontier_sc", "altman", "amodei"][len(cover_photo_keys)])
        cover_uris = []
        for k in cover_photo_keys[:4]:
            if k in photos_uri:
                cover_uris.append(photos_uri[k])
            else:
                p = _curated_photo_path(k) or _curated_photo_path("googleplex") or _fallback_solid_image(tmp / f"c_{k}.jpg")
                cover_uris.append(_img_to_data_uri(p))

        cover_headline = str(cover_meta.get("headline") or scenes[1]["headline"] if len(scenes) > 1 else scenes[0]["headline"]).strip()
        cover_kicker = str(cover_meta.get("kicker") or "SILICON VALLEY AI REVIEW · 深度情报").strip()
        tag1 = str(cover_meta.get("tag1") or (scenes[1]["stat_num"] if len(scenes) > 1 else "前沿模型")).strip()
        tag2 = str(cover_meta.get("tag2") or (scenes[2]["stat_num"] if len(scenes) > 2 else "算力与合规")).strip()

        cover_html = tmp / "cover.html"
        cover_html.write_text(
            SWISS_COVER_HTML.replace("__BRAND_ZH__", html_lib.escape(brand_zh))
            .replace("__COVER_DATE__", html_lib.escape(f"{date_dot} · {issue_label}"))
            .replace("__P1__", cover_uris[0])
            .replace("__P2__", cover_uris[1])
            .replace("__P3__", cover_uris[2])
            .replace("__P4__", cover_uris[3])
            .replace("__COVER_KICKER__", html_lib.escape(cover_kicker))
            .replace("__COVER_TITLE_HTML__", _format_cover_title_html(cover_headline))
            .replace("__TAG1__", html_lib.escape(tag1))
            .replace("__TAG2__", html_lib.escape(tag2)),
            encoding="utf-8",
        )
        _render_cover_file(cover_html, out_cover, chrome_path)

        grain_uri = _make_grain_data_uri(256, seed=301)
        cfg_payload = {
            "duration": total_dur,
            "total_scenes_str": f"{len(scenes):02d}",
            "scenes": scenes,
            "captions": captions,
        }
        video_html = tmp / "video.html"
        video_html.write_text(
            SWISS_VIDEO_HTML.replace("__BRAND_ZH__", html_lib.escape(brand_zh))
            .replace("__BRAND_EN__", html_lib.escape(brand_en))
            .replace("__DATE_DOT__", html_lib.escape(date_dot))
            .replace("__ISSUE_LABEL__", html_lib.escape(issue_label))
            .replace("__CONFIG_JSON__", json.dumps(cfg_payload, ensure_ascii=False))
            .replace("__PHOTOS_JSON__", json.dumps(photos_uri))
            .replace("__GRAIN_URI__", grain_uri),
            encoding="utf-8",
        )

        total_frames = int(math.ceil(total_dur * fps))
        render_workers = max(1, workers)
        chunk = (total_frames + render_workers - 1) // render_workers
        tasks = [
            (w, w * chunk, min(total_frames, (w + 1) * chunk))
            for w in range(render_workers)
            if w * chunk < total_frames
        ]
        if len(tasks) == 1:
            _render_chunk(0, tasks[0][1], tasks[0][2], str(video_html), str(frames_dir), fps, chrome_path)
        else:
            procs = [
                subprocess.Popen(
                    [
                        sys.executable,
                        str(Path(__file__).resolve()),
                        "--render-chunk",
                        str(w),
                        str(f0),
                        str(f1),
                        str(video_html),
                        str(frames_dir),
                        str(fps),
                        chrome_path or "",
                    ]
                )
                for w, f0, f1 in tasks
            ]
            rc_list = [p.wait() for p in procs]
            if any(rc != 0 for rc in rc_list):
                raise RuntimeError(f"Frame rendering worker failed with exit codes: {rc_list}")

        print(f"5/5 Encoding H.264 MP4 ({out_mp4.name})...", flush=True)
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error", "-nostdin",
                "-framerate", str(fps),
                "-i", str(frames_dir / "f_%05d.jpg"),
                "-i", str(mixed_m4a),
                "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                "-c:a", "copy", "-shortest", "-movflags", "+faststart",
                str(out_mp4),
            ],
            check=True,
        )

    size_mb = out_mp4.stat().st_size / (1024 * 1024)
    print(f"DONE -> {out_mp4} ({size_mb:.2f} MB, {total_dur:.1f}s, voice={actual_provider})", flush=True)
    return {
        "mp4": str(out_mp4),
        "cover": str(out_cover),
        "duration_sec": total_dur,
        "size_mb": round(size_mb, 2),
        "voice_provider": actual_provider,
        "needs_local_voice_swap": not already_cloned,
    }


def main() -> None:
    if len(sys.argv) >= 9 and sys.argv[1] == "--render-chunk":
        _render_chunk(
            int(sys.argv[2]),
            int(sys.argv[3]),
            int(sys.argv[4]),
            sys.argv[5],
            sys.argv[6],
            int(sys.argv[7]),
            sys.argv[8] or None,
        )
        return

    parser = argparse.ArgumentParser(description="Build 1080x1920 Swiss Tech Magazine Silicon Valley AI daily video.")
    parser.add_argument("--storyboard", required=True, help="Input storyboard JSON path")
    parser.add_argument("--out-mp4", required=True, help="Output 9:16 H.264 MP4 path")
    parser.add_argument("--out-cover", required=True, help="Output 9:16 cover poster (.jpg or .png)")
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument("--rate", default=DEFAULT_RATE)
    parser.add_argument("--provider", default="auto", choices=["auto", "fish", "minimax", "edge"])
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--voice-swap-dir", default="", help="Optional directory to emit _voice_swap/ sidecar assets")
    args = parser.parse_args()

    swap_dir = Path(args.voice_swap_dir) if args.voice_swap_dir.strip() else None
    build_video(
        Path(args.storyboard),
        Path(args.out_mp4),
        Path(args.out_cover),
        fps=args.fps,
        voice=args.voice,
        rate=args.rate,
        provider=args.provider,
        workers=args.workers,
        voice_swap_dir=swap_dir,
    )


if __name__ == "__main__":
    main()
