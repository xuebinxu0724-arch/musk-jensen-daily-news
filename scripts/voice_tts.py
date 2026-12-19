#!/usr/bin/env python3
"""Pluggable voice synthesis backend for hot-news videos.

Supports:
  - `fish`    : Fish Audio cloud voice cloning API (`FISH_API_KEY`, `FISH_VOICE_ID`)
  - `minimax` : MiniMax Speech cloud voice cloning API (`MINIMAX_API_KEY`, `MINIMAX_VOICE_ID`)
  - `edge`    : Free Microsoft Edge Neural TTS fallback (`zh-CN-YunjianNeural`)
  - `auto`    : Automatically picks `fish` -> `minimax` -> `edge` based on configured env vars.

When a cloud voice-cloning API is used (`fish` / `minimax`), videos come out directly in the
user's cloned voice (`needs_local_voice_swap = False`). When `edge` is used, callers package
`_voice_swap/` sidecar assets so the user's MacBook Pro M5 swaps the voice locally at $0 cost.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass
from pathlib import Path

SAMPLE_RATE = 44100
DEFAULT_EDGE_VOICE = "zh-CN-YunjianNeural"
DEFAULT_EDGE_RATE = "+10%"
DEFAULT_FISH_MODEL = "s1"
DEFAULT_MINIMAX_MODEL = "speech-02-hd"

CLOUD_CLONE_PROVIDERS = frozenset({"fish", "minimax"})


@dataclass(frozen=True)
class TTSConfig:
    provider: str = "auto"
    edge_voice: str = DEFAULT_EDGE_VOICE
    edge_rate: str = DEFAULT_EDGE_RATE
    fish_api_key: str = ""
    fish_voice_id: str = ""
    fish_model: str = DEFAULT_FISH_MODEL
    minimax_api_key: str = ""
    minimax_voice_id: str = ""
    minimax_model: str = DEFAULT_MINIMAX_MODEL
    minimax_speed: float = 1.05
    strict_provider: bool = False

    @classmethod
    def from_env(cls, provider_override: str = "") -> "TTSConfig":
        raw_provider = (provider_override or os.environ.get("TTS_PROVIDER", "auto")).strip().lower() or "auto"
        return cls(
            provider=raw_provider,
            edge_voice=os.environ.get("HOT_NEWS_EDGE_VOICE", DEFAULT_EDGE_VOICE).strip() or DEFAULT_EDGE_VOICE,
            edge_rate=os.environ.get("HOT_NEWS_EDGE_RATE", DEFAULT_EDGE_RATE).strip() or DEFAULT_EDGE_RATE,
            fish_api_key=os.environ.get("FISH_API_KEY", "").strip(),
            fish_voice_id=os.environ.get("FISH_VOICE_ID", "").strip(),
            fish_model=os.environ.get("FISH_MODEL", DEFAULT_FISH_MODEL).strip() or DEFAULT_FISH_MODEL,
            minimax_api_key=os.environ.get("MINIMAX_API_KEY", "").strip(),
            minimax_voice_id=os.environ.get("MINIMAX_VOICE_ID", "").strip(),
            minimax_model=os.environ.get("MINIMAX_MODEL", DEFAULT_MINIMAX_MODEL).strip() or DEFAULT_MINIMAX_MODEL,
            minimax_speed=float(os.environ.get("MINIMAX_SPEED", "1.05")),
            strict_provider=os.environ.get("TTS_STRICT_PROVIDER", "").strip().lower() in {"1", "true", "yes"},
        )


def resolve_provider(cfg: TTSConfig) -> str:
    """Resolve concrete provider name (`fish`, `minimax`, or `edge`)."""
    p = (cfg.provider or "auto").strip().lower()
    if p == "auto":
        if cfg.fish_api_key and cfg.fish_voice_id:
            return "fish"
        if cfg.minimax_api_key and cfg.minimax_voice_id:
            return "minimax"
        return "edge"
    if p == "fish":
        if not (cfg.fish_api_key and cfg.fish_voice_id):
            if cfg.strict_provider:
                raise RuntimeError("TTS_PROVIDER=fish requires FISH_API_KEY and FISH_VOICE_ID")
            return "edge"
        return "fish"
    if p == "minimax":
        if not (cfg.minimax_api_key and cfg.minimax_voice_id):
            if cfg.strict_provider:
                raise RuntimeError("TTS_PROVIDER=minimax requires MINIMAX_API_KEY and MINIMAX_VOICE_ID")
            return "edge"
        return "minimax"
    if p == "edge":
        return "edge"
    raise ValueError(f"Unsupported TTS provider: {cfg.provider}")


def is_cloned_voice_provider(provider: str) -> bool:
    return provider in CLOUD_CLONE_PROVIDERS


def _decode_to_clean_wav(src_audio: Path, out_wav: Path, trim_silence: bool = True) -> float:
    """Convert any audio clip to clean 44.1kHz mono 16-bit PCM WAV and return duration in seconds."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src_audio)]
    if trim_silence:
        cmd.extend(
            [
                "-af",
                (
                    "silenceremove=start_periods=1:start_silence=0.03:start_threshold=-45dB,"
                    "areverse,"
                    "silenceremove=start_periods=1:start_silence=0.03:start_threshold=-45dB,"
                    "areverse"
                ),
            ]
        )
    cmd.extend(["-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(out_wav)])
    subprocess.run(cmd, check=True)
    with wave.open(str(out_wav), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


def _synthesize_fish(text: str, out_raw: Path, cfg: TTSConfig) -> None:
    payload = json.dumps(
        {
            "text": text,
            "reference_id": cfg.fish_voice_id,
            "format": "mp3",
            "normalize": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.fish.audio/v1/tts",
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {cfg.fish_api_key}",
            "Content-Type": "application/json",
            "model": cfg.fish_model,
        },
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        audio_bytes = resp.read()
    if len(audio_bytes) < 256:
        raise RuntimeError(f"Fish Audio returned suspiciously small audio payload ({len(audio_bytes)} bytes)")
    out_raw.write_bytes(audio_bytes)


def _synthesize_minimax(text: str, out_raw: Path, cfg: TTSConfig) -> None:
    payload = json.dumps(
        {
            "model": cfg.minimax_model,
            "text": text,
            "stream": False,
            "voice_setting": {
                "voice_id": cfg.minimax_voice_id,
                "speed": cfg.minimax_speed,
                "vol": 1.0,
                "pitch": 0,
            },
            "audio_setting": {
                "sample_rate": 32000,
                "bitrate": 128000,
                "format": "mp3",
                "channel": 1,
            },
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.minimax.io/v1/t2a_v2",
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {cfg.minimax_api_key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    base_resp = data.get("base_resp") or {}
    if base_resp.get("status_code", 0) != 0:
        raise RuntimeError(
            f"MiniMax API error {base_resp.get('status_code')}: {base_resp.get('status_msg', 'unknown')}"
        )
    hex_audio = (data.get("data") or {}).get("audio", "")
    if not hex_audio:
        raise RuntimeError("MiniMax API returned empty data.audio")
    out_raw.write_bytes(bytes.fromhex(hex_audio))


async def _synthesize_edge(text: str, out_raw: Path, cfg: TTSConfig) -> None:
    import edge_tts

    last_err: Exception | None = None
    for attempt in range(5):
        try:
            comm = edge_tts.Communicate(
                text,
                voice=cfg.edge_voice,
                rate=cfg.edge_rate,
                connect_timeout=20,
                receive_timeout=60,
            )
            await comm.save(str(out_raw))
            return
        except Exception as exc:
            last_err = exc
            if attempt < 4:
                await asyncio.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Edge TTS synthesis failed after 5 attempts: {last_err}")


async def synthesize_line_async(
    text: str,
    out_wav: Path,
    cfg: TTSConfig,
    *,
    trim_silence: bool = True,
) -> tuple[float, str]:
    """Synthesize a single spoken line into 44.1kHz mono PCM WAV.

    Returns `(duration_seconds, actual_provider_used)`.
    """
    provider = resolve_provider(cfg)
    with tempfile.TemporaryDirectory(prefix="voice_tts_") as tmp:
        raw_mp3 = Path(tmp) / "raw.mp3"
        if provider == "fish":
            try:
                await asyncio.to_thread(_synthesize_fish, text, raw_mp3, cfg)
                return _decode_to_clean_wav(raw_mp3, out_wav, trim_silence=trim_silence), "fish"
            except Exception as exc:
                if cfg.strict_provider:
                    raise
                print(f"[voice_tts] Fish Audio failed ({exc}); falling back to edge-tts.", flush=True)
                provider = "edge"
        elif provider == "minimax":
            try:
                await asyncio.to_thread(_synthesize_minimax, text, raw_mp3, cfg)
                return _decode_to_clean_wav(raw_mp3, out_wav, trim_silence=trim_silence), "minimax"
            except Exception as exc:
                if cfg.strict_provider:
                    raise
                print(f"[voice_tts] MiniMax Speech failed ({exc}); falling back to edge-tts.", flush=True)
                provider = "edge"

        await _synthesize_edge(text, raw_mp3, cfg)
        return _decode_to_clean_wav(raw_mp3, out_wav, trim_silence=trim_silence), "edge"
