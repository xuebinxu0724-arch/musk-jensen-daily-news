#!/usr/bin/env python3
"""Reusable 1080x1920 (9:16) motion-graphics video builder for Silicon Valley AI Daily Briefings.

Takes a JSON storyboard file and produces:
  1. High-definition 1080x1920 H.264 MP4 with Edge Neural TTS voiceover,
     synthesized dark-tech BGM + transition SFX + voice-reactive ducking,
     animated HUD/cards/charts, and safe-zone highlighted Chinese subtitles.
  2. Crisp 1080x1920 JPG cover poster extracted from the opening hook scene.

Usage:
    python3 scripts/silicon_valley_ai_video_builder.py \
        --storyboard /tmp/storyboard.json \
        --out-mp4 /tmp/silicon_valley_ai_daily_2026-12-08.mp4 \
        --out-cover /tmp/silicon_valley_ai_daily_2026-12-08_cover.jpg
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import multiprocessing as mp
import os
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import edge_tts
import numpy as np

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=1080, height=1920, initial-scale=1.0">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 1080px; height: 1920px; overflow: hidden;
    background: #050812;
    font-family: "Noto Sans CJK SC", "WenQuanYi Zen Hei", sans-serif;
    color: #f8fafc;
    -webkit-font-smoothing: antialiased;
  }
  #stage { position: relative; width: 1080px; height: 1920px; overflow: hidden; }
  #bg-canvas { position: absolute; inset: 0; width: 1080px; height: 1920px; z-index: 1; }
  .vignette {
    position: absolute; inset: 0; z-index: 2; pointer-events: none;
    background: radial-gradient(circle at 50% 42%, transparent 38%, rgba(3,6,15,0.78) 100%);
  }
  .progress-track {
    position: absolute; top: 34px; left: 56px; right: 56px; height: 6px;
    background: rgba(255,255,255,0.12); border-radius: 999px; z-index: 30; overflow: hidden;
  }
  #progress-fill {
    height: 100%; width: 0%;
    background: linear-gradient(90deg, #ff2e4c, #38bdf8, #00f0b5);
    border-radius: 999px;
  }
  .top-hud {
    position: absolute; top: 68px; left: 56px; right: 56px; z-index: 30;
    display: flex; align-items: center; justify-content: space-between;
  }
  .brand-pill {
    display: flex; align-items: center; gap: 14px;
    padding: 12px 24px; border-radius: 999px;
    background: rgba(15,23,42,0.74); border: 1.5px solid rgba(148,163,184,0.25);
    font-size: 26px; font-weight: 700; letter-spacing: 1px; color: #e2e8f0;
  }
  .live-dot {
    width: 14px; height: 14px; border-radius: 50%;
    background: #ff2e4c; box-shadow: 0 0 16px #ff2e4c;
  }
  .date-badge {
    padding: 12px 22px; border-radius: 999px;
    background: rgba(15,23,42,0.74); border: 1.5px solid rgba(56,189,248,0.32);
    font-size: 24px; font-weight: 700; color: #7dd3fc; font-variant-numeric: tabular-nums;
  }
  #scene-host {
    position: absolute; top: 155px; left: 48px; right: 48px; height: 1175px;
    z-index: 10; display: flex; flex-direction: column; align-items: center; justify-content: center;
  }
  .kicker {
    font-size: 27px; font-weight: 800; letter-spacing: 3px; text-transform: uppercase;
    padding: 10px 24px; border-radius: 999px; margin-bottom: 24px;
  }
  .hero-title {
    font-size: 64px; font-weight: 900; line-height: 1.2; text-align: center;
    text-shadow: 0 8px 32px rgba(0,0,0,0.65);
  }
  .glass {
    background: rgba(12,19,36,0.8); border: 1.5px solid rgba(148,163,184,0.24);
    border-radius: 30px; box-shadow: 0 24px 64px rgba(0,0,0,0.55);
  }
  .split-grid { width: 100%; display: grid; grid-template-columns: 1fr 1fr; gap: 24px; margin-top: 30px; position: relative; }
  .split-card {
    padding: 44px 28px; border-radius: 32px; text-align: center;
    display: flex; flex-direction: column; align-items: center; justify-content: center; min-height: 410px;
  }
  .vs-badge {
    position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%);
    width: 104px; height: 104px; border-radius: 50%;
    background: linear-gradient(135deg, #ff2e4c, #ff8c00);
    display: flex; align-items: center; justify-content: center;
    font-size: 38px; font-weight: 900; color: #fff; border: 6px solid #050812;
    box-shadow: 0 0 36px rgba(255,46,76,0.6); z-index: 5;
  }
  .big-stat { font-size: 96px; font-weight: 900; line-height: 1.05; font-variant-numeric: tabular-nums; }
  .card-list { width: 100%; display: flex; flex-direction: column; gap: 20px; margin-top: 26px; }
  .info-card { padding: 30px 34px; border-radius: 26px; }
  .meter-wrap {
    width: 100%; height: 42px; background: rgba(255,255,255,0.1); border-radius: 14px;
    overflow: hidden; margin: 22px 0 14px; border: 1px solid rgba(255,255,255,0.18);
  }
  .meter-fill { height: 100%; border-radius: 12px; }
  .poll-opt {
    width: 100%; padding: 36px 34px; border-radius: 28px; margin-top: 24px;
    display: flex; align-items: center; gap: 24px; font-size: 38px; font-weight: 900;
  }
  .poll-badge {
    width: 72px; height: 72px; border-radius: 20px; flex-shrink: 0;
    display: flex; align-items: center; justify-content: center; font-size: 40px; font-weight: 900; color: #fff;
  }
  #subtitle-zone {
    position: absolute; top: 1365px; left: 44px; right: 44px; height: 205px; z-index: 40;
    display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center;
  }
  #subtitle-box {
    display: inline-block; max-width: 980px; padding: 20px 34px; border-radius: 24px;
    background: rgba(4,7,18,0.84); border: 1.5px solid rgba(255,255,255,0.14);
    box-shadow: 0 12px 40px rgba(0,0,0,0.65);
    font-size: 48px; font-weight: 900; line-height: 1.36; color: #ffffff;
    text-shadow: 0 3px 12px rgba(0,0,0,0.85);
  }
  .kw-gold { color: #fde047; }
  .kw-red { color: #ff5c77; }
  .kw-cyan { color: #38bdf8; }
  .kw-green { color: #34f5c5; }
  #source-bar {
    position: absolute; top: 1592px; left: 56px; right: 56px; z-index: 35;
    text-align: center; font-size: 23px; font-weight: 600; color: rgba(148,163,184,0.85);
  }
  #flash-overlay { position: absolute; inset: 0; background: #fff; opacity: 0; z-index: 50; pointer-events: none; }
</style>
</head>
<body>
<div id="stage">
  <canvas id="bg-canvas" width="1080" height="1920"></canvas>
  <div class="vignette"></div>
  <div class="progress-track"><div id="progress-fill"></div></div>
  <div class="top-hud">
    <div class="brand-pill"><span class="live-dot" id="live-dot"></span><span id="brand-name">硅谷 AI 前沿快报</span></div>
    <div class="date-badge" id="date-badge">2026 · 12 · 07</div>
  </div>
  <div id="scene-host"></div>
  <div id="subtitle-zone"><div id="subtitle-box"></div></div>
  <div id="source-bar"></div>
  <div id="flash-overlay"></div>
</div>
<script>
const canvas = document.getElementById('bg-canvas');
const ctx = canvas.getContext('2d');
function mulberry32(a){return function(){let t=a+=0x6D2B79F5;t=Math.imul(t^t>>>15,t|1);t^=t+Math.imul(t^t>>>7,t|61);return((t^t>>>14)>>>0)/4294967296;}}
const rand = mulberry32(20261208);
const particles = Array.from({length: 72}, () => ({
  x: rand()*1080, y: rand()*1920, r: 1.5+rand()*3.5,
  vx: (rand()-0.5)*22, vy: -14-rand()*34, alpha: 0.18+rand()*0.52
}));
function clamp(v, lo, hi){ return Math.max(lo, Math.min(hi, v)); }
function easeOutCubic(x){ return 1 - Math.pow(1 - clamp(x,0,1), 3); }
function esc(s){ return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }

window.TIMELINE = { dateLabel: '', brand: '硅谷 AI 前沿快报', totalDuration: 75, scenes: [], captions: [] };
let lastSceneIdx = -1;

function drawBackground(t, accent) {
  const [r, g, b] = accent;
  const grad = ctx.createLinearGradient(0, 0, 1080, 1920);
  grad.addColorStop(0, '#040711');
  grad.addColorStop(0.45, `rgb(${Math.round(8+r*0.09)},${Math.round(13+g*0.08)},${Math.round(28+b*0.11)})`);
  grad.addColorStop(1, '#040711');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 1080, 1920);

  const orbX = 540 + Math.sin(t*0.6)*170;
  const orbY = 620 + Math.cos(t*0.45)*130;
  const rad = ctx.createRadialGradient(orbX, orbY, 20, orbX, orbY, 620);
  rad.addColorStop(0, `rgba(${r},${g},${b},0.22)`);
  rad.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = rad;
  ctx.fillRect(0, 0, 1080, 1920);

  ctx.strokeStyle = `rgba(${r},${g},${b},0.08)`;
  ctx.lineWidth = 1.2;
  const step = 90, offsetY = (t*28)%step;
  for(let x=0; x<=1080; x+=step){ ctx.beginPath(); ctx.moveTo(x,0); ctx.lineTo(x,1920); ctx.stroke(); }
  for(let y=offsetY; y<=1920; y+=step){ ctx.beginPath(); ctx.moveTo(0,y); ctx.lineTo(1080,y); ctx.stroke(); }
  for(const p of particles){
    const px=((p.x+p.vx*t)%1080+1080)%1080, py=((p.y+p.vy*t)%1920+1920)%1920;
    ctx.beginPath(); ctx.arc(px,py,p.r,0,Math.PI*2);
    ctx.fillStyle=`rgba(${r},${g},${b},${p.alpha})`; ctx.fill();
  }
}

function renderSceneMarkup(s) {
  const [r,g,b] = s.color;
  const col = `rgb(${r},${g},${b})`;
  const colBg = `rgba(${r},${g},${b},0.16)`;
  const colBd = `rgba(${r},${g},${b},0.52)`;
  const kickerHtml = `<div class="kicker" style="background:${colBg};color:${col};border:1.5px solid ${colBd};">${esc(s.kicker)}</div>`;
  const titleHtml = `<div class="hero-title">${s.title_html || esc(s.title)}</div>`;
  const d = s.data || {};

  if (s.layout === 'split_vs') {
    return `${kickerHtml}${titleHtml}
      <div class="split-grid">
        <div class="vs-badge">VS</div>
        <div class="split-card" style="background:linear-gradient(160deg,rgba(127,29,29,0.52),rgba(15,23,42,0.9));border:2px solid rgba(255,46,76,0.58);">
          <div style="font-size:32px;font-weight:800;color:#fda4af;">${esc(d.left_label)}</div>
          <div class="big-stat" style="font-size:74px;color:#ff4d6d;margin:26px 0 18px;">${esc(d.left_value)}</div>
          <div style="font-size:27px;color:#cbd5e1;">${esc(d.left_sub)}</div>
        </div>
        <div class="split-card" style="background:linear-gradient(160deg,rgba(120,53,15,0.5),rgba(15,23,42,0.9));border:2px solid rgba(251,146,60,0.58);">
          <div style="font-size:32px;font-weight:800;color:#fed7aa;">${esc(d.right_label)}</div>
          <div class="big-stat" style="font-size:74px;color:#fb923c;margin:26px 0 18px;">${esc(d.right_value)}</div>
          <div style="font-size:27px;color:#cbd5e1;">${esc(d.right_sub)}</div>
        </div>
      </div>`;
  }
  if (s.layout === 'stat_hero') {
    const bullets = (d.bullets || []).map((item, i) => `
      <div class="glass info-card anim-item" data-delay="${0.5 + i*0.45}" style="border-left:7px solid ${col};">
        <div style="font-size:34px;font-weight:800;line-height:1.4;color:#f8fafc;">${item}</div>
      </div>`).join('');
    return `${kickerHtml}${titleHtml}
      <div class="glass" style="width:100%;padding:42px 34px;margin-top:26px;text-align:center;border:2px solid ${colBd};background:linear-gradient(165deg,rgba(${r},${g},${b},0.22),rgba(12,19,36,0.9));">
        <div style="font-size:28px;color:#cbd5e1;font-weight:700;">${esc(d.stat_label)}</div>
        <div class="big-stat" style="color:${col};margin:16px 0;text-shadow:0 0 36px rgba(${r},${g},${b},0.55);">${esc(d.stat_value)}</div>
        <div style="font-size:30px;color:#e2e8f0;font-weight:700;">${esc(d.stat_sub)}</div>
      </div>
      <div class="card-list">${bullets}</div>`;
  }
  if (s.layout === 'benchmark_bar') {
    const pct = clamp(Number(d.percent || 0), 0, 100);
    const items = (d.cards || []).map((c, i) => `
      <div class="glass info-card anim-item" data-delay="${0.7 + i*0.5}" style="display:flex;justify-content:space-between;align-items:center;border-color:${colBd};">
        <div>
          <div style="font-size:26px;color:#94a3b8;font-weight:700;">${esc(c.label)}</div>
          <div style="font-size:35px;font-weight:900;color:#fff;margin-top:6px;">${esc(c.title)}</div>
        </div>
        <div style="font-size:66px;font-weight:900;color:${col};">${esc(c.value)}</div>
      </div>`).join('');
    return `${kickerHtml}${titleHtml}
      <div class="glass" style="width:100%;padding:38px 36px;margin-top:24px;border:2px solid ${colBd};">
        <div style="display:flex;justify-content:space-between;align-items:baseline;">
          <span style="font-size:32px;font-weight:800;color:#e2e8f0;">${esc(d.bar_label)}</span>
          <span style="font-size:78px;font-weight:900;color:${col};">${esc(d.bar_value)}</span>
        </div>
        <div class="meter-wrap"><div class="meter-fill" id="dyn-meter" data-target="${pct}" style="width:2%;background:linear-gradient(90deg,#ff2e4c,${col});"></div></div>
        <div style="font-size:26px;color:#cbd5e1;font-weight:700;">${esc(d.bar_note)}</div>
      </div>
      <div class="card-list">${items}</div>`;
  }
  if (s.layout === 'poll_cta') {
    return `${kickerHtml}${titleHtml}
      <div class="glass poll-opt anim-item" data-delay="0.25" style="border:2px solid rgba(255,46,76,0.6);background:linear-gradient(135deg,rgba(127,29,29,0.45),rgba(12,19,36,0.88));">
        <div class="poll-badge" style="background:#ff2e4c;">A</div><div>${esc(d.option_a)}</div>
      </div>
      <div class="glass poll-opt anim-item" data-delay="0.65" style="border:2px solid rgba(56,189,248,0.6);background:linear-gradient(135deg,rgba(30,58,138,0.45),rgba(12,19,36,0.88));">
        <div class="poll-badge" style="background:#0ea5e9;">B</div><div>${esc(d.option_b)}</div>
      </div>
      <div style="margin-top:40px;padding:18px 38px;border-radius:999px;background:rgba(52,245,197,0.16);border:2px solid rgba(52,245,197,0.6);font-size:33px;font-weight:900;color:#34f5c5;">
        ${esc(d.cta || '评论区留下你的判断 👇 · 每天关注硅谷一线')}
      </div>`;
  }
  // Default: headline_cards / takeaways
  const cards = (d.cards || []).map((c, i) => `
    <div class="glass info-card anim-item" data-delay="${0.25 + i*0.45}" style="border-left:8px solid ${col};">
      <div style="font-size:25px;color:${col};font-weight:800;margin-bottom:8px;">${esc(c.tag)}</div>
      <div style="font-size:36px;font-weight:900;line-height:1.38;color:#fff;">${c.body_html || esc(c.body)}</div>
    </div>`).join('');
  return `${kickerHtml}${titleHtml}<div class="card-list">${cards}</div>`;
}

window.setTime = function(t) {
  const tl = window.TIMELINE;
  document.getElementById('brand-name').textContent = tl.brand || '硅谷 AI 前沿快报';
  document.getElementById('date-badge').textContent = tl.dateLabel || '';
  document.getElementById('progress-fill').style.width = `${clamp(t / tl.totalDuration, 0, 1) * 100}%`;
  document.getElementById('live-dot').style.opacity = 0.55 + 0.45 * Math.sin(t * 6);

  let sIdx = tl.scenes.length - 1;
  for (let i = 0; i < tl.scenes.length; i++) {
    if (t >= tl.scenes[i].start && t < tl.scenes[i].end) { sIdx = i; break; }
  }
  const active = tl.scenes[sIdx];
  drawBackground(t, active.color);
  document.getElementById('source-bar').textContent = active.source || '';

  const host = document.getElementById('scene-host');
  if (sIdx !== lastSceneIdx) {
    host.innerHTML = renderSceneMarkup(active);
    lastSceneIdx = sIdx;
  }

  const lt = t - active.start;
  const enter = easeOutCubic(lt / 0.32);
  host.style.opacity = enter;
  host.style.transform = `translateY(${(1 - enter) * 24}px) scale(${0.97 + 0.03 * enter})`;

  // Flash on explicit twist scene
  const flashEl = document.getElementById('flash-overlay');
  if (active.flash && lt < 0.25) {
    flashEl.style.opacity = (1 - lt / 0.25) * 0.42;
  } else {
    flashEl.style.opacity = 0;
  }

  // Staggered card animations
  host.querySelectorAll('.anim-item').forEach(el => {
    const delay = Number(el.getAttribute('data-delay') || 0);
    const p = easeOutCubic((lt - delay) / 0.42);
    el.style.opacity = p;
    el.style.transform = `translateY(${(1 - p) * 22}px)`;
  });
  const meter = document.getElementById('dyn-meter');
  if (meter) {
    const target = Number(meter.getAttribute('data-target') || 10);
    const mp = easeOutCubic((lt - 0.5) / 1.2);
    meter.style.width = `${Math.max(2, target * mp)}%`;
  }

  // Active caption
  let capHtml = '';
  for (const c of tl.captions) {
    if (t >= c.start && t <= c.end) { capHtml = c.html; break; }
  }
  const subBox = document.getElementById('subtitle-box');
  if (capHtml) { subBox.style.opacity = 1; subBox.innerHTML = capHtml; }
  else { subBox.style.opacity = 0; }
};
</script>
</body>
</html>
"""


