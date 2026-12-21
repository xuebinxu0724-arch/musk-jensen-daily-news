#!/usr/bin/env python3
"""Reusable Editorial Documentary (Economist / BBC style) 9:16 vertical video builder for 《社会热点新闻》.

Features:
- Full-bleed AI documentary photography with smooth 30fps Ken Burns camera motion and cross-dissolves.
- Authentic editorial typography (Noto Serif CJK SC + Noto Sans CJK SC) and lower-third fact cards.
- Clean FluidSynth orchestral Grand Piano + Strings + Cello score (zero noisy FM artifacts) with
  broadcast-grade sidechain ducking and loudness limiting.
- Pluggable voice synthesis via `scripts/voice_tts.py`:
    * `auto`: uses Fish Audio / MiniMax cloud voice clone if configured, otherwise Edge TTS fallback.
- Always writes clean `_voice_swap/` sidecar assets (`manifest.json`, `timeline.json`, `bgm.m4a`)
  alongside the MP4 and cover PNG so the user's MacBook Pro M5 automatically swaps Edge-TTS narration
  into their locally cloned voice at $0 cost (and automatically skips if already cloud-cloned).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import html as html_lib
import json
import math
import multiprocessing as mp
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from voice_tts import SAMPLE_RATE, TTSConfig, is_cloned_voice_provider, synthesize_line_async  # noqa: E402

FLUIDSYNTH_SF2 = "/usr/share/sounds/sf2/FluidR3_GM.sf2"
CHROME_CANDIDATES = (
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)

VIDEO_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=1080, height=1920, initial-scale=1.0">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 1080px; height: 1920px; overflow: hidden;
    background: #0a0c10;
    font-family: "Noto Sans CJK SC", "PingFang SC", "WenQuanYi Zen Hei", sans-serif;
    color: #f8f7f4;
    -webkit-font-smoothing: antialiased;
  }
  #stage { position: relative; width: 1080px; height: 1920px; overflow: hidden; background: #0a0c10; }
  .photo-layer {
    position: absolute; inset: 0; width: 1080px; height: 1920px;
    background-size: cover; background-position: center center;
    will-change: transform, opacity;
  }
  .scrim-top {
    position: absolute; top: 0; left: 0; right: 0; height: 420px; z-index: 10; pointer-events: none;
    background: linear-gradient(180deg, rgba(8,10,14,0.82) 0%, rgba(8,10,14,0.36) 58%, rgba(8,10,14,0) 100%);
  }
  .scrim-bottom {
    position: absolute; bottom: 0; left: 0; right: 0; height: 980px; z-index: 10; pointer-events: none;
    background: linear-gradient(0deg, rgba(7,9,13,0.96) 0%, rgba(7,9,13,0.84) 44%, rgba(7,9,13,0.46) 76%, rgba(7,9,13,0) 100%);
  }
  .film-frame {
    position: absolute; inset: 22px; z-index: 12; pointer-events: none;
    border: 1px solid rgba(255,255,255,0.10);
  }
  .progress-track {
    position: absolute; top: 0; left: 0; right: 0; height: 6px;
    background: rgba(255,255,255,0.16); z-index: 40;
  }
  #progress-fill { height: 100%; width: 0%; background: #E3120B; }
  .masthead {
    position: absolute; top: 48px; left: 54px; right: 54px; z-index: 30;
    display: flex; align-items: center; justify-content: space-between;
    padding-bottom: 18px; border-bottom: 1px solid rgba(255,255,255,0.22);
  }
  .masthead-left { display: flex; align-items: center; gap: 16px; }
  .red-square { width: 12px; height: 34px; background: #E3120B; flex-shrink: 0; }
  .brand-title {
    font-family: "Noto Serif CJK SC", "Songti SC", serif;
    font-size: 32px; font-weight: 700; letter-spacing: 3px; color: #ffffff;
    text-shadow: 0 2px 10px rgba(0,0,0,0.6);
  }
  .masthead-right {
    font-size: 22px; font-weight: 600; letter-spacing: 2px; color: rgba(241,245,249,0.86);
    font-variant-numeric: tabular-nums;
  }
  #lower-third {
    position: absolute; left: 54px; right: 54px; bottom: 455px; z-index: 25;
    background: rgba(12, 15, 21, 0.80);
    border-left: 7px solid #E3120B;
    border-top: 1px solid rgba(255,255,255,0.12);
    border-right: 1px solid rgba(255,255,255,0.12);
    border-bottom: 1px solid rgba(255,255,255,0.12);
    padding: 26px 32px 24px 30px;
    box-shadow: 0 20px 52px rgba(0,0,0,0.62);
  }
  .lt-loc {
    font-size: 21px; font-weight: 700; letter-spacing: 2.5px; text-transform: uppercase;
    color: #E3120B; margin-bottom: 10px;
  }
  .lt-headline {
    font-family: "Noto Serif CJK SC", "Songti SC", serif;
    font-size: 44px; font-weight: 700; line-height: 1.24; color: #ffffff; margin-bottom: 18px;
  }
  .lt-stat-row {
    display: flex; align-items: baseline; gap: 20px;
    padding-top: 16px; border-top: 1px solid rgba(255,255,255,0.16);
  }
  .lt-stat-num {
    font-family: "Noto Serif CJK SC", "Songti SC", serif;
    font-size: 46px; font-weight: 900; line-height: 1; white-space: nowrap;
    color: #F5C451; font-variant-numeric: tabular-nums;
  }
  .lt-stat-desc { font-size: 25px; font-weight: 500; line-height: 1.38; color: rgba(241,245,249,0.92); }
  #subtitle-zone {
    position: absolute; left: 50px; right: 50px; bottom: 235px; height: 185px; z-index: 35;
    display: flex; align-items: center; justify-content: center; text-align: center;
  }
  #subtitle-box {
    display: inline-block; max-width: 970px; padding: 18px 30px;
    background: rgba(8, 10, 15, 0.86);
    border-bottom: 3px solid rgba(245, 196, 81, 0.55);
    font-size: 43px; font-weight: 700; line-height: 1.38; color: #f8fafc;
    text-shadow: 0 2px 8px rgba(0,0,0,0.8);
  }
  .kw-red { color: #ff5a5f; font-weight: 900; }
  .kw-gold { color: #f5c451; font-weight: 900; }
  #source-bar {
    position: absolute; left: 54px; right: 54px; bottom: 178px; z-index: 30;
    text-align: center; font-size: 22px; font-weight: 500; letter-spacing: 0.6px;
    color: rgba(203, 213, 225, 0.80);
  }
</style>
</head>
<body>
<div id="stage">
  <div id="photo-a" class="photo-layer" style="z-index:2;"></div>
  <div id="photo-b" class="photo-layer" style="z-index:1; opacity:0;"></div>
  <div class="scrim-top"></div>
  <div class="scrim-bottom"></div>
  <div class="film-frame"></div>
  <div class="progress-track"><div id="progress-fill"></div></div>
  <div class="masthead">
    <div class="masthead-left">
      <div class="red-square"></div>
      <div class="brand-title">__BRAND_TITLE__</div>
    </div>
    <div class="masthead-right">__MASTHEAD_RIGHT__</div>
  </div>
  <div id="lower-third">
    <div class="lt-loc" id="lt-loc"></div>
    <div class="lt-headline" id="lt-headline"></div>
    <div class="lt-stat-row">
      <div class="lt-stat-num" id="lt-stat-num"></div>
      <div class="lt-stat-desc" id="lt-stat-desc"></div>
    </div>
  </div>
  <div id="subtitle-zone"><div id="subtitle-box"></div></div>
  <div id="source-bar"></div>
</div>
<script>
const CFG = __CONFIG_JSON__;
const IMAGES = __IMAGES_JSON__;
const photoA = document.getElementById('photo-a');
const photoB = document.getElementById('photo-b');
const progressFill = document.getElementById('progress-fill');
const lowerThird = document.getElementById('lower-third');
const ltLoc = document.getElementById('lt-loc');
const ltHeadline = document.getElementById('lt-headline');
const ltStatNum = document.getElementById('lt-stat-num');
const ltStatDesc = document.getElementById('lt-stat-desc');
const subBox = document.getElementById('subtitle-box');
const srcBar = document.getElementById('source-bar');

let activeIdx = -1;
let prevIdx = -1;

function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
function easeOutCubic(x) { return 1 - Math.pow(1 - clamp(x, 0, 1), 3); }

function applyMotion(el, scene, u) {
  const m = scene.motion;
  const s = m.s0 + (m.s1 - m.s0) * u;
  const x = m.x0 + (m.x1 - m.x0) * u;
  const y = m.y0 + (m.y1 - m.y0) * u;
  el.style.transform = `translate3d(${x.toFixed(2)}px, ${y.toFixed(2)}px, 0) scale(${s.toFixed(5)})`;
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
    prevIdx = activeIdx;
    activeIdx = sIdx;
    photoA.style.backgroundImage = `url(${IMAGES[sIdx]})`;
    if (prevIdx >= 0) photoB.style.backgroundImage = `url(${IMAGES[prevIdx]})`;
    lowerThird.style.borderLeftColor = s.accent;
    ltLoc.style.color = s.accent;
    ltLoc.textContent = s.location;
    ltHeadline.textContent = s.headline;
    ltStatNum.textContent = s.stat_num;
    ltStatNum.style.color = s.accent === '#E3120B' ? '#ff5a5f' : '#F5C451';
    ltStatDesc.textContent = s.stat_desc;
    srcBar.textContent = s.source;
  }

  const xfade = 0.45;
  if (sIdx > 0 && dt < xfade) {
    const a = easeOutCubic(dt / xfade);
    photoA.style.opacity = a.toFixed(4);
    photoB.style.opacity = '1';
    applyMotion(photoB, CFG.scenes[sIdx - 1], 1.0);
  } else {
    photoA.style.opacity = '1';
    photoB.style.opacity = '0';
  }
  applyMotion(photoA, s, u);

  const ltP = easeOutCubic(clamp((dt - 0.08) / 0.45, 0, 1));
  lowerThird.style.opacity = ltP.toFixed(4);
  lowerThird.style.transform = `translate3d(0, ${(1 - ltP) * 24}px, 0)`;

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

COVER_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 1080px; height: 1920px; overflow: hidden;
    background: #0a0c10; color: #fff;
    font-family: "Noto Sans CJK SC", "PingFang SC", sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  #cover {
    position: relative; width: 1080px; height: 1920px;
    background-image: url(__COVER_IMG__);
    background-size: cover; background-position: center center;
  }
  .grad {
    position: absolute; inset: 0;
    background: linear-gradient(180deg, rgba(8,10,16,0.78) 0%, rgba(8,10,16,0.18) 36%, rgba(8,10,16,0.30) 56%, rgba(7,9,14,0.95) 84%, rgba(7,9,14,0.98) 100%);
  }
  .top-rule { position: absolute; top: 0; left: 0; right: 0; height: 14px; background: #E3120B; }
  .frame { position: absolute; inset: 34px; border: 1.5px solid rgba(255,255,255,0.22); }
  .brand-row {
    position: absolute; top: 76px; left: 76px; right: 76px;
    display: flex; justify-content: space-between; align-items: center;
    padding-bottom: 22px; border-bottom: 1.5px solid rgba(255,255,255,0.28);
  }
  .brand-left { display: flex; align-items: center; gap: 18px; }
  .red-pill { background: #E3120B; color: #fff; font-size: 24px; font-weight: 800; padding: 8px 20px; letter-spacing: 3px; }
  .brand-name { font-family: "Noto Serif CJK SC", "Songti SC", serif; font-size: 34px; font-weight: 700; letter-spacing: 4px; }
  .date-txt { font-size: 26px; font-weight: 600; letter-spacing: 2px; color: rgba(255,255,255,0.88); }
  .editorial-block { position: absolute; left: 76px; right: 76px; bottom: 130px; }
  .kicker { display: inline-block; font-size: 26px; font-weight: 800; letter-spacing: 4px; color: #F5C451; margin-bottom: 24px; }
  .big-num {
    font-family: "Noto Serif CJK SC", "Songti SC", serif;
    font-size: 112px; font-weight: 900; line-height: 1.05; color: #ff4d4f;
    text-shadow: 0 10px 36px rgba(0,0,0,0.75); margin-bottom: 14px;
  }
  .main-title {
    font-family: "Noto Serif CJK SC", "Songti SC", serif;
    font-size: 74px; font-weight: 900; line-height: 1.22; color: #ffffff;
    text-shadow: 0 8px 28px rgba(0,0,0,0.75); margin-bottom: 34px;
  }
  .divider { width: 120px; height: 6px; background: #E3120B; margin-bottom: 28px; }
  .sub-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }
  .sub-card { background: rgba(12,15,22,0.82); border-left: 5px solid #E3120B; padding: 22px 24px; }
  .sub-card.gold { border-left-color: #F5C451; }
  .sub-k { font-size: 22px; font-weight: 700; color: #F5C451; margin-bottom: 8px; letter-spacing: 1px; }
  .sub-v { font-size: 29px; font-weight: 700; line-height: 1.35; color: #f8fafc; }
</style>
</head>
<body>
<div id="cover">
  <div class="grad"></div>
  <div class="top-rule"></div>
  <div class="frame"></div>
  <div class="brand-row">
    <div class="brand-left">
      <div class="red-pill">__COVER_BADGE__</div>
      <div class="brand-name">__COVER_BRAND__</div>
    </div>
    <div class="date-txt">__COVER_DATE__</div>
  </div>
  <div class="editorial-block">
    <div class="kicker">__COVER_KICKER__</div>
    <div class="big-num">__COVER_BIG_NUM__</div>
    <div class="main-title">__COVER_TITLE_HTML__</div>
    <div class="divider"></div>
    <div class="sub-grid">
      <div class="sub-card">
        <div class="sub-k">__CARD1_K__</div>
        <div class="sub-v">__CARD1_V__</div>
      </div>
      <div class="sub-card gold">
        <div class="sub-k">__CARD2_K__</div>
        <div class="sub-v">__CARD2_V__</div>
      </div>
    </div>
  </div>
</div>
</body>
</html>
"""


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


