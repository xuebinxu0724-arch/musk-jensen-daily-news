#!/usr/bin/env python3
"""Swap a video's narration track with a locally cloned Apple Silicon MLX voice (Qwen3-TTS).

Pure Python 3 standard library + `mlx_audio.tts.generate` + `ffmpeg`.
Supports:
  1. Subtitle-synced line-by-line voice cloning (`--timeline timeline.json`):
     Generates each sentence with your cloned voice, trims leading/trailing silence,
     gently fits duration into its exact subtitle slot with pitch-preserving `atempo`,
     and mixes cleanly with an optional studio BGM stem (`--bgm`) via sidechain ducking.
  2. Freeform text-file dubbing (`--text-file script.txt`):
     Splits by non-empty lines and stitches them cleanly across the video.

All generated clips are cached under `--cache-dir` so re-mixing BGM volume or
re-running after tweaking a single sentence takes only a few seconds.
"""

from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

DEFAULT_MODEL = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit"
SAMPLE_RATE = 44100


def _find_bin(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for prefix in ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"):
        cand = Path(prefix).expanduser() / name
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    raise SystemExit(f"未找到命令 `{name}`，请确认已安装并在 PATH 中。")


def _probe_duration(path: Path, ffprobe_bin: str) -> float:
    out = subprocess.check_output(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        text=True,
    ).strip()
    return float(out)


def _atempo_chain(speed: float) -> str:
    """Build valid ffmpeg atempo filter chain (each stage within 0.5..2.0)."""
    stages: list[str] = []
    rem = speed
    while rem > 2.0:
        stages.append("atempo=2.0")
        rem /= 2.0
    while rem < 0.5:
        stages.append("atempo=0.5")
        rem /= 0.5
    stages.append(f"atempo={rem:.4f}")
    return ",".join(stages)


def _generate_cloned_line(
    text: str,
    cache_wav: Path,
    *,
    mlx_bin: str,
    ffmpeg_bin: str,
    model: str,
    ref_audio: Path,
    ref_text: str,
    lang_code: str,
) -> Path:
    if cache_wav.is_file() and cache_wav.stat().st_size > 1000:
        return cache_wav

    cache_wav.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mlx_line_") as tmp:
        tmp_dir = Path(tmp)
        env = os.environ.copy()
        # Avoid httpx socksio error when terminal SOCKS5 ALL_PROXY is set
        env["ALL_PROXY"] = ""
        env["all_proxy"] = ""

        cmd = [
            mlx_bin,
            "--model",
            model,
            "--ref_audio",
            str(ref_audio),
            "--ref_text",
            ref_text,
            "--lang_code",
            lang_code,
            "--text",
            text,
            "--output_path",
            str(tmp_dir),
            "--file_prefix",
            "clip",
        ]
        subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, check=True)
        wavs = sorted(tmp_dir.glob("clip*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not wavs:
            raise RuntimeError(f"mlx_audio 未生成音频文件：{text}")

        # Trim leading/trailing silence and convert to clean 44.1kHz mono 16-bit WAV
        trim_filter = (
            "silenceremove=start_periods=1:start_silence=0.04:start_threshold=-42dB,"
            "areverse,"
            "silenceremove=start_periods=1:start_silence=0.04:start_threshold=-42dB,"
            "areverse"
        )
        subprocess.run(
            [
                ffmpeg_bin,
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-i",
                str(wavs[0]),
                "-af",
                trim_filter,
                "-ac",
                "1",
                "-ar",
                str(SAMPLE_RATE),
                "-c:a",
                "pcm_s16le",
                str(cache_wav),
            ],
            stdin=subprocess.DEVNULL,
            check=True,
        )
    return cache_wav


def _fit_clip_to_slot(
    src_wav: Path,
    dst_wav: Path,
    max_duration: float,
    ffmpeg_bin: str,
    ffprobe_bin: str,
) -> float:
    dur = _probe_duration(src_wav, ffprobe_bin)
    if max_duration > 0.35 and dur > max_duration:
        # Gently accelerate to fit the subtitle slot while preserving natural pitch
        speed = min(1.38, dur / max_duration)
        subprocess.run(
            [
                ffmpeg_bin,
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-i",
                str(src_wav),
                "-af",
                _atempo_chain(speed),
                "-ac",
                "1",
                "-ar",
                str(SAMPLE_RATE),
                "-c:a",
                "pcm_s16le",
                str(dst_wav),
            ],
            stdin=subprocess.DEVNULL,
            check=True,
        )
        return _probe_duration(dst_wav, ffprobe_bin)
    shutil.copy2(src_wav, dst_wav)
    return dur


def _place_clips_on_timeline(
    segments: list[tuple[float, Path]],
    total_duration: float,
    out_wav: Path,
) -> None:
    total_samples = int(math.ceil(total_duration * SAMPLE_RATE))
    buf = array.array("h", [0] * total_samples)
    for start_sec, wav_path in segments:
        with wave.open(str(wav_path), "rb") as wf:
            raw = wf.readframes(wf.getnframes())
        samples = array.array("h")
        samples.frombytes(raw)
        i0 = max(0, int(round(start_sec * SAMPLE_RATE)))
        limit = min(len(samples), total_samples - i0)
        for k in range(limit):
            val = buf[i0 + k] + samples[k]
            if val > 32767:
                val = 32767
            elif val < -32768:
                val = -32768
            buf[i0 + k] = val

    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(buf.tobytes())


def main() -> None:
    parser = argparse.ArgumentParser(
        description="用 Apple Silicon MLX 本地克隆音色替换视频旁白（精准对齐字幕时间轴 + 纯净配乐混音）"
    )
    parser.add_argument("--video", required=True, help="原始视频 MP4 路径")
    parser.add_argument("--timeline", default="", help="字幕时间轴 JSON（含 total_duration 与 lines）")
    parser.add_argument("--text-file", default="", help="纯文本台词文件（每行一句，不提供 --timeline 时使用）")
    parser.add_argument("--out", default="", help="输出 MP4 路径（默认在同目录生成 *_myvoice.mp4）")
    parser.add_argument("--ref-audio", default="~/voice-clone/ref.wav", help="参考干声 WAV（默认 ~/voice-clone/ref.wav）")
    parser.add_argument("--ref-text", default="~/voice-clone/ref.txt", help="参考干声对应文本文件（默认 ~/voice-clone/ref.txt）")
    parser.add_argument("--bgm", default="", help="可选纯背景乐音频文件（为空则输出纯人声）")
    parser.add_argument("--bgm-volume", type=float, default=0.22, help="背景乐音量系数（默认 0.22，填 0 为纯人声）")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"MLX TTS 模型（默认 {DEFAULT_MODEL}）")
    parser.add_argument("--lang-code", default="chinese", help="语言参数（Qwen3-TTS 中文用 chinese）")
    parser.add_argument("--cache-dir", default="", help="单句音频缓存目录（默认 ~/voice-clone/cache_<视频名>）")
    args = parser.parse_args()

    mlx_bin = _find_bin("mlx_audio.tts.generate")
    ffmpeg_bin = _find_bin("ffmpeg")
    ffprobe_bin = _find_bin("ffprobe")

    video_path = Path(args.video).expanduser().resolve()
    if not video_path.is_file():
        raise SystemExit(f"找不到视频文件：{video_path}")

    ref_audio = Path(args.ref_audio).expanduser().resolve()
    ref_text_path = Path(args.ref_text).expanduser().resolve()
    if not ref_audio.is_file():
        raise SystemExit(f"找不到参考干声：{ref_audio}")
    if not ref_text_path.is_file():
        raise SystemExit(f"找不到参考文本：{ref_text_path}")
    ref_text = ref_text_path.read_text(encoding="utf-8").strip()
    if not ref_text:
        raise SystemExit(f"参考文本为空：{ref_text_path}")

    out_path = (
        Path(args.out).expanduser().resolve()
        if args.out.strip()
        else video_path.with_name(f"{video_path.stem}_myvoice.mp4")
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cache_dir = (
        Path(args.cache_dir).expanduser().resolve()
        if args.cache_dir.strip()
        else Path("~/voice-clone").expanduser() / f"cache_{video_path.stem}"
    )
    cache_dir.mkdir(parents=True, exist_ok=True)

    video_dur = _probe_duration(video_path, ffprobe_bin)
    entries: list[dict] = []
    if args.timeline.strip():
        tl = json.loads(Path(args.timeline).expanduser().read_text(encoding="utf-8"))
        entries = list(tl.get("lines") or [])
        total_dur = max(video_dur, float(tl.get("total_duration") or video_dur))
    elif args.text_file.strip():
        raw_lines = [
            ln.strip()
            for ln in Path(args.text_file).expanduser().read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        entries = [{"index": i, "start": None, "end": None, "text": ln} for i, ln in enumerate(raw_lines)]
        total_dur = video_dur
    else:
        raise SystemExit("请至少提供 --timeline 或 --text-file 之一。")

    if not entries:
        raise SystemExit("台词列表为空。")

    ref_sig = hashlib.md5(f"{args.model}|{ref_text}|{ref_audio.stat().st_mtime_ns}".encode("utf-8")).hexdigest()[:8]
    print(f"开始用你的克隆音色合成 {len(entries)} 句台词（缓存目录：{cache_dir}）...", flush=True)

    with tempfile.TemporaryDirectory(prefix="swap_voice_") as tmp:
        tmp_dir = Path(tmp)
        segments: list[tuple[float, Path]] = []
        cursor = 0.28

        for idx, item in enumerate(entries):
            text = str(item["text"]).strip()
            line_hash = hashlib.md5(f"{ref_sig}|{text}".encode("utf-8")).hexdigest()[:10]
            cache_wav = cache_dir / f"line_{idx:03d}_{line_hash}.wav"
            status = "命中缓存" if (cache_wav.is_file() and cache_wav.stat().st_size > 1000) else "克隆合成中"
            print(f"[{idx + 1}/{len(entries)}] ({status}) {text}", flush=True)

            _generate_cloned_line(
                text,
                cache_wav,
                mlx_bin=mlx_bin,
                ffmpeg_bin=ffmpeg_bin,
                model=args.model,
                ref_audio=ref_audio,
                ref_text=ref_text,
                lang_code=args.lang_code,
            )

            fitted_wav = tmp_dir / f"fit_{idx:03d}.wav"
            start_t = item.get("start")
            if start_t is not None:
                start_f = float(start_t)
                if idx + 1 < len(entries) and entries[idx + 1].get("start") is not None:
                    slot = max(0.5, float(entries[idx + 1]["start"]) - start_f - 0.08)
                else:
                    slot = max(0.5, total_dur - start_f - 0.25)
                actual_dur = _fit_clip_to_slot(cache_wav, fitted_wav, slot, ffmpeg_bin, ffprobe_bin)
                segments.append((start_f, fitted_wav))
                cursor = max(cursor, start_f + actual_dur + 0.08)
            else:
                shutil.copy2(cache_wav, fitted_wav)
                actual_dur = _probe_duration(fitted_wav, ffprobe_bin)
                segments.append((cursor, fitted_wav))
                cursor += actual_dur + 0.14

        final_dur = max(video_dur, total_dur)
        voice_track = tmp_dir / "voice_timeline.wav"
        print("正在拼接时间轴并做播音级响度均衡...", flush=True)
        _place_clips_on_timeline(segments, final_dur, voice_track)

        master_m4a = tmp_dir / "master.m4a"
        bgm_path = Path(args.bgm).expanduser().resolve() if args.bgm.strip() else None
        if bgm_path and bgm_path.is_file() and args.bgm_volume > 0:
            fade_out_start = max(0.0, final_dur - 1.5)
            filter_complex = (
                f"[0:a]highpass=f=70,acompressor=threshold=-18dB:ratio=2.5:attack=10:release=120,"
                f"loudnorm=I=-16:TP=-1.5:LRA=11,aresample={SAMPLE_RATE},aformat=channel_layouts=stereo,asplit=2[v_main][v_sc];"
                f"[1:a]aloop=loop=-1:size=2e+09,atrim=0:{final_dur:.3f},asetpts=PTS-STARTPTS,"
                f"lowpass=f=4800,volume={args.bgm_volume:.3f},"
                f"afade=t=in:st=0:d=1.0,afade=t=out:st={fade_out_start:.3f}:d=1.5[bgm_soft];"
                f"[bgm_soft][v_sc]sidechaincompress=threshold=0.025:ratio=4.5:attack=40:release=380:makeup=1[bgm_duck];"
                f"[v_main][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
                f"alimiter=limit=0.95[out]"
            )
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-nostdin",
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(voice_track),
                    "-i",
                    str(bgm_path),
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
        else:
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-nostdin",
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(voice_track),
                    "-af",
                    "highpass=f=70,acompressor=threshold=-18dB:ratio=2.5:attack=10:release=120,loudnorm=I=-16:TP=-1.5:LRA=11",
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

        print(f"正在无损封装新视频：{out_path}", flush=True)
        subprocess.run(
            [
                ffmpeg_bin,
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-i",
                str(video_path),
                "-i",
                str(master_m4a),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                "-shortest",
                str(out_path),
            ],
            stdin=subprocess.DEVNULL,
            check=True,
        )

    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"\n✅ 换声完成！新视频已保存：{out_path} ({size_mb:.2f} MB)")


if __name__ == "__main__":
    main()