def run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def get_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        text=True,
    ).strip()
    return float(out)


async def generate_tts_clips(scenes: list[dict], audio_dir: Path, voice: str, rate: str):
    audio_dir.mkdir(parents=True, exist_ok=True)
    clips = []
    idx = 0
    for s_idx, scene in enumerate(scenes):
        for l_idx, line in enumerate(scene["lines"]):
            spoken = line["spoken"]
            display_html = line.get("html") or spoken
            raw_mp3 = audio_dir / f"line_{idx:03d}_raw.mp3"
            trim_wav = audio_dir / f"line_{idx:03d}.wav"
            if not trim_wav.exists() or trim_wav.stat().st_size < 1000:
                last_err = None
                for attempt in range(5):
                    try:
                        comm = edge_tts.Communicate(
                            spoken, voice=voice, rate=rate, connect_timeout=20, receive_timeout=60
                        )
                        await comm.save(str(raw_mp3))
                        break
                    except Exception as exc:
                        last_err = exc
                        await asyncio.sleep(1.0 + attempt * 1.5)
                else:
                    raise RuntimeError(f"Failed TTS clip {idx}: {last_err}")
                run([
                    "ffmpeg", "-y", "-i", str(raw_mp3),
                    "-af",
                    "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.04,"
                    "areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.06,areverse",
                    "-ar", "44100", "-ac", "1", str(trim_wav),
                ])
                await asyncio.sleep(0.12)
            clips.append((s_idx, l_idx, trim_wav, get_duration(trim_wav), display_html))
            idx += 1
    return clips