def compose_documentary_midi(out_midi: Path, duration_sec: float) -> Path:
    """Compose a clean BBC/Economist orchestral Grand Piano + Strings + Cello MIDI score."""
    tpq = 480
    bpm = 76
    us_per_beat = int(60_000_000 / bpm)
    total_beats = int(duration_sec * bpm / 60.0) + 12

    events: list[tuple[int, bytes]] = [(0, b"\xff\x51\x03" + us_per_beat.to_bytes(3, "big"))]
    for ch, prog, vol, pan, rev in [
        (0, 0, 96, 58, 66),   # Acoustic Grand Piano
        (1, 48, 72, 70, 76),  # String Ensemble 1
        (2, 42, 82, 60, 56),  # Cello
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
        (38, [50, 57, 60, 64], [(0.0, 62, 1.8), (1.0, 65, 1.5), (2.0, 69, 1.8), (3.0, 64, 1.0)]),
        (46, [50, 53, 57, 62], [(0.0, 62, 1.8), (1.5, 65, 1.5), (2.5, 69, 1.4)]),
        (41, [53, 57, 60, 64], [(0.0, 60, 1.8), (1.0, 64, 1.5), (2.0, 67, 1.8), (3.0, 65, 1.0)]),
        (36, [48, 55, 60, 62], [(0.0, 60, 1.8), (1.5, 62, 1.5), (2.5, 64, 1.4)]),
    ]
    n_bars = (total_beats // 4) + 1
    for bar in range(n_bars):
        b0 = bar * 4.0
        cello_root, strings_chord, piano_arp = progression[bar % len(progression)]
        add_note(2, cello_root, b0, 3.85, 56)
        for note in strings_chord:
            add_note(1, note, b0 + 0.05, 3.80, 42)
        for offset, pitch, dur in piano_arp:
            add_note(0, pitch, b0 + offset, dur, 52)
        if bar % 2 == 1:
            add_note(0, strings_chord[-1] + 12, b0 + 2.0, 1.8, 44)

    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, tpq)
    out_midi.write_bytes(header + _encode_midi_track(events))
    return out_midi


