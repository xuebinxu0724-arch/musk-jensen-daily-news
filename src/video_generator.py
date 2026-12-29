"""Render a 9:16 Warm Print Editorial (WSJ / FT / Vox magazine collage) daily briefing MP4 & cover:
- Archival warm cotton paper (#F2EDE4) with subtle editorial grid & pre-rendered cotton grain
- Authentic press & documentary photographs (live Wikimedia / optional Pexels + curated assets/photos/)
- Physical photo prints with masking-taped picture-in-picture portrait/landmark insets
- Real-time yellow highlighter pen sweep + serif KPI callout cards (Playwright 30fps frame engine)
- Microsoft Neural Chinese news anchor voiceover (edge-tts, zh-CN-YunyangNeural +5%)
- Studio SoundFont Chamber Acoustic BGM (Grand Piano + Pizzicato Strings + Cello via FluidSynth)
  with broadcast sidechain auto-ducking
"""

from __future__ import annotations

import asyncio
import base64
import html as html_lib
import io
import json
import logging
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

from .config import ROOT_DIR
from .storyboard import StorySlide, VideoStoryboard, sanitize_subtitle_html

logger = logging.getLogger(__name__)

W, H = 1080, 1920
FPS = 30
SAMPLE_RATE = 44100
XFADE = 0.45

DEFAULT_VOICE = os.environ.get("TTS_VOICE", "zh-CN-YunyangNeural").strip() or "zh-CN-YunyangNeural"
DEFAULT_VOICE_RATE = os.environ.get("TTS_RATE", "+5%").strip() or "+5%"
DEFAULT_BGM_VOLUME = float(os.environ.get("BGM_VOLUME", "0.20") or "0.20")

ASSETS_BG_DIR = ROOT_DIR / "assets" / "backgrounds"
ASSETS_PHOTOS_DIR = ROOT_DIR / "assets" / "photos"

_USER_AGENT = "MuskJensenEditorialBot/2.0 (https://github.com/xuebinxu0724-arch/musk-jensen-daily-news)"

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

_CURATED_PHOTOS: dict[str, str] = {
    "musk": "musk.jpg",
    "jensen": "jensen.jpg",
    "jensen_stage": "jensen_stage.jpg",
    "spacex_launch": "spacex_launch.jpg",
    "spacex_day": "spacex_day.jpg",
    "tesla_modely": "tesla_modely.jpg",
    "nvidia_gpu": "nvidia_gpu.jpg",
    "nvidia_hq": "nvidia_hq.jpg",
}

_THEME_FALLBACK_ORDER: dict[str, list[str]] = {
    "orbital": ["spacex_launch", "spacex_day", "musk"],
    "robotics": ["tesla_modely", "musk", "spacex_day"],
    "datacenter": ["nvidia_gpu", "nvidia_hq", "jensen_stage"],
}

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


def _find_first_existing(candidates: list[str] | tuple[str, ...]) -> str | None:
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


def _find_edge_tts() -> str | None:
    found = shutil.which("edge-tts")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / "edge-tts"
    if local_bin.exists():
        return str(local_bin)
    return None


def _day_of_year_vol(report_date: str) -> str:
    try:
        dt = datetime.strptime(report_date[:10], "%Y-%m-%d")
        return f"VOL.{dt.timetuple().tm_yday:03d}"
    except ValueError:
        return "DAILY"


def wrap_cjk_text(
    draw: Any,
    text: str,
    font: Any,
    max_width: int,
) -> list[str]:
    """Wrap mixed Chinese/English text keeping ASCII words intact and avoiding orphan punctuation."""
    no_line_start = set("，。、；：！？）》」】,.!?;:")
    lines: list[str] = []
    for para in text.split("\n"):
        if not para:
            lines.append("")
            continue
        tokens = re.findall(r"[A-Za-z0-9_.-]+|\s+|.", para)
        cur = ""
        for tok in tokens:
            cand = cur + tok
            bbox = draw.textbbox((0, 0), cand, font=font)
            if bbox[2] - bbox[0] <= max_width or not cur:
                cur = cand
            elif tok in no_line_start:
                cur = cand
            else:
                lines.append(cur.rstrip())
                cur = tok.lstrip()
        if cur:
            lines.append(cur.rstrip())
    return lines


def format_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def write_ass_subtitles(
    cues: list[tuple[float, float, str]],
    out_ass: Path,
) -> None:
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Noto Sans CJK SC,44,&H00FFFFFF,&H0000FFFF,&H000B1220,&HA80B1220,-1,0,0,0,100,100,1,0,3,16,0,2,54,54,185,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header.rstrip()]
    for start, end, text in cues:
        safe = text.replace("{", "(").replace("}", ")")
        lines.append(
            f"Dialogue: 0,{format_ass_time(start)},{format_ass_time(end)},Default,,0,0,0,,{safe}"
        )
    out_ass.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _should_burn_subtitles(explicit: bool | None = None) -> bool:
    """Whether to display the editorial subtitle bar in the rendered Warm Print video.

    Defaults to True (matching the approved Version A editorial template).
    Set BURN_SUBTITLES=false (or 0/no/off) to disable burned-in subtitles when relying on
    platform auto-captions.
    """
    if explicit is not None:
        return explicit
    raw = os.environ.get("BURN_SUBTITLES", "").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return False
    if raw in {"1", "true", "yes", "on"}:
        return True
    return True


# ---------------------------------------------------------------------------
# Pure-Python Standard MIDI File composer -> FluidSynth Chamber Acoustic BGM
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


