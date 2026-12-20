"""Render a 9:16 vertical HD daily news briefing MP4 with:
- Microsoft Neural Chinese TTS voiceover (edge-tts)
- Millisecond-synced broadcast subtitles (.ass via ffmpeg libass)
- Studio SoundFont Rhodes + Grand Piano + Bass + Soft Groove BGM (FluidSynth)
  with sidechain auto-ducking under the narrator voice
- 9:16 editorial artwork + Ken Burns motion + frosted Chinese typography cards
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .config import ROOT_DIR
from .storyboard import StorySlide, VideoStoryboard

logger = logging.getLogger(__name__)

W, H = 1080, 1920
FPS = 30
XFADE = 0.45

DEFAULT_VOICE = os.environ.get("TTS_VOICE", "zh-CN-YunxiNeural").strip() or "zh-CN-YunxiNeural"
DEFAULT_VOICE_RATE = os.environ.get("TTS_RATE", "+8%").strip() or "+8%"

ASSETS_BG_DIR = ROOT_DIR / "assets" / "backgrounds"

_FONT_BOLD_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
]
_FONT_REG_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
]
_SOUNDFONT_CANDIDATES = [
    "/usr/share/sounds/sf2/FluidR3_GM.sf2",
    "/usr/share/sounds/sf2/default-GM.sf2",
    "/usr/share/sounds/sf2/TimGM6mb.sf2",
]


def _find_first_existing(candidates: list[str]) -> str | None:
    for path in candidates:
        if Path(path).exists():
            return path
    return None


def _find_edge_tts() -> str | None:
    found = shutil.which("edge-tts")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / "edge-tts"
    if local_bin.exists():
        return str(local_bin)
    return None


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


# ---------------------------------------------------------------------------
# Pure-Python Standard MIDI File composer -> FluidSynth studio SoundFont BGM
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
    """Compose a modern chill-tech Rhodes + Grand Piano + Bass + Soft Groove MIDI track."""
    tpq = 480
    bpm = 96
    us_per_beat = int(60_000_000 / bpm)
    total_beats = int(duration_sec * bpm / 60.0) + 12

    events: list[tuple[int, bytes]] = [
        (0, b"\xff\x51\x03" + us_per_beat.to_bytes(3, "big"))
    ]

    for ch, prog, vol, pan in [
        (0, 4, 108, 56),   # Electric Piano 1 (Rhodes)
        (1, 0, 86, 76),    # Acoustic Grand Piano
        (2, 33, 98, 64),   # Electric Bass (finger)
        (3, 89, 52, 64),   # Warm Pad
    ]:
        events.append((0, bytes([0xC0 | ch, prog])))
        events.append((0, bytes([0xB0 | ch, 7, vol])))
        events.append((0, bytes([0xB0 | ch, 10, pan])))
        events.append((0, bytes([0xB0 | ch, 91, 58])))
    events.append((0, bytes([0xB0 | 9, 7, 74])))
    events.append((0, bytes([0xB0 | 9, 91, 28])))

    def add_note(ch: int, pitch: int, start_beat: float, dur_beats: float, vel: int) -> None:
        t0 = int(round(start_beat * tpq))
        t1 = int(round((start_beat + dur_beats) * tpq))
        events.append((t0, bytes([0x90 | ch, pitch, max(1, min(127, vel))])))
        events.append((t1, bytes([0x80 | ch, pitch, 0])))

    progression = [
        (41, [53, 57, 60, 64, 67], [(0.5, 76, 0.9), (2.0, 72, 1.2), (3.5, 74, 0.5)]),  # Fmaj9
        (43, [55, 59, 62, 64, 69], [(0.5, 76, 1.0), (2.5, 79, 1.0)]),                   # G6
        (40, [52, 55, 59, 62, 67], [(0.5, 74, 0.9), (2.0, 71, 1.2), (3.5, 72, 0.5)]),  # Em7
        (45, [57, 60, 64, 67, 71], [(0.5, 72, 1.2), (2.5, 76, 1.2)]),                   # Am9
    ]

    n_bars = (total_beats // 4) + 1
    for bar in range(n_bars):
        b0 = bar * 4.0
        bass, chord, melody = progression[bar % len(progression)]

        for idx, note in enumerate(chord):
            add_note(0, note, b0 + idx * 0.04, 2.2, 58 - idx * 2)
        for idx, note in enumerate(chord[1:]):
            add_note(0, note, b0 + 2.5 + idx * 0.03, 1.35, 48 - idx * 2)

        for note in chord[:3]:
            add_note(3, note, b0, 3.9, 34)

        add_note(2, bass, b0 + 0.0, 1.75, 68)
        add_note(2, bass, b0 + 2.0, 0.85, 58)
        add_note(2, bass + 7, b0 + 3.0, 0.85, 52)

        if bar >= 1:
            for offset, pitch, dur in melody:
                add_note(1, pitch, b0 + offset, dur, 52)

        add_note(9, 36, b0 + 0.0, 0.25, 56)
        add_note(9, 36, b0 + 2.5, 0.25, 46)
        add_note(9, 37, b0 + 1.0, 0.20, 42)
        add_note(9, 37, b0 + 3.0, 0.20, 44)
        for eighth in range(8):
            vel = 36 if eighth % 2 == 0 else 24
            add_note(9, 42, b0 + eighth * 0.5, 0.15, vel)

    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, tpq)
    out_midi.write_bytes(header + _encode_midi_track(events))
    return out_midi


def _render_bgm_wav(work_dir: Path, duration_sec: float) -> Path | None:
    fluidsynth = shutil.which("fluidsynth")
    sf2 = _find_first_existing(_SOUNDFONT_CANDIDATES)
    if not fluidsynth or not sf2:
        logger.warning("FluidSynth or GM SoundFont not available; video will use narration only.")
        return None
    midi_path = compose_studio_bgm_midi(work_dir / "bgm.mid", duration_sec=duration_sec + 2.0)
    out_wav = work_dir / "bgm_studio.wav"
    subprocess.run(
        [
            fluidsynth,
            "-ni",
            "-g",
            "0.68",
            "-r",
            "44100",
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


def _probe_duration(media_path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(media_path),
        ]
    )
    return float(json.loads(out)["format"]["duration"])


def _build_voice_track(
    scene_scripts: list[list[str]],
    work_dir: Path,
    edge_tts_bin: str,
) -> tuple[Path, list[float], list[tuple[float, float, str]], float]:
    line_gap = 0.20
    scene_lead = 0.35
    scene_tail = 0.55

    scene_clips: list[list[tuple[Path, float, str]]] = []
    idx = 0
    for lines in scene_scripts:
        items: list[tuple[Path, float, str]] = []
        for text in lines:
            idx += 1
            mp3 = work_dir / f"tts_{idx:02d}.mp3"
            subprocess.run(
                [
                    edge_tts_bin,
                    "--voice",
                    DEFAULT_VOICE,
                    f"--rate={DEFAULT_VOICE_RATE}",
                    "--text",
                    text,
                    "--write-media",
                    str(mp3),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            dur = _probe_duration(mp3)
            items.append((mp3, dur, text))
        scene_clips.append(items)

    scene_durations: list[float] = []
    placed_clips: list[tuple[Path, float]] = []
    cues: list[tuple[float, float, str]] = []

    scene_start = 0.0
    for s_idx, items in enumerate(scene_clips):
        cursor = scene_start + (scene_lead if s_idx == 0 else (XFADE + 0.15))
        for j, (mp3, dur, text) in enumerate(items):
            placed_clips.append((mp3, cursor))
            cues.append((cursor, cursor + dur, text))
            cursor += dur + (line_gap if j < len(items) - 1 else 0.0)
        end_of_scene = cursor + (scene_tail if s_idx < len(scene_clips) - 1 else 0.90)
        s_dur = max(4.0, round(end_of_scene - scene_start, 2))
        scene_durations.append(s_dur)
        scene_start = scene_start + s_dur - XFADE

    total_duration = round(sum(scene_durations) - XFADE * (len(scene_durations) - 1), 2)

    out_wav = work_dir / "voice_master.wav"
    cmd = ["ffmpeg", "-y"]
    for mp3, _ in placed_clips:
        cmd.extend(["-i", str(mp3)])

    fc_parts: list[str] = []
    mix_labels: list[str] = []
    for i, (_, start_sec) in enumerate(placed_clips):
        delay_ms = int(round(start_sec * 1000))
        fc_parts.append(
            f"[{i}:a]aresample=44100,aformat=channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms}[a{i}]"
        )
        mix_labels.append(f"[a{i}]")

    fc_parts.append(
        f"{''.join(mix_labels)}amix=inputs={len(placed_clips)}:duration=longest:normalize=0,"
        f"highpass=f=85,equalizer=f=3200:width_type=o:width=1.4:g=2.2,"
        f"alimiter=limit=0.92,apad=whole_dur={total_duration:.2f}[vout]"
    )
    cmd.extend(
        [
            "-filter_complex",
            ";".join(fc_parts),
            "-map",
            "[vout]",
            "-t",
            f"{total_duration:.2f}",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(out_wav),
        ]
    )
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out_wav, scene_durations, cues, total_duration


def _load_pil_font(path: str, size: int) -> Any:
    from PIL import ImageFont

    try:
        return ImageFont.truetype(path, size=size, index=2)
    except Exception:  # noqa: BLE001
        return ImageFont.truetype(path, size=size)


def _draw_gradient_scrim(
    top_alpha: int = 135,
    mid_y: float = 0.29,
    bottom_alpha: int = 245,
) -> Any:
    from PIL import Image

    strip = Image.new("RGBA", (1, H), (0, 0, 0, 0))
    px = strip.load()
    r, g, b = 7, 11, 20
    top_end = int(H * 0.15)
    mid_px = int(H * mid_y)
    bot_full = int(H * 0.68)

    for y in range(H):
        if y < top_end:
            t = 1.0 - y / max(top_end, 1)
            a = int(top_alpha * (t**1.4))
        elif y < mid_px:
            a = 0
        elif y < bot_full:
            t = (y - mid_px) / max(bot_full - mid_px, 1)
            s = t * t * (3 - 2 * t)
            a = int(bottom_alpha * s)
        else:
            a = bottom_alpha
        px[0, y] = (r, g, b, a)
    return strip.resize((W, H), Image.Resampling.NEAREST)


def _draw_header(
    draw: Any,
    slide_idx: int,
    total_slides: int,
    accent: tuple[int, int, int],
    date_dot: str,
    font_bold: str,
    font_reg: str,
) -> None:
    pad_x = 56
    gap = 14
    bar_y = 66
    bar_h = 7
    seg_w = (W - 2 * pad_x - gap * (total_slides - 1)) // total_slides
    for i in range(total_slides):
        x0 = pad_x + i * (seg_w + gap)
        x1 = x0 + seg_w
        if i < slide_idx:
            color = (*accent, 235)
        elif i == slide_idx:
            color = (255, 255, 255, 240)
        else:
            color = (255, 255, 255, 65)
        draw.rounded_rectangle([x0, bar_y, x1, bar_y + bar_h], radius=4, fill=color)

    f_badge = _load_pil_font(font_bold, 30)
    f_date = _load_pil_font(font_reg, 28)
    dot_x, dot_y = pad_x + 12, 126
    draw.ellipse([dot_x - 8, dot_y - 8, dot_x + 8, dot_y + 8], fill=(*accent, 255))
    draw.text((pad_x + 32, 106), "每日科技简报", font=f_badge, fill=(248, 250, 252, 245))

    db = draw.textbbox((0, 0), date_dot, font=f_date)
    draw.text((W - pad_x - (db[2] - db[0]), 108), date_dot, font=f_date, fill=(203, 213, 225, 220))


def _draw_footer(draw: Any, text: str, font_reg: str) -> None:
    f_foot = _load_pil_font(font_reg, 25)
    draw.line([(64, H - 108), (W - 64, H - 108)], fill=(255, 255, 255, 40), width=2)
    draw.text((64, H - 84), text, font=f_foot, fill=(148, 163, 184, 210))


def _render_cover_overlay(
    storyboard: VideoStoryboard,
    out_path: Path,
    font_bold: str,
    font_reg: str,
) -> None:
    from PIL import ImageDraw

    img = _draw_gradient_scrim(top_alpha=150, mid_y=0.28, bottom_alpha=244)
    draw = ImageDraw.Draw(img)
    accent = (34, 211, 238)
    emerald = (118, 185, 0)

    _draw_header(draw, 0, 5, accent, storyboard.date_dot, font_bold, font_reg)

    f_pill = _load_pil_font(font_bold, 32)
    pill_text = "AI 主播速览 · 每日必看"
    pb = draw.textbbox((0, 0), pill_text, font=f_pill)
    pw = pb[2] - pb[0] + 48
    ph = pb[3] - pb[1] + 24
    px0, py0 = 64, 860
    draw.rounded_rectangle(
        [px0, py0, px0 + pw, py0 + ph],
        radius=ph // 2,
        fill=(15, 23, 42, 215),
        outline=(*accent, 220),
        width=2,
    )
    draw.text((px0 + 24, py0 + 10), pill_text, font=f_pill, fill=(*accent, 255))

    f_h1 = _load_pil_font(font_bold, 88)
    f_sub = _load_pil_font(font_reg, 40)
    draw.text((64, 955), "马斯克 & 黄仁勋", font=f_h1, fill=(255, 255, 255, 255))
    draw.text((64, 1068), "每日动态简报", font=f_h1, fill=(255, 255, 255, 255))

    draw.rounded_rectangle([64, 1192, 240, 1204], radius=6, fill=(*emerald, 255))
    draw.rounded_rectangle([252, 1192, 340, 1204], radius=6, fill=(*accent, 255))
    draw.text((64, 1240), "SpaceX · Tesla · xAI · NVIDIA", font=f_sub, fill=(203, 213, 225, 235))

    tag_colors = [emerald, (56, 189, 248), (250, 204, 21)]
    f_tag = _load_pil_font(font_bold, 30)
    tx, ty = 64, 1340
    for idx, label in enumerate(storyboard.cover_tags[:3]):
        col = tag_colors[idx % len(tag_colors)]
        tb = draw.textbbox((0, 0), label, font=f_tag)
        tw = tb[2] - tb[0] + 40
        th = 66
        if tx + tw > W - 56:
            break
        draw.rounded_rectangle(
            [tx, ty, tx + tw, ty + th],
            radius=16,
            fill=(15, 23, 42, 215),
            outline=(*col, 200),
            width=2,
        )
        draw.text((tx + 20, ty + 14), label, font=f_tag, fill=(248, 250, 252, 250))
        tx += tw + 18

    _draw_footer(
        draw,
        f"{storyboard.report_date}  ·  自动抓取精选 {storyboard.total_raw_hint} 条核心资讯",
        font_reg,
    )
    img.save(out_path)


def _render_story_overlay(
    slide: StorySlide,
    slide_idx: int,
    date_dot: str,
    out_path: Path,
    font_bold: str,
    font_reg: str,
) -> None:
    from PIL import ImageDraw

    img = _draw_gradient_scrim(top_alpha=140, mid_y=0.29, bottom_alpha=245)
    draw = ImageDraw.Draw(img)
    accent = slide.accent_rgb

    _draw_header(draw, slide_idx, 5, accent, date_dot, font_bold, font_reg)

    card_x0, card_y0, card_x1, card_y1 = 48, 755, W - 48, 1555
    draw.rounded_rectangle(
        [card_x0, card_y0, card_x1, card_y1],
        radius=36,
        fill=(11, 18, 32, 214),
        outline=(255, 255, 255, 38),
        width=2,
    )
    draw.rounded_rectangle(
        [card_x0 + 36, card_y0 + 44, card_x0 + 48, card_y0 + 96],
        radius=6,
        fill=(*accent, 255),
    )

    f_badge = _load_pil_font(font_bold, 33)
    draw.text((card_x0 + 68, card_y0 + 48), slide.badge, font=f_badge, fill=(*accent, 255))

    f_title = _load_pil_font(font_bold, 60)
    y = card_y0 + 122
    for tline in slide.title_lines[:2]:
        draw.text((card_x0 + 38, y), tline, font=f_title, fill=(255, 255, 255, 255))
        y += 80

    y += 10
    draw.line([(card_x0 + 38, y), (card_x1 - 38, y)], fill=(255, 255, 255, 36), width=2)
    y += 28

    f_body = _load_pil_font(font_reg, 36)
    wrapped = wrap_cjk_text(draw, slide.body, f_body, max_width=(card_x1 - card_x0 - 76))
    for line in wrapped[:5]:
        draw.text((card_x0 + 38, y), line, font=f_body, fill=(226, 232, 240, 245))
        y += 54

    if slide.metrics:
        pill_y1 = card_y1 - 36
        pill_y0 = pill_y1 - 118
        gap = 20
        inner_w = (card_x1 - card_x0 - 76) - gap * (len(slide.metrics) - 1)
        box_w = inner_w // len(slide.metrics)
        f_k = _load_pil_font(font_reg, 25)
        f_v = _load_pil_font(font_bold, 32)
        for idx, (k_label, v_label) in enumerate(slide.metrics[:2]):
            bx0 = card_x0 + 38 + idx * (box_w + gap)
            bx1 = bx0 + box_w
            draw.rounded_rectangle(
                [bx0, pill_y0, bx1, pill_y1],
                radius=20,
                fill=(20, 30, 52, 220),
                outline=(*accent, 110),
                width=2,
            )
            draw.text((bx0 + 24, pill_y0 + 18), k_label, font=f_k, fill=(148, 163, 184, 230))
            draw.text((bx0 + 24, pill_y0 + 56), v_label, font=f_v, fill=(255, 255, 255, 255))

    _draw_footer(draw, slide.footer, font_reg)
    img.save(out_path)


def _render_outro_overlay(
    storyboard: VideoStoryboard,
    out_path: Path,
    font_bold: str,
    font_reg: str,
) -> None:
    from PIL import ImageDraw

    img = _draw_gradient_scrim(top_alpha=180, mid_y=0.12, bottom_alpha=245)
    draw = ImageDraw.Draw(img)
    accent = (118, 185, 0)
    cyan = (34, 211, 238)

    _draw_header(draw, 4, 5, accent, storyboard.date_dot, font_bold, font_reg)

    card_x0, card_y0, card_x1, card_y1 = 54, 410, W - 54, 1445
    draw.rounded_rectangle(
        [card_x0, card_y0, card_x1, card_y1],
        radius=40,
        fill=(10, 17, 30, 224),
        outline=(*cyan, 120),
        width=2,
    )

    f_tag = _load_pil_font(font_bold, 35)
    draw.text((card_x0 + 48, card_y0 + 52), "关联观察 · 每日洞见", font=f_tag, fill=(*cyan, 255))

    f_h = _load_pil_font(font_bold, 64)
    draw.text((card_x0 + 48, card_y0 + 128), storyboard.outro_headline, font=f_h, fill=(255, 255, 255, 255))

    draw.rounded_rectangle(
        [card_x0 + 48, card_y0 + 226, card_x0 + 220, card_y0 + 236],
        radius=5,
        fill=(*accent, 255),
    )

    f_quote = _load_pil_font(font_reg, 38)
    wrapped = wrap_cjk_text(draw, storyboard.outro_quote, f_quote, max_width=(card_x1 - card_x0 - 96))
    y = card_y0 + 280
    for line in wrapped[:11]:
        if line == "":
            y += 20
        else:
            draw.text((card_x0 + 48, y), line, font=f_quote, fill=(226, 232, 240, 248))
            y += 56

    f_cta = _load_pil_font(font_bold, 30)
    cta = "每天 21:38 自动推送 · GitHub + Gmail + Drive"
    cb = draw.textbbox((0, 0), cta, font=f_cta)
    draw.text(((W - (cb[2] - cb[0])) // 2, 1488), cta, font=f_cta, fill=(148, 163, 184, 235))

    _draw_footer(draw, "Musk & Jensen Daily News  ·  Powered by Gemini AI", font_reg)
    img.save(out_path)


def _resolve_background(theme: str, work_dir: Path) -> Path:
    bg_map = {
        "orbital": ASSETS_BG_DIR / "orbital.jpg",
        "robotics": ASSETS_BG_DIR / "robotics.jpg",
        "datacenter": ASSETS_BG_DIR / "datacenter.jpg",
    }
    chosen = bg_map.get(theme, ASSETS_BG_DIR / "orbital.jpg")
    if chosen.exists():
        return chosen

    # Safe procedural fallback background if assets are absent
    from PIL import Image

    fallback = work_dir / f"fallback_{theme}.jpg"
    if not fallback.exists():
        Image.new("RGB", (W, H), (10, 18, 34)).save(fallback, quality=92)
    return fallback


def _make_outro_background(work_dir: Path) -> Path:
    from PIL import Image, ImageFilter

    out_path = work_dir / "bg_outro.jpg"
    bg1 = _resolve_background("orbital", work_dir)
    bg2 = _resolve_background("datacenter", work_dir)
    img1 = Image.open(bg1).convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    img2 = Image.open(bg2).convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    blended = Image.blend(img1, img2, alpha=0.45).filter(ImageFilter.GaussianBlur(radius=14))
    dark = Image.new("RGB", (W, H), (5, 9, 18))
    Image.blend(blended, dark, alpha=0.42).save(out_path, quality=95)
    return out_path


def _build_scene_clip(
    bg_path: Path,
    overlay_path: Path,
    out_mp4: Path,
    duration: float,
    zoom_dir: str = "in",
) -> None:
    frames = int(round(duration * FPS))
    if zoom_dir == "in":
        z_expr = f"1+0.07*on/{frames}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    else:
        z_expr = f"1.07-0.07*on/{frames}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = f"ih/2-(ih/zoom/2)-12*on/{frames}"

    filter_complex = (
        f"[0:v]scale=1440:2560:force_original_aspect_ratio=increase,"
        f"crop=1440:2560,"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s={W}x{H}:fps={FPS},"
        f"setsar=1[bg];"
        f"[1:v]format=rgba,fade=t=in:st=0.05:d=0.40:alpha=1[ov];"
        f"[bg][ov]overlay=x=0:y='if(lt(t,0.40), 34*(1-t/0.40)*(1-t/0.40), 0)':shortest=1,format=yuv420p[v]"
    )

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(bg_path),
            "-loop",
            "1",
            "-t",
            f"{duration:.2f}",
            "-i",
            str(overlay_path),
            "-filter_complex",
            filter_complex,
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "19",
            "-r",
            str(FPS),
            "-t",
            f"{duration:.2f}",
            str(out_mp4),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def render_cover_poster(storyboard: VideoStoryboard, output_jpg: Path) -> Path:
    """Render a high-CTR 1080x1920 vertical cover poster for WeChat Channels & YouTube Shorts.

    Places all primary title typography inside the central 6:7 / 3:4 safe zone (y=520..1400)
    so it displays cleanly without clipping in WeChat Channels profile grids and feeds.
    """
    from PIL import Image, ImageDraw

    font_bold = _find_first_existing(_FONT_BOLD_CANDIDATES)
    font_reg = _find_first_existing(_FONT_REG_CANDIDATES)
    if not font_bold or not font_reg:
        raise RuntimeError("Noto Sans CJK fonts not found. Install 'fonts-noto-cjk'.")

    output_jpg.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="daily_cover_") as tmp_str:
        bg_path = _resolve_background(
            storyboard.stories[0].theme if storyboard.stories else "orbital",
            Path(tmp_str),
        )
        base = Image.open(bg_path).convert("RGB").resize((W, H), Image.Resampling.LANCZOS).convert("RGBA")

    # Dark atmospheric vignette strongest around center-bottom for maximum headline punch
    scrim = _draw_gradient_scrim(top_alpha=170, mid_y=0.16, bottom_alpha=235)
    canvas = Image.alpha_composite(base, scrim)
    draw = ImageDraw.Draw(canvas)

    emerald = (118, 185, 0)
    cyan = (34, 211, 238)
    gold = (250, 204, 21)

    pub = storyboard.publish_copy
    headline = (pub.wechat_title if pub else "马斯克 & 黄仁勋动态").strip()
    subtitle = (pub.wechat_cover_subtitle if pub else f"{storyboard.date_dot} · 每日科技速览").strip()

    # Centered editorial safe-zone card (y=560..1380 -> safely inside 6:7 crop [330..1590])
    card_x0, card_y0, card_x1, card_y1 = 56, 560, W - 56, 1380
    draw.rounded_rectangle(
        [card_x0, card_y0, card_x1, card_y1],
        radius=42,
        fill=(9, 15, 28, 205),
        outline=(*cyan, 150),
        width=3,
    )

    # Top date + brand pill inside safe zone
    f_pill = _load_pil_font(font_bold, 34)
    pill_txt = f"每日科技简报 · {storyboard.date_dot}"
    pb = draw.textbbox((0, 0), pill_txt, font=f_pill)
    pw = pb[2] - pb[0] + 52
    ph = 66
    px0 = (W - pw) // 2
    py0 = card_y0 + 54
    draw.rounded_rectangle(
        [px0, py0, px0 + pw, py0 + ph],
        radius=ph // 2,
        fill=(18, 30, 52, 235),
        outline=(*emerald, 220),
        width=2,
    )
    draw.text((px0 + 26, py0 + 12), pill_txt, font=f_pill, fill=(248, 250, 252, 255))

    # Huge punchy cover headline (auto-wrapped to 2 centered lines)
    f_big = _load_pil_font(font_bold, 92)
    h_lines = wrap_cjk_text(draw, headline, f_big, max_width=(card_x1 - card_x0 - 88))[:2]
    y = py0 + 116
    for idx, line in enumerate(h_lines):
        lb = draw.textbbox((0, 0), line, font=f_big)
        lw = lb[2] - lb[0]
        color = (255, 255, 255, 255) if idx == 0 else (*gold, 255)
        draw.text(((W - lw) // 2, y), line, font=f_big, fill=color)
        y += 116

    # Accent bar
    bar_w = 220
    draw.rounded_rectangle(
        [(W - bar_w) // 2, y + 18, (W + bar_w) // 2, y + 30],
        radius=6,
        fill=(*emerald, 255),
    )

    # Subtitle
    f_sub = _load_pil_font(font_reg, 40)
    sb = draw.textbbox((0, 0), subtitle, font=f_sub)
    sw = sb[2] - sb[0]
    draw.text(((W - sw) // 2, y + 64), subtitle, font=f_sub, fill=(226, 232, 240, 245))

    # 3 Highlight Tags centered near bottom of safe zone
    tag_colors = [emerald, (56, 189, 248), gold]
    f_tag = _load_pil_font(font_bold, 30)
    tag_items: list[tuple[str, int, tuple[int, int, int]]] = []
    for i, label in enumerate(storyboard.cover_tags[:3]):
        tb = draw.textbbox((0, 0), label, font=f_tag)
        tag_items.append((label, tb[2] - tb[0] + 40, tag_colors[i % len(tag_colors)]))
    total_tw = sum(w for _, w, _ in tag_items) + 18 * max(0, len(tag_items) - 1)
    tx = max(card_x0 + 30, (W - total_tw) // 2)
    ty = card_y1 - 122
    for label, tw, col in tag_items:
        if tx + tw > card_x1 - 24:
            break
        draw.rounded_rectangle(
            [tx, ty, tx + tw, ty + 64],
            radius=16,
            fill=(15, 23, 42, 230),
            outline=(*col, 210),
            width=2,
        )
        draw.text((tx + 20, ty + 14), label, font=f_tag, fill=(248, 250, 252, 255))
        tx += tw + 18

    canvas.convert("RGB").save(output_jpg, quality=94)
    logger.info("Rendered 9:16 cover poster: %s", output_jpg)
    return output_jpg


def _should_burn_subtitles(explicit: bool | None = None) -> bool:
    """Whether to hardcode bottom ASS subtitles into the rendered MP4.

    Defaults to False so WeChat Channels / YouTube auto-captions do not stack on top
    of a duplicate burned-in subtitle track. Set BURN_SUBTITLES=true to re-enable.
    """
    if explicit is not None:
        return explicit
    return os.environ.get("BURN_SUBTITLES", "").strip().lower() in {"1", "true", "yes", "on"}


def render_daily_video(
    storyboard: VideoStoryboard,
    output_mp4: Path,
    burn_subtitles: bool | None = None,
) -> Path:
    """Render the complete 9:16 voiced daily briefing video to output_mp4."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg / ffprobe not installed.")
    edge_tts_bin = _find_edge_tts()
    if not edge_tts_bin:
        raise RuntimeError("edge-tts CLI not found. Install via 'pip install edge-tts'.")

    font_bold = _find_first_existing(_FONT_BOLD_CANDIDATES)
    font_reg = _find_first_existing(_FONT_REG_CANDIDATES)
    if not font_bold or not font_reg:
        raise RuntimeError("Noto Sans CJK fonts not found. Install 'fonts-noto-cjk'.")

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    enable_burned_subs = _should_burn_subtitles(burn_subtitles)

    with tempfile.TemporaryDirectory(prefix="daily_video_") as tmp_str:
        work_dir = Path(tmp_str)

        scene_scripts = [
            storyboard.cover_narration,
            *[s.narration_lines for s in storyboard.stories[:3]],
            storyboard.outro_narration,
        ]

        if enable_burned_subs:
            logger.info("Synthesizing Neural Chinese TTS (%s) & synced subtitles...", DEFAULT_VOICE)
        else:
            logger.info("Synthesizing Neural Chinese TTS (%s) (burned-in subtitles disabled)...", DEFAULT_VOICE)
        voice_wav, scene_durations, cues, total_duration = _build_voice_track(
            scene_scripts, work_dir, edge_tts_bin
        )
        ass_path = work_dir / "subtitles.ass"
        if enable_burned_subs:
            write_ass_subtitles(cues, ass_path)

        logger.info("Rendering Studio SoundFont BGM (%.1fs)...", total_duration)
        bgm_wav = _render_bgm_wav(work_dir, total_duration)

        logger.info("Rendering 1080x1920 editorial overlays and Ken Burns clips...")
        outro_bg = _make_outro_background(work_dir)
        overlays: list[Path] = []

        ov1 = work_dir / "ov1.png"
        _render_cover_overlay(storyboard, ov1, font_bold, font_reg)
        overlays.append(ov1)

        for idx, slide in enumerate(storyboard.stories[:3], start=1):
            ov = work_dir / f"ov{idx + 1}.png"
            _render_story_overlay(slide, idx, storyboard.date_dot, ov, font_bold, font_reg)
            overlays.append(ov)

        ov5 = work_dir / "ov5.png"
        _render_outro_overlay(storyboard, ov5, font_bold, font_reg)
        overlays.append(ov5)

        bgs = [
            _resolve_background(storyboard.stories[0].theme, work_dir),
            *[_resolve_background(s.theme, work_dir) for s in storyboard.stories[:3]],
            outro_bg,
        ]
        zdirs = ["in", "out", "in", "out", "in"]

        clip_paths: list[Path] = []
        for idx in range(5):
            cp = work_dir / f"scene_{idx + 1}.mp4"
            _build_scene_clip(bgs[idx], overlays[idx], cp, duration=scene_durations[idx], zoom_dir=zdirs[idx])
            clip_paths.append(cp)

        offsets: list[float] = []
        acc = scene_durations[0] - XFADE
        offsets.append(acc)
        for dur in scene_durations[1:-1]:
            acc += dur - XFADE
            offsets.append(acc)

        final_v_chain = f"[v3][4:v]xfade=transition=fade:duration={XFADE}:offset={offsets[3]:.2f},"
        if enable_burned_subs:
            ass_escaped = str(ass_path).replace("\\", "/").replace(":", "\\:")
            final_v_chain += f"ass='{ass_escaped}',"
        final_v_chain += f"fade=t=out:st={total_duration - 0.7:.2f}:d=0.7,format=yuv420p[vout]"

        fc_parts = [
            f"[0:v][1:v]xfade=transition=fade:duration={XFADE}:offset={offsets[0]:.2f}[v1]",
            f"[v1][2:v]xfade=transition=fade:duration={XFADE}:offset={offsets[1]:.2f}[v2]",
            f"[v2][3:v]xfade=transition=fade:duration={XFADE}:offset={offsets[2]:.2f}[v3]",
            final_v_chain,
        ]

        cmd = ["ffmpeg", "-y"]
        for cp in clip_paths:
            cmd.extend(["-i", str(cp)])
        cmd.extend(["-i", str(voice_wav)])

        if bgm_wav is not None:
            cmd.extend(["-i", str(bgm_wav)])
            fc_parts.extend(
                [
                    "[5:a]asplit=2[voice_mix][voice_sc]",
                    f"[6:a]atrim=0:{total_duration:.2f},asetpts=PTS-STARTPTS,"
                    f"lowpass=f=5400,volume=0.22,"
                    f"afade=t=in:st=0:d=0.8,afade=t=out:st={total_duration - 2.0:.2f}:d=2.0[bgm_pre]",
                    "[bgm_pre][voice_sc]sidechaincompress=threshold=0.025:ratio=4.5:attack=30:release=320[bgm_ducked]",
                    "[voice_mix]volume=1.35[voice_loud]",
                    "[voice_loud][bgm_ducked]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]",
                ]
            )
            audio_map = "[aout]"
        else:
            fc_parts.append("[5:a]volume=1.35,alimiter=limit=0.95[aout]")
            audio_map = "[aout]"

        cmd.extend(
            [
                "-filter_complex",
                ";".join(fc_parts),
                "-map",
                "[vout]",
                "-map",
                audio_map,
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "21",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                "-t",
                f"{total_duration:.2f}",
                str(output_mp4),
            ]
        )
        logger.info("Compositing final vertical MP4 (%s)...", output_mp4.name)
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    size_mb = output_mp4.stat().st_size / (1024 * 1024)
    logger.info("Rendered daily video: %s (%.2f MB, %.1fs)", output_mp4, size_mb, total_duration)
    return output_mp4