def render_clean_bgm_stem(out_bgm_wav: Path, duration_sec: float) -> Path:
    """Render clean orchestral BGM via FluidSynth (or gentle sine-pad fallback if FluidSynth unavailable)."""
    fluidsynth = shutil.which("fluidsynth")
    if fluidsynth and Path(FLUIDSYNTH_SF2).is_file():
        midi_path = out_bgm_wav.with_suffix(".mid")
        compose_documentary_midi(midi_path, duration_sec + 3.0)
        subprocess.run(
            [
                fluidsynth,
                "-ni",
                "-g",
                "0.60",
                "-r",
                str(SAMPLE_RATE),
                "-R",
                "1",
                "-C",
                "1",
                FLUIDSYNTH_SF2,
                str(midi_path),
                "-F",
                str(out_bgm_wav),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return out_bgm_wav

    # Pure phase-continuous fallback (never accumulates t*vib phase distortion)
    n = int(math.ceil((duration_sec + 2.0) * SAMPLE_RATE))
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    sig = np.zeros(n, dtype=np.float64)
    for freq, amp in [(73.42, 0.14), (146.83, 0.10), (220.0, 0.07), (329.63, 0.04)]:
        sig += amp * np.sin(2.0 * math.pi * freq * t)
    pcm = (np.clip(sig, -0.95, 0.95) * 32767.0).astype(np.int16)
    stereo = np.repeat(pcm[:, None], 2, axis=1)
    with wave.open(str(out_bgm_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(stereo.tobytes())
    return out_bgm_wav


def _find_chrome() -> str:
    for cand in CHROME_CANDIDATES:
        if Path(cand).is_file():
            return cand
    found = shutil.which("google-chrome") or shutil.which("chromium")
    if found:
        return found
    raise RuntimeError("No Chrome/Chromium binary found for frame rendering.")


def _img_to_data_uri(path: str) -> str:
    p = Path(path)
    mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii")


def _render_chunk(args: tuple[int, int, int, str, str, int, str]) -> None:
    _wid, f_start, f_end, html_path, out_dir, fps, chrome_path = args
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=chrome_path,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu-sandbox"],
        )
        page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
        page.goto(f"file://{html_path}", wait_until="load")
        out_p = Path(out_dir)
        for f in range(f_start, f_end):
            page.evaluate(f"window.renderFrame({f / fps:.5f})")
            page.screenshot(path=str(out_p / f"f_{f:05d}.jpg"), type="jpeg", quality=92)
        browser.close()


def _render_cover_png(cover_html_path: str, out_png: Path, chrome_path: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=chrome_path,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu-sandbox"],
        )
        page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
        page.goto(f"file://{cover_html_path}", wait_until="load")
        page.screenshot(path=str(out_png), type="png")
        browser.close()


def build_hot_news_video(
    storyboard_path: Path,
    out_dir: Path,
    *,
    provider: str = "auto",
    fps: int = 30,
    workers: int = 4,
) -> dict:
    spec = json.loads(storyboard_path.read_text(encoding="utf-8"))
    slug = str(spec["slug"]).strip()
    scenes = list(spec["scenes"])
    if not scenes:
        raise ValueError("Storyboard contains no scenes.")

    out_dir.mkdir(parents=True, exist_ok=True)
    swap_dir = out_dir / "_voice_swap"
    swap_dir.mkdir(parents=True, exist_ok=True)

    out_mp4 = out_dir / f"{slug}.mp4"
    out_cover = out_dir / f"{slug}_cover.png"
    bgm_m4a = swap_dir / "bgm.m4a"
    timeline_json = swap_dir / "timeline.json"
    manifest_json = swap_dir / "manifest.json"

    bgm_volume = float(spec.get("bgm_volume", 0.22))
    tts_cfg = TTSConfig.from_env(provider_override=provider)
    chrome_path = _find_chrome()

    with tempfile.TemporaryDirectory(prefix="hot_news_build_") as tmp:
        tmp_dir = Path(tmp)
        tts_dir = tmp_dir / "tts"
        frames_dir = tmp_dir / "frames"
        tts_dir.mkdir()
        frames_dir.mkdir()

        print(f"1/5 Synthesizing narration (provider={tts_cfg.provider})...", flush=True)

        async def _run_all_tts():
            res = []
            providers_used: set[str] = set()
            idx = 0
            for s in scenes:
                s_res = []
                for line in s["lines"]:
                    wav = tts_dir / f"line_{idx:03d}.wav"
                    dur, used = await synthesize_line_async(line["spoken"], wav, tts_cfg, trim_silence=True)
                    providers_used.add(used)
                    s_res.append((wav, dur, line["spoken"], line.get("html") or html_lib.escape(line["spoken"])))
                    idx += 1
                res.append(s_res)
            return res, providers_used

        by_scene, providers_used = asyncio.run(_run_all_tts())
        actual_provider = next(iter(providers_used)) if len(providers_used) == 1 else "mixed"
        already_cloned = bool(providers_used) and all(is_cloned_voice_provider(p) for p in providers_used)

        print(f"2/5 Building timeline & clean FluidSynth orchestral BGM (used={actual_provider})...", flush=True)
        t = 0.28
        voice_segs: list[tuple[float, Path]] = []
        captions: list[dict] = []
        timeline_lines: list[dict] = []
        scenes_cfg: list[dict] = []
        line_idx = 0

        for s_idx, s in enumerate(scenes):
            if s_idx > 0:
                t += float(s.get("pre_pause", 0.26))
            s_start = t
            for j, (wav, dur, spoken, html_txt) in enumerate(by_scene[s_idx]):
                st = t
                en = t + dur
                voice_segs.append((st, wav))
                captions.append({"start": round(st, 3), "end": round(en + 0.08, 3), "html": html_txt})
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
                t = en + (0.10 if j < len(by_scene[s_idx]) - 1 else 0.0)
            scenes_cfg.append(
                {
                    "motion": s.get("motion") or {"s0": 1.0, "s1": 1.08, "x0": 0.0, "x1": -14.0, "y0": 0.0, "y1": -10.0},
                    "accent": s.get("accent", "#E3120B"),
                    "location": s.get("location", ""),
                    "headline": s.get("headline", ""),
                    "stat_num": s.get("stat_num", ""),
                    "stat_desc": s.get("stat_desc", ""),
                    "source": s.get("source", ""),
                    "start": round(s_start, 3),
                    "end": round(t + 0.18, 3),
                }
            )

        total_dur = round(t + 0.85, 3)
        scenes_cfg[-1]["end"] = total_dur
        for i in range(len(scenes_cfg) - 1):
            scenes_cfg[i]["end"] = scenes_cfg[i + 1]["start"]

        total_samples = int(math.ceil(total_dur * SAMPLE_RATE))
        voice = np.zeros(total_samples, dtype=np.float32)
        for st, wav in voice_segs:
            with wave.open(str(wav), "rb") as wf:
                pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
            i0 = int(st * SAMPLE_RATE)
            i1 = min(total_samples, i0 + len(pcm))
            voice[i0:i1] += pcm[: i1 - i0]

        voice_wav = tmp_dir / "voice_clean.wav"
        with wave.open(str(voice_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes((np.clip(voice, -0.98, 0.98) * 32767.0).astype(np.int16).tobytes())

        bgm_raw = render_clean_bgm_stem(tmp_dir / "bgm_raw.wav", total_dur)
        # Export clean reusable BGM stem for Mac M5 voice swapping
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-i",
                str(bgm_raw),
                "-t",
                f"{total_dur + 1.0:.3f}",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                "2",
                str(bgm_m4a),
            ],
            stdin=subprocess.DEVNULL,
            check=True,
        )

        # Broadcast-grade sidechain mix
        master_m4a = tmp_dir / "master_audio.m4a"
        fade_out_start = max(0.0, total_dur - 1.6)
        filter_complex = (
            f"[0:a]highpass=f=70,acompressor=threshold=-18dB:ratio=2.5:attack=10:release=120,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11,aresample={SAMPLE_RATE},aformat=channel_layouts=stereo,asplit=2[v_main][v_sc];"
            f"[1:a]atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,lowpass=f=4800,volume={bgm_volume:.3f},"
            f"afade=t=in:st=0:d=1.0,afade=t=out:st={fade_out_start:.3f}:d=1.6[bgm_soft];"
            f"[bgm_soft][v_sc]sidechaincompress=threshold=0.025:ratio=4.5:attack=40:release=380:makeup=1[bgm_duck];"
            f"[v_main][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
            f"alimiter=limit=0.95[out]"
        )
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-i",
                str(voice_wav),
                "-i",
                str(bgm_raw),
                "-filter_complex",
                filter_complex,
                "-map",
                "[out]",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                "2",
                str(master_m4a),
            ],
            stdin=subprocess.DEVNULL,
            check=True,
        )

        # Save sidecar timeline + manifest
        timeline_json.write_text(
            json.dumps({"total_duration": total_dur, "lines": timeline_lines}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        manifest = {
            "schema_version": 1,
            "video_filename": out_mp4.name,
            "timeline_filename": timeline_json.name,
            "bgm_filename": bgm_m4a.name,
            "bgm_volume": bgm_volume,
            "voice_provider": actual_provider,
            "needs_local_voice_swap": not already_cloned,
        }
        manifest_json.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        print("3/5 Rendering editorial magazine cover PNG...", flush=True)
        images_uri = [_img_to_data_uri(s["image"]) for s in scenes]
        cover = spec.get("cover") or {}
        cover_img_uri = _img_to_data_uri(cover["image"]) if cover.get("image") else images_uri[0]
        cover_html = (
            COVER_HTML_TEMPLATE.replace("__COVER_IMG__", cover_img_uri)
            .replace("__COVER_BADGE__", html_lib.escape(str(cover.get("badge", "深度纪实"))))
            .replace("__COVER_BRAND__", html_lib.escape(str(cover.get("brand", "全球财经速报"))))
            .replace("__COVER_DATE__", html_lib.escape(str(cover.get("date", ""))))
            .replace("__COVER_KICKER__", html_lib.escape(str(cover.get("kicker", "GLOBAL BRIEFING"))))
            .replace("__COVER_BIG_NUM__", html_lib.escape(str(cover.get("big_num", ""))))
            .replace("__COVER_TITLE_HTML__", str(cover.get("title_html", "")))
            .replace("__CARD1_K__", html_lib.escape(str(cover.get("card1_k", ""))))
            .replace("__CARD1_V__", html_lib.escape(str(cover.get("card1_v", ""))))
            .replace("__CARD2_K__", html_lib.escape(str(cover.get("card2_k", ""))))
            .replace("__CARD2_V__", html_lib.escape(str(cover.get("card2_v", ""))))
        )
        cover_html_path = tmp_dir / "cover.html"
        cover_html_path.write_text(cover_html, encoding="utf-8")
        _render_cover_png(str(cover_html_path), out_cover, chrome_path)

        cfg_json = json.dumps({"duration": total_dur, "scenes": scenes_cfg, "captions": captions}, ensure_ascii=False)
        stage_html = (
            VIDEO_HTML_TEMPLATE.replace("__BRAND_TITLE__", html_lib.escape(str(spec.get("brand_title", "全球财经纪实"))))
            .replace("__MASTHEAD_RIGHT__", html_lib.escape(str(spec.get("masthead_right", ""))))
            .replace("__CONFIG_JSON__", cfg_json)
            .replace("__IMAGES_JSON__", json.dumps(images_uri))
        )
        stage_html_path = tmp_dir / "stage.html"
        stage_html_path.write_text(stage_html, encoding="utf-8")

        total_frames = int(math.ceil(total_dur * fps))
        print(f"4/5 Rendering {total_frames} frames ({total_dur:.2f}s @ {fps}fps)...", flush=True)
        chunk = math.ceil(total_frames / max(1, workers))
        tasks = []
        for w in range(max(1, workers)):
            fs = w * chunk
            fe = min(total_frames, (w + 1) * chunk)
            if fs < fe:
                tasks.append((w, fs, fe, str(stage_html_path), str(frames_dir), fps, chrome_path))
        if len(tasks) == 1:
            _render_chunk(tasks[0])
        else:
            with mp.Pool(processes=len(tasks)) as pool:
                pool.map(_render_chunk, tasks)

        print("5/5 Encoding final 1080x1920 H.264 MP4...", flush=True)
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-framerate",
                str(fps),
                "-i",
                str(frames_dir / "f_%05d.jpg"),
                "-i",
                str(master_m4a),
                "-vf",
                "scale=in_range=full:out_range=tv,format=yuv420p",
                "-c:v",
                "libx264",
                "-profile:v",
                "high",
                "-level:v",
                "4.0",
                "-preset",
                "medium",
                "-crf",
                "19",
                "-pix_fmt",
                "yuv420p",
                "-color_range",
                "tv",
                "-colorspace",
                "bt709",
                "-color_primaries",
                "bt709",
                "-color_trc",
                "bt709",
                "-map_metadata",
                "-1",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                "-shortest",
                str(out_mp4),
            ],
            stdin=subprocess.DEVNULL,
            check=True,
        )

    result = {
        "video": str(out_mp4),
        "cover": str(out_cover),
        "voice_swap_dir": str(swap_dir),
        "duration_sec": total_dur,
        "voice_provider": actual_provider,
        "needs_local_voice_swap": not already_cloned,
    }
    print(f"DONE! {json.dumps(result, ensure_ascii=False)}", flush=True)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Build 9:16 editorial documentary hot-news video with voice-swap assets")
    parser.add_argument("--storyboard", required=True, help="Path to storyboard JSON file")
    parser.add_argument("--out-dir", required=True, help="Output directory")
    parser.add_argument("--provider", default="auto", choices=["auto", "edge", "fish", "minimax"], help="TTS provider")
    parser.add_argument("--fps", type=int, default=30, help="Frame rate (default 30)")
    parser.add_argument("--workers", type=int, default=4, help="Parallel Chrome workers (default 4)")
    args = parser.parse_args()

    build_hot_news_video(
        Path(args.storyboard).expanduser().resolve(),
        Path(args.out_dir).expanduser().resolve(),
        provider=args.provider,
        fps=args.fps,
        workers=args.workers,
    )


if __name__ == "__main__":
    main()