def compose_studio_bgm_midi(out_midi: Path, duration_sec: float) -> Path:
    """Compose a warm WSJ/Vox-style Chamber Acoustic MIDI score (Grand Piano + Pizzicato + Cello)."""
    tpq = 480
    bpm = 82
    us_per_beat = int(60_000_000 / bpm)
    total_beats = int(duration_sec * bpm / 60.0) + 12

    events: list[tuple[int, bytes]] = [
        (0, b"\xff\x51\x03" + us_per_beat.to_bytes(3, "big"))
    ]

    for ch, prog, vol, pan, rev in [
        (0, 0, 92, 56, 55),   # Acoustic Grand Piano
        (1, 45, 72, 74, 48),  # Pizzicato Strings (crisp editorial pulse)
        (2, 42, 78, 52, 62),  # Warm Cello
    ]:
        events.append((0, bytes([0xC0 | ch, prog])))
        events.append((0, bytes([0xB0 | ch, 7, vol])))
        events.append((0, bytes([0xB0 | ch, 10, pan])))
        events.append((0, bytes([0xB0 | ch, 91, rev])))

    def add_note(ch: int, pitch: int, start_beat: float, dur_beats: float, vel: int) -> None:
        t0 = int(round(start_beat * tpq))
        t1 = int(round((start_beat + dur_beats) * tpq))
        events.append((t0, bytes([0x90 | ch, pitch, max(1, min(127, vel))])))
        events.append((t1, bytes([0x80 | ch, pitch, 0])))

    progression = [
        (45, [57, 60, 64, 67], [60, 64, 67, 64, 60, 64, 69, 64]),  # Am7
        (41, [53, 57, 60, 64], [57, 60, 64, 60, 57, 60, 65, 60]),  # Fmaj7
        (48, [55, 60, 64, 67], [60, 64, 67, 64, 60, 64, 71, 67]),  # Cmaj7
        (43, [55, 59, 62, 67], [59, 62, 67, 62, 59, 62, 64, 62]),  # G6
    ]

    n_bars = (total_beats // 4) + 1
    for bar in range(n_bars):
        b0 = bar * 4.0
        root, chord, pizz = progression[bar % len(progression)]
        add_note(2, root, b0, 3.7, 52)
        for idx, note in enumerate(chord):
            add_note(0, note, b0 + idx * 0.05, 1.8, 48 - idx * 2)
        add_note(0, chord[-1] + 12, b0 + 2.5, 1.3, 42)
        for step, pitch in enumerate(pizz):
            vel = 48 if step % 2 == 0 else 36
            add_note(1, pitch, b0 + step * 0.5, 0.30, vel)

    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, tpq)
    out_midi.write_bytes(header + _encode_midi_track(events))
    return out_midi


def _render_bgm_wav(work_dir: Path, duration_sec: float) -> Path | None:
    fluidsynth = shutil.which("fluidsynth")
    sf2 = _find_first_existing(_SOUNDFONT_CANDIDATES)
    if not fluidsynth or not sf2:
        logger.warning("FluidSynth or GM SoundFont not available; video will use narration only.")
        return None
    midi_path = compose_studio_bgm_midi(work_dir / "bgm.mid", duration_sec=duration_sec + 3.0)
    out_wav = work_dir / "bgm_studio.wav"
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


# ---------------------------------------------------------------------------
# Real press & documentary photo resolution (live fetch + curated local library)
# ---------------------------------------------------------------------------
def _curated_photo_path(key: str) -> Path | None:
    fname = _CURATED_PHOTOS.get(key)
    if fname:
        p = ASSETS_PHOTOS_DIR / fname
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
                    logger.info("Fetched Pexels photo for query '%s'", query)
                    return saved
    except Exception as exc:  # noqa: BLE001
        logger.debug("Pexels photo fetch skipped for '%s': %s", query, exc)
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
                logger.info("Fetched Wikimedia photo (%s) for query '%s'", title, query)
                return saved
    except Exception as exc:  # noqa: BLE001
        logger.debug("Wikimedia photo fetch skipped for '%s': %s", query, exc)
    return None


def _resolve_story_photo(
    slide: StorySlide,
    idx: int,
    work_dir: Path,
    used_urls: set[str],
    used_local_keys: set[str],
) -> Path:
    """Resolve a real documentary photo for a story slide (Pexels -> Wikimedia -> curated assets/photos/)."""
    allow_live = os.environ.get("DISABLE_LIVE_PHOTO_FETCH", "").strip().lower() not in {"1", "true", "yes"}
    if allow_live and slide.photo_query:
        live_out = work_dir / f"story_photo_{idx}.jpg"
        fetched = _try_pexels_photo(slide.photo_query, live_out, used_urls)
        if fetched is None:
            fetched = _try_wikimedia_photo(slide.photo_query, live_out, used_urls)
        if fetched is not None:
            return fetched

    candidates = _THEME_FALLBACK_ORDER.get(slide.theme, ["spacex_launch", "tesla_modely", "nvidia_gpu"])
    for key in [*candidates, "nvidia_hq", "spacex_day", "tesla_modely", "nvidia_gpu", "spacex_launch"]:
        if key in used_local_keys:
            continue
        p = _curated_photo_path(key)
        if p is not None:
            used_local_keys.add(key)
            return p

    # Last-resort fallback to any curated or legacy background image
    for key in _CURATED_PHOTOS:
        p = _curated_photo_path(key)
        if p is not None:
            return p
    return _fallback_solid_image(work_dir / f"fallback_{idx}.jpg")


def _fallback_solid_image(out_path: Path) -> Path:
    from PIL import Image

    if not out_path.exists():
        Image.new("RGB", (1200, 900), (34, 38, 46)).save(out_path, format="JPEG", quality=88)
    return out_path


def _img_to_data_uri(path: Path, max_dim: int = 1500) -> str:
    from PIL import Image

    with Image.open(path) as im:
        rgb = im.convert("RGB")
        if max(rgb.size) > max_dim:
            rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=90)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _make_grain_data_uri(size: int = 256, seed: int = 101) -> str:
    """Pre-render crisp tileable archival cotton-paper grain as a lightweight PNG data URI."""
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(seed)
    noise = rng.normal(128, 34, (size, size)).clip(0, 255).astype(np.uint8)
    im = Image.fromarray(noise, mode="L")
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