def moving_average_fast(x: np.ndarray, win: int) -> np.ndarray:
    """O(N) cumulative-sum moving average."""
    if win <= 1:
        return x
    pad_l = win // 2
    pad_r = win - 1 - pad_l
    xp = np.pad(x, (pad_l, pad_r), mode="edge")
    cs = np.concatenate(([0.0], np.cumsum(xp, dtype=np.float64)))
    return ((cs[win:] - cs[:-win]) / win).astype(np.float32)


def build_audio_and_timeline(storyboard: dict, clips: list, work_dir: Path):
    sr = 44100
    t = 0.0
    scenes_meta = []
    captions = []
    voice_segments = []

    by_scene: dict[int, list] = {}
    for s_idx, _, wav_path, dur, html in clips:
        by_scene.setdefault(s_idx, []).append((wav_path, dur, html))

    twist_time = None
    for s_idx, scene in enumerate(storyboard["scenes"]):
        pre_pause = float(scene.get("pre_pause", 0.22 if s_idx > 0 else 0.12))
        t += pre_pause
        scene_start = 0.0 if s_idx == 0 else max(0.0, t - 0.05)
        if scene.get("flash") and twist_time is None:
            twist_time = scene_start
        for j, (wav_path, dur, html) in enumerate(by_scene[s_idx]):
            start_t = t
            end_t = t + dur
            voice_segments.append((start_t, wav_path))
            captions.append({"start": round(start_t, 3), "end": round(end_t + 0.08, 3), "html": html})
            t = end_t + (0.09 if j < len(by_scene[s_idx]) - 1 else 0.0)
        scenes_meta.append({
            "layout": scene.get("layout", "headline_cards"),
            "kicker": scene.get("kicker", ""),
            "title": scene.get("title", ""),
            "title_html": scene.get("title_html", ""),
            "color": scene.get("color", [56, 189, 248]),
            "source": scene.get("source", ""),
            "flash": bool(scene.get("flash", False)),
            "data": scene.get("data", {}),
            "start": round(scene_start, 3),
            "end": round(t + 0.15, 3),
        })

    total_duration = round(t + 0.65, 3)
    scenes_meta[-1]["end"] = total_duration
    for i in range(len(scenes_meta) - 1):
        scenes_meta[i]["end"] = scenes_meta[i + 1]["start"]

    total_samples = int(math.ceil(total_duration * sr))
    voice = np.zeros(total_samples, dtype=np.float32)
    for start_t, wav_path in voice_segments:
        with wave.open(str(wav_path), "rb") as wf:
            pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        pos = int(start_t * sr)
        end_pos = min(pos + len(pcm), total_samples)
        voice[pos:end_pos] += pcm[: end_pos - pos]

    voice *= 0.86 / (float(np.max(np.abs(voice))) + 1e-6)

    bgm_l = np.zeros(total_samples, dtype=np.float32)
    bgm_r = np.zeros(total_samples, dtype=np.float32)
    beat_dur = 60.0 / 112.0
    prog1 = [(65.41, 130.81, 155.56, 196.00), (58.27, 116.54, 146.83, 174.61), (51.91, 103.83, 130.81, 155.56), (49.00, 98.00, 123.47, 146.83)]
    prog2 = [(73.42, 146.83, 174.61, 220.00), (65.41, 130.81, 164.81, 196.00), (58.27, 116.54, 146.83, 174.61), (65.41, 130.81, 164.81, 196.00)]

    for b in range(int(total_duration / beat_dur) + 1):
        bt = b * beat_dur
        if twist_time is not None and twist_time - 0.30 <= bt < twist_time:
            continue
        start_s = int(bt * sr)
        end_s = min(int((bt + beat_dur) * sr), total_samples)
        n = end_s - start_s
        if n <= 0:
            continue
        lt = np.arange(n, dtype=np.float32) / sr
        prog = prog1 if (twist_time is None or bt < twist_time) else prog2
        root, c1, c2, c3 = prog[(b // 4) % len(prog)]
        sub = 0.28 * np.sin(2 * np.pi * root * lt) * np.exp(-lt * 6.5)
        pad_env = np.maximum(0.0, np.sin(np.pi * np.minimum(lt / beat_dur, 1.0))) ** 0.4
        pad_l = 0.085 * (np.sin(2 * np.pi * c1 * lt) + 0.7 * np.sin(2 * np.pi * (c2 * 1.002) * lt) + 0.55 * np.sin(2 * np.pi * c3 * lt)) * pad_env
        pad_r = 0.085 * (np.sin(2 * np.pi * (c1 * 0.998) * lt) + 0.7 * np.sin(2 * np.pi * c2 * lt) + 0.55 * np.sin(2 * np.pi * (c3 * 1.002) * lt)) * pad_env
        tick = np.zeros(n, dtype=np.float32)
        if b % 2 == 1:
            noise = np.random.default_rng(b + 100).standard_normal(n).astype(np.float32)
            tick = 0.032 * noise * np.exp(-lt * 45.0)
        bgm_l[start_s:end_s] += sub + pad_l + tick
        bgm_r[start_s:end_s] += sub + pad_r + tick

    for sm in scenes_meta[1:]:
        st = int(sm["start"] * sr)
        n_sfx = min(int((0.42 if sm["flash"] else 0.25) * sr), total_samples - st)
        if n_sfx > 0:
            lt = np.arange(n_sfx, dtype=np.float32) / sr
            phase = 2 * np.pi * np.cumsum(135.0 * np.exp(-lt * 8.0) + 38.0) / sr
            boom = (0.34 if sm["flash"] else 0.16) * np.sin(phase) * np.exp(-lt * 7.5)
            bgm_l[st : st + n_sfx] += boom
            bgm_r[st : st + n_sfx] += boom

    fade_in = min(int(0.5 * sr), total_samples)
    fade_out = min(int(1.0 * sr), total_samples)
    bgm_l[:fade_in] *= np.linspace(0, 1, fade_in, dtype=np.float32)
    bgm_r[:fade_in] *= np.linspace(0, 1, fade_in, dtype=np.float32)
    bgm_l[-fade_out:] *= np.linspace(1, 0, fade_out, dtype=np.float32)
    bgm_r[-fade_out:] *= np.linspace(1, 0, fade_out, dtype=np.float32)

    v_env = moving_average_fast(np.abs(voice), int(0.18 * sr))
    duck = np.clip(1.0 - v_env * 4.5, 0.24, 0.44)
    mix_l = np.nan_to_num(np.clip(voice * 0.94 + bgm_l * duck * 0.36, -0.98, 0.98))
    mix_r = np.nan_to_num(np.clip(voice * 0.94 + bgm_r * duck * 0.36, -0.98, 0.98))

    pcm16 = (np.stack([mix_l, mix_r], axis=1) * 32767.0).astype(np.int16)
    wav_out = work_dir / "master_audio.wav"
    with wave.open(str(wav_out), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())

    timeline = {
        "brand": storyboard.get("brand", "硅谷 AI 前沿快报"),
        "dateLabel": storyboard.get("date_label", ""),
        "totalDuration": total_duration,
        "scenes": scenes_meta,
        "captions": captions,
    }
    return wav_out, timeline


def _render_worker(args):
    worker_id, frame_indices, fps, timeline_json, html_url, frames_dir = args
    from playwright.sync_api import sync_playwright

    chrome_path = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    launch_kwargs = {
        "headless": True,
        "args": ["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--hide-scrollbars"],
    }
    if chrome_path:
        launch_kwargs["executable_path"] = chrome_path

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
        page.goto(html_url, wait_until="load")
        page.evaluate(f"window.TIMELINE = {timeline_json};")
        for f_idx in frame_indices:
            page.evaluate(f"window.setTime({f_idx / fps:.4f});")
            page.screenshot(path=os.path.join(frames_dir, f"frame_{f_idx:05d}.jpg"), type="jpeg", quality=92)
        browser.close()
    return worker_id, len(frame_indices)


def main() -> None:
    parser = argparse.ArgumentParser(description="Render 9:16 Silicon Valley AI daily short video from JSON storyboard.")
    parser.add_argument("--storyboard", required=True, help="Path to storyboard JSON")
    parser.add_argument("--out-mp4", required=True, help="Output MP4 path")
    parser.add_argument("--out-cover", default="", help="Optional output cover JPG path")
    parser.add_argument("--fps", type=int, default=30, help="Frame rate (default: 30)")
    parser.add_argument("--voice", default="zh-CN-YunjianNeural", help="Edge TTS voice")
    parser.add_argument("--rate", default="+14%", help="Edge TTS speaking rate")
    parser.add_argument("--workers", type=int, default=4, help="Parallel headless browser workers")
    args = parser.parse_args()

    storyboard = json.loads(Path(args.storyboard).read_text(encoding="utf-8"))
    work_dir = Path(tempfile.mkdtemp(prefix="sv_ai_video_"))
    frames_dir = work_dir / "frames"
    audio_dir = work_dir / "audio"
    frames_dir.mkdir(parents=True, exist_ok=True)
    html_path = work_dir / "renderer.html"
    html_path.write_text(HTML_TEMPLATE, encoding="utf-8")

    try:
        print("1/4 Generating neural TTS clips...", flush=True)
        clips = asyncio.run(generate_tts_clips(storyboard["scenes"], audio_dir, args.voice, args.rate))

        print("2/4 Mastering audio & timeline...", flush=True)
        mix_wav, timeline = build_audio_and_timeline(storyboard, clips, work_dir)
        total_dur = timeline["totalDuration"]
        total_frames = int(math.ceil(total_dur * args.fps))
        print(f"    Duration: {total_dur:.2f}s ({total_frames} frames @ {args.fps}fps)", flush=True)

        print(f"3/4 Rendering frames via {args.workers} Chrome workers...", flush=True)
        all_indices = list(range(total_frames))
        chunks = [all_indices[i :: args.workers] for i in range(args.workers)]
        tl_json = json.dumps(timeline, ensure_ascii=False)
        worker_args = [(wid, chunk, args.fps, tl_json, f"file://{html_path}", str(frames_dir)) for wid, chunk in enumerate(chunks)]
        with mp.Pool(processes=args.workers) as pool:
            pool.map(_render_worker, worker_args)

        if args.out_cover:
            cover_src = frames_dir / f"frame_{min(int(args.fps * 1.8), total_frames - 1):05d}.jpg"
            Path(args.out_cover).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cover_src, args.out_cover)

        print("4/4 Encoding final H.264 MP4...", flush=True)
        out_mp4 = Path(args.out_mp4)
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        run([
            "ffmpeg", "-y",
            "-framerate", str(args.fps),
            "-i", str(frames_dir / "frame_%05d.jpg"),
            "-i", str(mix_wav),
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "20",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            "-shortest",
            str(out_mp4),
        ])
        print(f"DONE! Video={out_mp4} ({out_mp4.stat().st_size / 1048576:.2f} MB, {total_dur:.2f}s)", flush=True)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