# ---------------------------------------------------------------------------
# Voice synthesis & Broadcast Audio Mixing
# ---------------------------------------------------------------------------
async def _synth_edge_line_async(
    text: str,
    out_wav: Path,
    voice: str,
    rate: str,
) -> float:
    import edge_tts

    with tempfile.TemporaryDirectory(prefix="tts_line_") as td:
        raw_mp3 = Path(td) / "raw.mp3"
        last_err: Exception | None = None
        for attempt in range(5):
            try:
                comm = edge_tts.Communicate(
                    text,
                    voice=voice,
                    rate=rate,
                    connect_timeout=20,
                    receive_timeout=60,
                )
                await comm.save(str(raw_mp3))
                last_err = None
                break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if attempt < 4:
                    await asyncio.sleep(1.5 * (attempt + 1))
        if last_err is not None:
            raise RuntimeError(f"Edge TTS failed after 5 attempts: {last_err}") from last_err

        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(raw_mp3),
                "-af",
                (
                    "silenceremove=start_periods=1:start_silence=0.03:start_threshold=-45dB,"
                    "areverse,"
                    "silenceremove=start_periods=1:start_silence=0.03:start_threshold=-45dB,"
                    "areverse"
                ),
                "-ac",
                "1",
                "-ar",
                str(SAMPLE_RATE),
                "-c:a",
                "pcm_s16le",
                str(out_wav),
            ],
            check=True,
        )
    with wave.open(str(out_wav), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


def _build_editorial_timeline_and_voice(
    scene_narration: list[list[tuple[str, str]]],
    work_dir: Path,
    voice: str,
    rate: str,
) -> tuple[Path, list[tuple[float, float]], list[dict[str, Any]], float]:
    """Synthesize all scene lines and assemble a clean mono master voice WAV + exact caption cues."""
    import numpy as np

    tts_dir = work_dir / "tts"
    tts_dir.mkdir(exist_ok=True)

    async def _run_all() -> list[list[tuple[Path, float, str, str]]]:
        res: list[list[tuple[Path, float, str, str]]] = []
        idx = 0
        for pairs in scene_narration:
            s_items: list[tuple[Path, float, str, str]] = []
            for spoken, sub_html in pairs:
                wav_path = tts_dir / f"line_{idx:03d}.wav"
                dur = await _synth_edge_line_async(spoken, wav_path, voice=voice, rate=rate)
                s_items.append((wav_path, dur, spoken, sub_html))
                idx += 1
            res.append(s_items)
        return res

    by_scene = asyncio.run(_run_all())

    t = 0.35
    voice_segs: list[tuple[float, Path]] = []
    captions: list[dict[str, Any]] = []
    scene_spans: list[tuple[float, float]] = []

    for s_idx, items in enumerate(by_scene):
        if s_idx > 0:
            t += 0.34
        s_start = t
        for j, (wav_path, dur, _spoken, sub_html) in enumerate(items):
            st = t
            en = t + dur
            voice_segs.append((st, wav_path))
            captions.append({"start": round(st, 3), "end": round(en + 0.10, 3), "html": sub_html})
            t = en + (0.14 if j < len(items) - 1 else 0.0)
        scene_spans.append((round(s_start, 3), round(t + 0.25, 3)))

    total_dur = round(t + 1.05, 3)
    # Stitch scene boundaries seamlessly
    stitched: list[tuple[float, float]] = []
    for i, (st, _en) in enumerate(scene_spans):
        next_st = scene_spans[i + 1][0] if i < len(scene_spans) - 1 else total_dur
        stitched.append((st, next_st))

    total_samples = int(math.ceil(total_dur * SAMPLE_RATE))
    voice_pcm = np.zeros(total_samples, dtype=np.float32)
    for st, wav_path in voice_segs:
        with wave.open(str(wav_path), "rb") as wf:
            pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        i0 = int(st * SAMPLE_RATE)
        i1 = min(total_samples, i0 + len(pcm))
        voice_pcm[i0:i1] += pcm[: i1 - i0]

    voice_wav = work_dir / "voice_master.wav"
    with wave.open(str(voice_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes((np.clip(voice_pcm, -0.98, 0.98) * 32767.0).astype(np.int16).tobytes())

    return voice_wav, stitched, captions, total_dur


def _mix_audio(
    voice_wav: Path,
    bgm_wav: Path | None,
    out_m4a: Path,
    total_dur: float,
    bgm_vol: float = DEFAULT_BGM_VOLUME,
) -> Path:
    if bgm_wav is not None:
        fade_out_st = max(0.0, total_dur - 1.6)
        fc = (
            f"[0:a]highpass=f=80,equalizer=f=2800:width_type=o:width=1.3:g=1.8,"
            f"acompressor=threshold=-18dB:ratio=2.5:attack=10:release=110,"
            f"alimiter=limit=0.92,asplit=2[vmain][vsc];"
            f"[1:a]atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
            f"highpass=f=55,lowpass=f=11000,volume={bgm_vol:.3f},"
            f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_st:.3f}:d=1.5[bgm];"
            f"[bgm][vsc]sidechaincompress=threshold=0.020:ratio=4.5:attack=25:release=340:makeup=1[bgm_duck];"
            f"[vmain][bgm_duck]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95[aout]"
        )
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(voice_wav), "-i", str(bgm_wav), "-filter_complex", fc]
    else:
        fc = (
            "[0:a]highpass=f=80,equalizer=f=2800:width_type=o:width=1.3:g=1.8,"
            "acompressor=threshold=-18dB:ratio=2.5:attack=10:release=110,alimiter=limit=0.94[aout]"
        )
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(voice_wav), "-filter_complex", fc]

    cmd.extend(
        [
            "-map",
            "[aout]",
            "-t",
            f"{total_dur:.3f}",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "2",
            str(out_m4a),
        ]
    )
    subprocess.run(cmd, check=True)
    return out_m4a


# ---------------------------------------------------------------------------
# Version A: Warm Print Editorial HTML Templates (WSJ / FT / Vox style)
# ---------------------------------------------------------------------------
EDITORIAL_VIDEO_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=1080, height=1920, initial-scale=1.0">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 1080px; height: 1920px; overflow: hidden;
    background: #F2EDE4;
    color: #151412;
    font-family: "Noto Sans CJK SC", "PingFang SC", sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  #stage {
    position: relative; width: 1080px; height: 1920px; overflow: hidden;
    background:
      radial-gradient(circle at 20% 18%, rgba(255,252,245,0.85) 0%, rgba(242,237,228,0) 55%),
      radial-gradient(circle at 85% 82%, rgba(226,216,200,0.55) 0%, rgba(242,237,228,0) 50%),
      #F2EDE4;
  }
  .paper-grid {
    position: absolute; inset: 0; pointer-events: none; z-index: 1;
    background-image:
      linear-gradient(to right, rgba(21,20,18,0.038) 1px, transparent 1px),
      linear-gradient(to bottom, rgba(21,20,18,0.038) 1px, transparent 1px);
    background-size: 90px 90px;
  }
  .paper-grain {
    position: absolute; inset: 0; pointer-events: none; z-index: 60; opacity: 0.055;
    mix-blend-mode: multiply;
    background-image: url(__GRAIN_URI__); background-repeat: repeat;
  }
  .progress-track {
    position: absolute; top: 0; left: 0; right: 0; height: 7px;
    background: rgba(21,20,18,0.10); z-index: 50;
  }
  #progress-fill { height: 100%; width: 0%; background: #C8281E; }

  .masthead {
    position: absolute; top: 44px; left: 56px; right: 56px; z-index: 40;
    border-top: 4px solid #151412;
    border-bottom: 1.5px solid #151412;
    padding: 16px 0 14px;
    display: flex; align-items: baseline; justify-content: space-between;
  }
  .masthead::after {
    content: ""; position: absolute; left: 0; right: 0; bottom: -6px;
    height: 1.5px; background: rgba(21,20,18,0.35);
  }
  .brand-left { display: flex; align-items: baseline; gap: 16px; }
  .brand-zh {
    font-family: "Noto Serif CJK SC", "Liberation Serif", serif;
    font-size: 36px; font-weight: 900; letter-spacing: 3px; color: #151412;
  }
  .brand-en {
    font-family: "Liberation Serif", Georgia, serif;
    font-size: 20px; font-weight: 700; letter-spacing: 2.5px; color: #6B655D;
  }
  .masthead-right {
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 21px; font-weight: 700; letter-spacing: 1px; color: #4A4640;
  }

  .section-bar {
    position: absolute; top: 146px; left: 56px; right: 56px; z-index: 35;
    display: flex; align-items: center; justify-content: space-between;
  }
  .sec-pill {
    display: inline-flex; align-items: center; gap: 12px;
    font-size: 23px; font-weight: 800; letter-spacing: 2px; color: #C8281E;
  }
  .sec-dot { width: 12px; height: 12px; background: #C8281E; display: inline-block; }
  .sec-num {
    font-family: "Liberation Serif", serif; font-style: italic;
    font-size: 26px; font-weight: 700; color: #78716C;
  }

  #photo-stage {
    position: absolute; top: 206px; left: 56px; right: 56px; height: 790px;
    z-index: 15;
  }

  .dual-wrap {
    width: 100%; height: 100%; display: grid; grid-template-columns: 1fr 1fr; gap: 22px;
  }
  .print-frame {
    position: relative; width: 100%; height: 100%;
    background: #FFFFFF; padding: 14px 14px 52px;
    box-shadow: 0 22px 48px rgba(20,18,14,0.16), 0 3px 10px rgba(20,18,14,0.08);
    border: 1px solid rgba(21,20,18,0.12);
    overflow: hidden;
  }
  .print-viewport {
    position: relative; width: 100%; height: 100%; overflow: hidden; background: #1B1A18;
  }
  .print-img {
    width: 100%; height: 100%; object-fit: cover; object-position: center 20%;
    filter: contrast(1.04) saturate(0.92);
    will-change: transform;
  }
  .print-caption {
    position: absolute; left: 16px; right: 16px; bottom: 14px;
    display: flex; justify-content: space-between; align-items: center;
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 17px; font-weight: 700; letter-spacing: 1px; color: #44403C;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }

  .hero-print-outer { position: relative; width: 100%; height: 100%; }
  .hero-print {
    position: relative; width: 100%; height: 685px;
    background: #FFFFFF; padding: 14px 14px 48px;
    box-shadow: 0 24px 54px rgba(20,18,14,0.17), 0 4px 12px rgba(20,18,14,0.08);
    border: 1px solid rgba(21,20,18,0.12);
  }
  .hero-print .print-img { object-position: center center; }

  .inset-photo {
    position: absolute; right: 18px; bottom: 4px; width: 310px; height: 345px;
    background: #FFFFFF; padding: 10px 10px 38px;
    box-shadow: 0 26px 56px rgba(15,13,10,0.32), 0 4px 14px rgba(15,13,10,0.16);
    border: 1px solid rgba(21,20,18,0.16);
    z-index: 25;
    transform-origin: center center;
  }
  .inset-photo .print-viewport { background: #181818; }
  .inset-photo .print-img { object-position: center 18%; }
  .inset-photo .print-caption {
    left: 10px; right: 10px; bottom: 10px; font-size: 15px; justify-content: center;
  }
  .tape-strip {
    position: absolute; top: -15px; left: 50%; transform: translateX(-50%) rotate(-2deg);
    width: 112px; height: 30px;
    background: rgba(235, 224, 198, 0.86);
    border-left: 1px dashed rgba(120,113,108,0.35);
    border-right: 1px dashed rgba(120,113,108,0.35);
    box-shadow: 0 2px 6px rgba(0,0,0,0.08);
  }

  #article-card {
    position: absolute; top: 1030px; left: 56px; right: 56px; z-index: 25;
    background: #FCFBF8;
    border: 1.5px solid #1E1C1A;
    border-left: 9px solid #C8281E;
    padding: 32px 36px 28px;
    box-shadow: 10px 10px 0px rgba(21,20,18,0.09);
  }
  .art-loc {
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 20px; font-weight: 700; letter-spacing: 2px; color: #78716C;
    margin-bottom: 12px;
  }
  .art-headline {
    font-family: "Noto Serif CJK SC", "Liberation Serif", serif;
    font-size: 46px; font-weight: 900; line-height: 1.28; color: #141412;
    margin-bottom: 24px;
  }
  .hl-wrap {
    position: relative; display: inline;
    background-image: linear-gradient(transparent 54%, rgba(246, 206, 86, 0.62) 54%, rgba(246, 206, 86, 0.62) 94%, transparent 94%);
    background-repeat: no-repeat;
    background-size: var(--hl-pct, 0%) 100%;
    padding: 0 4px;
  }
  .art-divider { height: 1.5px; background: rgba(21,20,18,0.15); margin-bottom: 20px; }
  .art-stat-row { display: flex; align-items: center; gap: 26px; }
  .art-stat-num {
    font-family: "Noto Serif CJK SC", "Liberation Serif", serif;
    font-size: 52px; font-weight: 900; line-height: 1; white-space: nowrap;
    color: #C8281E; font-variant-numeric: tabular-nums;
  }
  .art-stat-meta { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
  .art-stat-label { font-size: 26px; font-weight: 800; color: #1C1917; }
  .art-stat-desc { font-size: 22px; font-weight: 500; color: #57534E; line-height: 1.36; }

  #subtitle-zone {
    position: absolute; left: 52px; right: 52px; bottom: 215px; height: 185px; z-index: 45;
    display: flex; align-items: center; justify-content: center; text-align: center;
  }
  #subtitle-box {
    display: inline-block; max-width: 970px;
    padding: 18px 32px;
    background: rgba(20, 19, 17, 0.92);
    border-left: 5px solid #E5B94C;
    box-shadow: 0 14px 36px rgba(20,18,14,0.28);
    font-size: 40px; font-weight: 700; line-height: 1.40; color: #F9F6F0;
    letter-spacing: 0.5px;
  }
  #subtitle-box b { color: #F6CE56; font-weight: 900; }

  #source-bar {
    position: absolute; left: 56px; right: 56px; bottom: 146px; z-index: 35;
    display: flex; justify-content: space-between; align-items: center;
    border-top: 1px solid rgba(21,20,18,0.18); padding-top: 14px;
    font-size: 21px; font-weight: 600; color: #6B655D;
  }
</style>
</head>
<body>
<div id="stage">
  <div class="paper-grid"></div>
  <div class="paper-grain"></div>
  <div class="progress-track"><div id="progress-fill"></div></div>
  <div class="masthead">
    <div class="brand-left">
      <div class="brand-zh">双雄速报</div>
      <div class="brand-en">MUSK × HUANG</div>
    </div>
    <div class="masthead-right">__MASTHEAD_RIGHT__</div>
  </div>
  <div class="section-bar">
    <div class="sec-pill" id="sec-pill"><span class="sec-dot" id="sec-dot"></span><span id="sec-text"></span></div>
    <div class="sec-num" id="sec-num">01 / 05</div>
  </div>

  <div id="photo-stage"></div>

  <div id="article-card">
    <div class="art-loc" id="art-loc"></div>
    <div class="art-headline" id="art-headline"></div>
    <div class="art-divider"></div>
    <div class="art-stat-row">
      <div class="art-stat-num" id="art-stat-num"></div>
      <div class="art-stat-meta">
        <div class="art-stat-label" id="art-stat-label"></div>
        <div class="art-stat-desc" id="art-stat-desc"></div>
      </div>
    </div>
  </div>

  <div id="subtitle-zone"><div id="subtitle-box"></div></div>
  <div id="source-bar">
    <span id="src-left"></span>
    <span>EDITORIAL BRIEFING</span>
  </div>
</div>

<script>
const CFG = __CONFIG_JSON__;
const PHOTOS = __PHOTOS_JSON__;

const progressFill = document.getElementById('progress-fill');
const secText = document.getElementById('sec-text');
const secDot = document.getElementById('sec-dot');
const secPill = document.getElementById('sec-pill');
const secNum = document.getElementById('sec-num');
const photoStage = document.getElementById('photo-stage');
const articleCard = document.getElementById('article-card');
const artLoc = document.getElementById('art-loc');
const artHeadline = document.getElementById('art-headline');
const artStatNum = document.getElementById('art-stat-num');
const artStatLabel = document.getElementById('art-stat-label');
const artStatDesc = document.getElementById('art-stat-desc');
const subZone = document.getElementById('subtitle-zone');
const subBox = document.getElementById('subtitle-box');
const srcLeft = document.getElementById('src-left');

if (!CFG.show_subtitles) {
  subZone.style.display = 'none';
}

let activeIdx = -1;

function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
function easeOutCubic(x) { return 1 - Math.pow(1 - clamp(x, 0, 1), 3); }
function easeOutBack(x) {
  const c1 = 1.35, c3 = c1 + 1;
  const u = clamp(x, 0, 1);
  return 1 + c3 * Math.pow(u - 1, 3) + c1 * Math.pow(u - 1, 2);
}
function esc(s) {
  return String(s || '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function buildPhotoMarkup(s) {
  if (s.layout === 'dual_cover' || s.layout === 'dual_outro') {
    return `
      <div class="dual-wrap">
        <div class="print-frame" id="pf-left" style="transform: rotate(-1.0deg);">
          <div class="print-viewport"><img class="print-img" id="img-main" src="${PHOTOS[s.photo_main]}"/></div>
          <div class="print-caption"><span>${esc(s.caption_main)}</span></div>
        </div>
        <div class="print-frame" id="pf-right" style="transform: rotate(1.0deg);">
          <div class="print-viewport"><img class="print-img" id="img-alt" src="${PHOTOS[s.photo_alt]}"/></div>
          <div class="print-caption"><span>${esc(s.caption_alt)}</span></div>
        </div>
      </div>`;
  }
  return `
    <div class="hero-print-outer">
      <div class="hero-print" id="pf-hero">
        <div class="print-viewport"><img class="print-img" id="img-main" src="${PHOTOS[s.photo_main]}"/></div>
        <div class="print-caption"><span>${esc(s.caption_main)}</span><span>ARCHIVE PHOTO</span></div>
      </div>
      <div class="inset-photo" id="pf-inset">
        <div class="tape-strip"></div>
        <div class="print-viewport"><img class="print-img" id="img-alt" src="${PHOTOS[s.photo_alt]}"/></div>
        <div class="print-caption"><span>${esc(s.caption_alt)}</span></div>
      </div>
    </div>`;
}

function formatHeadlineWithHighlight(headline, phrase) {
  const safeH = esc(headline);
  const safeP = esc(phrase);
  if (!safeP || !safeH.includes(safeP)) return safeH;
  return safeH.replace(safeP, `<span class="hl-wrap" id="hl-span">${safeP}</span>`);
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
    photoStage.innerHTML = buildPhotoMarkup(s);
    secText.textContent = s.section;
    secDot.style.background = s.accent_hex;
    secPill.style.color = s.accent_hex;
    progressFill.style.background = s.accent_hex;
    secNum.textContent = `${s.num} / ${CFG.total_scenes_str}`;
    articleCard.style.borderLeftColor = s.accent_hex;
    artStatNum.style.color = s.accent_hex;
    artLoc.textContent = s.location;
    artHeadline.innerHTML = formatHeadlineWithHighlight(s.headline, s.highlight_phrase);
    artStatNum.textContent = s.stat_num;
    artStatLabel.textContent = s.stat_label;
    artStatDesc.textContent = s.stat_desc;
    srcLeft.textContent = s.source;
  }

  const imgMain = document.getElementById('img-main');
  const imgAlt = document.getElementById('img-alt');
  if (imgMain) {
    const m = s.motion_main;
    const sc = m.s0 + (m.s1 - m.s0) * u;
    const tx = m.x0 + (m.x1 - m.x0) * u;
    const ty = m.y0 + (m.y1 - m.y0) * u;
    imgMain.style.transform = `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0) scale(${sc.toFixed(5)})`;
  }
  if (imgAlt) {
    const m = s.motion_alt;
    const sc = m.s0 + (m.s1 - m.s0) * u;
    const tx = m.x0 + (m.x1 - m.x0) * u;
    const ty = m.y0 + (m.y1 - m.y0) * u;
    imgAlt.style.transform = `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0) scale(${sc.toFixed(5)})`;
  }

  const stageIn = easeOutCubic(clamp(dt / 0.45, 0, 1));
  photoStage.style.opacity = stageIn.toFixed(4);
  photoStage.style.transform = `translate3d(0, ${((1 - stageIn) * 26).toFixed(2)}px, 0)`;

  const inset = document.getElementById('pf-inset');
  if (inset) {
    const inP = easeOutBack(clamp((dt - 0.55) / 0.65, 0, 1));
    const op = clamp((dt - 0.50) / 0.35, 0, 1);
    const yOff = (1 - inP) * 54;
    const rot = 2.2 - 0.4 * u;
    inset.style.opacity = op.toFixed(4);
    inset.style.transform = `translate3d(0, ${yOff.toFixed(2)}px, 0) rotate(${rot.toFixed(2)}deg)`;
  }

  const cardIn = easeOutCubic(clamp((dt - 0.12) / 0.48, 0, 1));
  articleCard.style.opacity = cardIn.toFixed(4);
  articleCard.style.transform = `translate3d(0, ${((1 - cardIn) * 22).toFixed(2)}px, 0)`;

  const hl = document.getElementById('hl-span');
  if (hl) {
    const hlP = easeOutCubic(clamp((dt - 0.45) / 0.75, 0, 1)) * 100;
    hl.style.setProperty('--hl-pct', `${hlP.toFixed(1)}%`);
  }

  if (CFG.show_subtitles) {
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
  }
};
</script>
</body>
</html>
"""

EDITORIAL_COVER_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { width: 1080px; height: 1920px; overflow: hidden; background: #F2EDE4; color: #151412; font-family: "Noto Sans CJK SC", sans-serif; }
  #cover {
    position: relative; width: 1080px; height: 1920px; padding: 54px 56px;
    display: flex; flex-direction: column; justify-content: space-between;
    background:
      radial-gradient(circle at 20% 18%, rgba(255,252,245,0.85) 0%, rgba(242,237,228,0) 55%),
      #F2EDE4;
  }
  .top-rule { border-top: 6px solid #151412; border-bottom: 2px solid #151412; padding: 18px 0; display: flex; justify-content: space-between; align-items: baseline; }
  .b-zh { font-family: "Noto Serif CJK SC", serif; font-size: 46px; font-weight: 900; letter-spacing: 5px; }
  .b-dt { font-family: "DejaVu Sans Mono", monospace; font-size: 24px; font-weight: 700; color: #57534E; }
  .photos { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; height: 830px; margin: 26px 0; }
  .pf { background: #fff; padding: 14px 14px 48px; box-shadow: 0 24px 54px rgba(20,18,14,0.18); border: 1px solid rgba(21,20,18,0.14); }
  .pf img { width: 100%; height: 100%; object-fit: cover; object-position: center 18%; }
  .pf-cap { margin-top: 12px; font-family: "DejaVu Sans Mono", monospace; font-size: 19px; font-weight: 700; color: #44403C; text-align: center; }
  .headline-box { background: #FCFBF8; border: 2px solid #151412; border-left: 12px solid #C8281E; padding: 36px 40px; box-shadow: 12px 12px 0 rgba(21,20,18,0.10); }
  .kicker { font-size: 26px; font-weight: 800; letter-spacing: 3px; color: #C8281E; margin-bottom: 16px; }
  .h1 { font-family: "Noto Serif CJK SC", serif; font-size: 72px; font-weight: 900; line-height: 1.22; margin-bottom: 26px; }
  .hl { background: linear-gradient(transparent 55%, rgba(246,206,86,0.72) 55%); padding: 0 6px; }
  .tags { display: flex; gap: 16px; flex-wrap: wrap; }
  .tag { font-size: 25px; font-weight: 800; padding: 10px 22px; background: #151412; color: #F5F1E8; }
  .tag.green { background: #1E6B3A; }
  .foot { display: flex; justify-content: space-between; font-family: "DejaVu Sans Mono", monospace; font-size: 22px; color: #6B655D; border-top: 1.5px solid rgba(21,20,18,0.2); padding-top: 16px; }
</style>
</head>
<body>
<div id="cover">
  <div class="top-rule"><div class="b-zh">双雄速报</div><div class="b-dt">__COVER_DATE__</div></div>
  <div class="photos">
    <div class="pf" style="transform:rotate(-1deg);"><img src="__MUSK__"/><div class="pf-cap">ELON MUSK</div></div>
    <div class="pf" style="transform:rotate(1deg);"><img src="__JENSEN__"/><div class="pf-cap">JENSEN HUANG</div></div>
  </div>
  <div class="headline-box">
    <div class="kicker">__COVER_KICKER__</div>
    <div class="h1">__COVER_TITLE_HTML__</div>
    <div class="tags">
      <div class="tag">__TAG1__</div>
      <div class="tag green">__TAG2__</div>
    </div>
  </div>
  <div class="foot"><span>SPACEX · TESLA · NVIDIA</span><span>EDITORIAL BRIEFING</span></div>
</div>
</body>
</html>
"""


def _format_cover_title_html(headline: str) -> str:
    clean = re.sub(r"\s+", " ", headline).strip()
    vis_len = sum(0.55 if ord(ch) < 128 else 1.0 for ch in clean)
    if vis_len <= 8.5:
        return f'<span class="hl">{html_lib.escape(clean)}</span>'
    for sep in ("：", ":", "，", ",", "！", "!", "｜", "|"):
        pos = clean.find(sep)
        if pos > 0:
            left = clean[: pos + (0 if sep in ("：", ":", "，", ",", "｜", "|") else 1)].strip()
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


def _launch_browser(playwright_obj: Any, chrome_path: str | None) -> Any:
    launch_kwargs: dict[str, Any] = {
        "args": ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu-sandbox"],
    }
    if chrome_path:
        launch_kwargs["executable_path"] = chrome_path
    return playwright_obj.chromium.launch(**launch_kwargs)


def _render_frame_chunk(args: tuple[int, int, int, str, str, int, str | None]) -> None:
    _wid, f_start, f_end, html_path, frames_dir, fps, chrome_path = args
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


def _render_cover_via_playwright(cover_html_path: Path, output_path: Path, chrome_path: str | None) -> None:
    from playwright.sync_api import sync_playwright

    is_png = output_path.suffix.lower() == ".png"
    with sync_playwright() as p:
        browser = _launch_browser(p, chrome_path)
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        page.goto(f"file://{cover_html_path}", wait_until="load")
        if is_png:
            page.screenshot(path=str(output_path), type="png")
        else:
            page.screenshot(path=str(output_path), type="jpeg", quality=94)
        browser.close()


def build_editorial_scenes_spec(
    storyboard: VideoStoryboard,
    work_dir: Path,
) -> tuple[list[dict[str, Any]], dict[str, str], list[list[tuple[str, str]]]]:
    """Convert VideoStoryboard into Version A scene definitions, photo data URIs, and narration pairs."""
    used_urls: set[str] = set()
    used_local: set[str] = set()
    photos_uri: dict[str, str] = {}

    def _register_curated(key: str, fallback_key: str = "musk") -> str:
        if key in photos_uri:
            return key
        p = _curated_photo_path(key) or _curated_photo_path(fallback_key)
        if p is None:
            p = _fallback_solid_image(work_dir / f"solid_{key}.jpg")
        photos_uri[key] = _img_to_data_uri(p)
        return key

    _register_curated("musk")
    _register_curated("jensen")
    _register_curated("spacex_day", "spacex_launch")
    _register_curated("nvidia_hq", "nvidia_gpu")

    stories = storyboard.stories[:4]
    total_scenes = len(stories) + 2

    motion_presets = [
        ({"s0": 1.02, "s1": 1.10, "x0": -12, "x1": 12, "y0": 12, "y1": -14}, {"s0": 1.03, "s1": 1.08, "x0": 0, "x1": -8, "y0": -8, "y1": 4}),
        ({"s0": 1.09, "s1": 1.02, "x0": 14, "x1": -14, "y0": 0, "y1": -8}, {"s0": 1.02, "s1": 1.08, "x0": -6, "x1": 6, "y0": 0, "y1": -8}),
        ({"s0": 1.02, "s1": 1.11, "x0": -10, "x1": 14, "y0": 8, "y1": -12}, {"s0": 1.08, "s1": 1.02, "x0": 10, "x1": -10, "y0": 0, "y1": 0}),
        ({"s0": 1.02, "s1": 1.09, "x0": 12, "x1": -12, "y0": 0, "y1": -8}, {"s0": 1.04, "s1": 1.09, "x0": 0, "x1": -8, "y0": 6, "y1": -8}),
    ]

    scenes: list[dict[str, Any]] = []
    narration_pairs: list[list[tuple[str, str]]] = []

    # Scene 1: Dual Portrait Opening Cover
    cover_subs = storyboard.cover_subtitle_lines or [sanitize_subtitle_html(x) for x in storyboard.cover_narration]
    scenes.append(
        {
            "num": "01",
            "section": "封面焦点 · DUAL BRIEFING",
            "location": f"SILICON VALLEY · {storyboard.date_dot}",
            "headline": storyboard.cover_headline or "马斯克与黄仁勋：今日核心焦点",
            "highlight_phrase": storyboard.cover_highlight or "",
            "stat_num": storyboard.cover_stat_num or storyboard.report_date[:4],
            "stat_label": storyboard.cover_stat_label or "双雄动态深度速报",
            "stat_desc": storyboard.cover_stat_desc or " · ".join(storyboard.cover_tags[:3]),
            "source": "综合公开财报与主流科技媒体",
            "accent_hex": "#C8281E",
            "layout": "dual_cover",
            "photo_main": "musk",
            "photo_alt": "jensen",
            "caption_main": "ELON MUSK · SPACEX / TESLA",
            "caption_alt": "JENSEN HUANG · NVIDIA",
            "motion_main": {"s0": 1.02, "s1": 1.08, "x0": 0, "x1": -8, "y0": 0, "y1": -6},
            "motion_alt": {"s0": 1.06, "s1": 1.01, "x0": 6, "x1": 0, "y0": 0, "y1": -6},
        }
    )
    narration_pairs.append(
        [
            (spoken, cover_subs[i] if i < len(cover_subs) else sanitize_subtitle_html(spoken))
            for i, spoken in enumerate(storyboard.cover_narration)
        ]
    )

    # Scenes 2..N-1: Story Slides with real hero photo + masking-taped portrait/landmark inset
    for idx, slide in enumerate(stories):
        main_key = f"story_{idx + 1}"
        main_photo_path = _resolve_story_photo(slide, idx + 1, work_dir, used_urls, used_local)
        photos_uri[main_key] = _img_to_data_uri(main_photo_path)

        inset_key = _register_curated(slide.inset_key or "jensen_stage", fallback_key="musk")
        m_main, m_alt = motion_presets[idx % len(motion_presets)]

        headline = slide.headline or "".join(slide.title_lines)
        stat_num = slide.stat_num or (slide.metrics[0][1] if slide.metrics else f"0{idx + 1}")
        stat_label = slide.stat_label or (slide.metrics[0][0] if slide.metrics else "关键动态")
        subs = slide.subtitle_lines or [sanitize_subtitle_html(x) for x in slide.narration_lines]

        scenes.append(
            {
                "num": f"{idx + 2:02d}",
                "section": slide.section or slide.badge,
                "location": slide.location or f"BRIEFING · {storyboard.date_dot}",
                "headline": headline,
                "highlight_phrase": slide.highlight_phrase or "",
                "stat_num": stat_num,
                "stat_label": stat_label,
                "stat_desc": slide.body[:56],
                "source": slide.footer,
                "accent_hex": slide.accent_hex or "#C8281E",
                "layout": "hero_inset",
                "photo_main": main_key,
                "photo_alt": inset_key,
                "caption_main": (slide.photo_caption or "EDITORIAL ARCHIVE").upper(),
                "caption_alt": (slide.inset_caption or inset_key.upper()).upper(),
                "motion_main": m_main,
                "motion_alt": m_alt,
            }
        )
        narration_pairs.append(
            [
                (spoken, subs[i] if i < len(subs) else sanitize_subtitle_html(spoken))
                for i, spoken in enumerate(slide.narration_lines)
            ]
        )

    # Final Scene: Dual Outro Perspective & A/B Question
    outro_subs = storyboard.outro_subtitle_lines or [sanitize_subtitle_html(x) for x in storyboard.outro_narration]
    scenes.append(
        {
            "num": f"{total_scenes:02d}",
            "section": "编辑部观察 · TAKEAWAY",
            "location": f"DAILY PERSPECTIVE · {storyboard.date_dot}",
            "headline": storyboard.outro_headline or "算力扩张与产业变局，你怎么看？",
            "highlight_phrase": storyboard.outro_highlight or "",
            "stat_num": storyboard.outro_stat_num or "A / B",
            "stat_label": storyboard.outro_stat_label or "A：算力需求继续爆发  |  B：监管风险先兑现",
            "stat_desc": storyboard.outro_quote.replace("\n", " ")[:56] or "欢迎在评论区留下你的判断",
            "source": "马斯克 × 黄仁勋 每日纪实简报",
            "accent_hex": "#1E6B3A",
            "layout": "dual_outro",
            "photo_main": "spacex_day",
            "photo_alt": "nvidia_hq",
            "caption_main": "SPACEX LAUNCH",
            "caption_alt": "NVIDIA HEADQUARTERS",
            "motion_main": {"s0": 1.03, "s1": 1.09, "x0": 0, "x1": -10, "y0": 10, "y1": -12},
            "motion_alt": {"s0": 1.08, "s1": 1.02, "x0": -10, "x1": 10, "y0": 0, "y1": 0},
        }
    )
    narration_pairs.append(
        [
            (spoken, outro_subs[i] if i < len(outro_subs) else sanitize_subtitle_html(spoken))
            for i, spoken in enumerate(storyboard.outro_narration)
        ]
    )

    return scenes, photos_uri, narration_pairs


def render_cover_poster(storyboard: VideoStoryboard, output_jpg: Path) -> Path:
    """Render a 1080x1920 Warm Print Editorial cover poster featuring Musk & Jensen portraits."""
    output_jpg.parent.mkdir(parents=True, exist_ok=True)
    chrome_path = _find_chrome()

    pub = storyboard.publish_copy
    headline = (
        (pub.wechat_title if pub else "") or storyboard.cover_headline or "马斯克与黄仁勋每日焦点"
    ).strip()
    kicker = (
        (pub.wechat_cover_subtitle if pub else "") or f"MUSK × HUANG · {storyboard.date_dot} 深度简报"
    ).strip()
    tag1 = (storyboard.cover_tags[0] if storyboard.cover_tags else "SpaceX 进展").strip()
    tag2 = (storyboard.cover_tags[1] if len(storyboard.cover_tags) > 1 else "英伟达算力").strip()

    with tempfile.TemporaryDirectory(prefix="editorial_cover_") as tmp_str:
        tmp_dir = Path(tmp_str)
        musk_p = _curated_photo_path("musk") or _fallback_solid_image(tmp_dir / "musk.jpg")
        jensen_p = _curated_photo_path("jensen") or _fallback_solid_image(tmp_dir / "jensen.jpg")

        cover_html = tmp_dir / "cover.html"
        cover_html.write_text(
            EDITORIAL_COVER_HTML.replace("__COVER_DATE__", html_lib.escape(f"{storyboard.date_dot} · {_day_of_year_vol(storyboard.report_date)}"))
            .replace("__MUSK__", _img_to_data_uri(musk_p))
            .replace("__JENSEN__", _img_to_data_uri(jensen_p))
            .replace("__COVER_KICKER__", html_lib.escape(kicker))
            .replace("__COVER_TITLE_HTML__", _format_cover_title_html(headline))
            .replace("__TAG1__", html_lib.escape(tag1))
            .replace("__TAG2__", html_lib.escape(tag2)),
            encoding="utf-8",
        )
        _render_cover_via_playwright(cover_html, output_jpg, chrome_path)

    logger.info("Rendered Warm Print Editorial cover poster: %s", output_jpg)
    return output_jpg


def render_daily_video(
    storyboard: VideoStoryboard,
    output_mp4: Path,
    burn_subtitles: bool | None = None,
    workers: int | None = None,
) -> Path:
    """Render the complete 9:16 Warm Print Editorial voiced daily briefing video to output_mp4."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg / ffprobe not installed.")

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    show_subtitles = _should_burn_subtitles(burn_subtitles)
    chrome_path = _find_chrome()
    render_workers = workers or max(1, min(4, int(os.environ.get("VIDEO_RENDER_WORKERS", "4") or "4")))

    with tempfile.TemporaryDirectory(prefix="daily_editorial_video_") as tmp_str:
        work_dir = Path(tmp_str)
        frames_dir = work_dir / "frames"
        frames_dir.mkdir()

        logger.info("Resolving real documentary photos & editorial scenes...")
        scenes, photos_uri, narration_pairs = build_editorial_scenes_spec(storyboard, work_dir)

        logger.info(
            "Synthesizing Neural Chinese news anchor voice (%s %s, subtitles=%s)...",
            DEFAULT_VOICE,
            DEFAULT_VOICE_RATE,
            show_subtitles,
        )
        voice_wav, scene_spans, captions, total_duration = _build_editorial_timeline_and_voice(
            narration_pairs,
            work_dir,
            voice=DEFAULT_VOICE,
            rate=DEFAULT_VOICE_RATE,
        )
        for sc, (st, en) in zip(scenes, scene_spans):
            sc["start"] = st
            sc["end"] = en

        logger.info("Rendering Studio Chamber Acoustic BGM (%.1fs)...", total_duration)
        bgm_wav = _render_bgm_wav(work_dir, total_duration)
        mixed_m4a = _mix_audio(voice_wav, bgm_wav, work_dir / "mixed.m4a", total_duration, DEFAULT_BGM_VOLUME)

        cfg_payload = {
            "duration": total_duration,
            "total_scenes_str": f"{len(scenes):02d}",
            "show_subtitles": show_subtitles,
            "scenes": scenes,
            "captions": captions,
        }
        grain_uri = _make_grain_data_uri(256, seed=101)
        masthead_right = f"{storyboard.date_dot} · {_day_of_year_vol(storyboard.report_date)}"
        video_html = work_dir / "video.html"
        video_html.write_text(
            EDITORIAL_VIDEO_HTML.replace("__MASTHEAD_RIGHT__", html_lib.escape(masthead_right))
            .replace("__CONFIG_JSON__", json.dumps(cfg_payload, ensure_ascii=False))
            .replace("__PHOTOS_JSON__", json.dumps(photos_uri))
            .replace("__GRAIN_URI__", grain_uri),
            encoding="utf-8",
        )

        total_frames = int(math.ceil(total_duration * FPS))
        chunk = (total_frames + render_workers - 1) // render_workers
        tasks = [
            (w, w * chunk, min(total_frames, (w + 1) * chunk), str(video_html), str(frames_dir), FPS, chrome_path)
            for w in range(render_workers)
            if w * chunk < total_frames
        ]
        logger.info(
            "Rendering %d Warm Print Editorial frames (%.1fs @ %dfps) across %d workers...",
            total_frames,
            total_duration,
            FPS,
            len(tasks),
        )
        if len(tasks) == 1:
            _render_frame_chunk(tasks[0])
        else:
            procs: list[subprocess.Popen[bytes]] = []
            for wid, f_start, f_end, html_p, f_dir, fps_val, c_path in tasks:
                worker_cmd = [
                    sys.executable,
                    "-m",
                    "src.video_generator",
                    "--render-chunk",
                    str(wid),
                    str(f_start),
                    str(f_end),
                    html_p,
                    f_dir,
                    str(fps_val),
                    c_path or "",
                ]
                procs.append(subprocess.Popen(worker_cmd, cwd=str(ROOT_DIR)))
            failed = [p.wait() for p in procs]
            if any(rc != 0 for rc in failed):
                raise RuntimeError(f"Frame rendering worker failed with exit codes: {failed}")

        logger.info("Encoding final H.264 MP4 (%s)...", output_mp4.name)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-framerate",
                str(FPS),
                "-i",
                str(frames_dir / "f_%05d.jpg"),
                "-i",
                str(mixed_m4a),
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "copy",
                "-shortest",
                "-movflags",
                "+faststart",
                str(output_mp4),
            ],
            check=True,
        )

    size_mb = output_mp4.stat().st_size / (1024 * 1024)
    logger.info("Rendered Warm Print Editorial daily video: %s (%.2f MB, %.1fs)", output_mp4, size_mb, total_duration)
    return output_mp4


if __name__ == "__main__":
    if len(sys.argv) >= 9 and sys.argv[1] == "--render-chunk":
        _render_frame_chunk(
            (
                int(sys.argv[2]),
                int(sys.argv[3]),
                int(sys.argv[4]),
                sys.argv[5],
                sys.argv[6],
                int(sys.argv[7]),
                sys.argv[8] or None,
            )
        )

