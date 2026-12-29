#!/usr/bin/env python3
"""MacBook Pro M5 automatic zero-cost voice-swapper for 《社会热点新闻》 and 《硅谷AI前沿每日情报》 videos.

Workflow:
  1. Pulls folders from Google Drive into local Mac directories using rclone
     (with Veee SOCKS5 proxy auto-detected):
       - `gdrive:全球每日热点新闻榜前十/社会热点新闻` -> `~/社会热点新闻`
       - `gdrive:硅谷AI前沿每日情报` -> `~/硅谷AI前沿每日情报`
  2. Finds any folder containing `_voice_swap/manifest.json` where
     `needs_local_voice_swap` is true and `_voice_swap/swapped.done.json` does not exist yet
     (or whose `timeline.json` hash changed after a cloud regeneration).
  3. Backs up the original Edge-TTS MP4 into `_voice_swap/original_edge.mp4`, runs local
     Apple Silicon MLX voice cloning (`swap_voice_mlx.py` + `~/voice-clone/ref.wav`),
     validates the output with `ffprobe`, and atomically replaces the main MP4 in-place.
  4. Writes `_voice_swap/swapped.done.json` and uploads both the swapped MP4 and done marker
     back to the same Google Drive folder so Drive and Mac stay 100% synced and idempotent.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_LOCAL_ROOT = Path("~/社会热点新闻")
DEFAULT_REMOTE_ROOT = "gdrive:全球每日热点新闻榜前十/社会热点新闻"
DEFAULT_SV_AI_LOCAL_ROOT = Path("~/硅谷AI前沿每日情报")
DEFAULT_SV_AI_REMOTE_ROOT = "gdrive:硅谷AI前沿每日情报"
DEFAULT_TARGETS: tuple[tuple[str, str, Path, str], ...] = (
    ("hot-news", "社会热点新闻", DEFAULT_LOCAL_ROOT, DEFAULT_REMOTE_ROOT),
    ("sv-ai", "硅谷AI前沿每日情报", DEFAULT_SV_AI_LOCAL_ROOT, DEFAULT_SV_AI_REMOTE_ROOT),
)
DEFAULT_REF_AUDIO = Path("~/voice-clone/ref.wav")
DEFAULT_REF_TEXT = Path("~/voice-clone/ref.txt")
DEFAULT_LOCK_FILE = Path("~/voice-clone/.auto_swap.lock")
DEFAULT_SWAP_SCRIPT = Path("~/voice-clone/bin/swap_voice_mlx.py")
DEFAULT_MODEL = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit"


def _log(msg: str) -> None:
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def _find_bin(name: str, required: bool = True) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for prefix in ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"):
        cand = Path(prefix).expanduser() / name
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    if required:
        raise SystemExit(f"找不到命令 `{name}`，请确认已安装并在 PATH 中。")
    return None


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _rclone_env() -> dict[str, str]:
    env = os.environ.copy()
    if _port_open("127.0.0.1", 15235):
        env["ALL_PROXY"] = "socks5://127.0.0.1:15235"
        env["all_proxy"] = "socks5://127.0.0.1:15235"
        env["HTTP_PROXY"] = "socks5://127.0.0.1:15235"
        env["HTTPS_PROXY"] = "socks5://127.0.0.1:15235"
    elif _port_open("127.0.0.1", 15236):
        env["HTTP_PROXY"] = "http://127.0.0.1:15236"
        env["HTTPS_PROXY"] = "http://127.0.0.1:15236"
    return env


def _mlx_env() -> dict[str, str]:
    env = os.environ.copy()
    # mlx_audio / httpx fails when SOCKS5 ALL_PROXY is set without socksio; use HTTP proxy only.
    env["ALL_PROXY"] = ""
    env["all_proxy"] = ""
    if _port_open("127.0.0.1", 15236):
        env["HTTP_PROXY"] = "http://127.0.0.1:15236"
        env["HTTPS_PROXY"] = "http://127.0.0.1:15236"
        env["http_proxy"] = "http://127.0.0.1:15236"
        env["https_proxy"] = "http://127.0.0.1:15236"
    extra_path = f"{Path('~/.local/bin').expanduser()}:/opt/homebrew/bin:/usr/local/bin"
    env["PATH"] = f"{extra_path}:{env.get('PATH', '')}"
    return env


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _probe_video_streams(video_path: Path, ffprobe_bin: str) -> tuple[bool, bool, float]:
    out = subprocess.check_output(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type:format=duration",
            "-of",
            "json",
            str(video_path),
        ],
        text=True,
    )
    info = json.loads(out)
    types = {s.get("codec_type") for s in info.get("streams") or []}
    dur = float((info.get("format") or {}).get("duration") or 0.0)
    return ("video" in types), ("audio" in types), dur


def _notify_macos(title: str, subtitle: str) -> None:
    if sys.platform != "darwin":
        return
    osascript = shutil.which("osascript")
    if not osascript:
        return
    safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
    safe_sub = subtitle.replace("\\", "\\\\").replace('"', '\\"')
    subprocess.run(
        [osascript, "-e", f'display notification "{safe_sub}" with title "{safe_title}"'],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def sync_from_drive(rclone_bin: str, remote_root: str, local_root: Path, label: str = "视频") -> None:
    local_root.mkdir(parents=True, exist_ok=True)
    cmd = [
        rclone_bin,
        "copy",
        remote_root,
        str(local_root),
        "--update",
        "--fast-list",
        "--disable-http2",
        "--transfers",
        "4",
        "--checkers",
        "8",
        "--drive-chunk-size",
        "16M",
        "--exclude",
        ".DS_Store",
        "--exclude",
        "**/original_edge.mp4",
    ]
    _log(f"同步 Google Drive《{label}》目录 -> {local_root}")
    subprocess.run(cmd, env=_rclone_env(), check=True)


def upload_swapped_folder(
    rclone_bin: str,
    remote_root: str,
    folder: Path,
    video_filename: str,
    done_marker: Path,
) -> None:
    remote_folder = f"{remote_root.rstrip('/')}/{folder.name}"
    env = _rclone_env()
    for local_file, remote_target in [
        (folder / video_filename, f"{remote_folder}/{video_filename}"),
        (done_marker, f"{remote_folder}/_voice_swap/{done_marker.name}"),
    ]:
        cmd = [
            rclone_bin,
            "copyto",
            str(local_file),
            remote_target,
            "--disable-http2",
            "--drive-chunk-size",
            "16M",
        ]
        _log(f"回传至 Google Drive：{remote_target}")
        subprocess.run(cmd, env=env, check=True)


def _read_done_marker(done_marker: Path) -> dict:
    if not done_marker.is_file():
        return {}
    try:
        data = json.loads(done_marker.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_targets(
    local_root: str = "",
    remote_root: str = "",
    only: str = "",
) -> list[tuple[str, Path, str]]:
    """Resolve `(label, local_root, remote_root)` targets to sync and voice-swap."""
    local_arg = (local_root or "").strip()
    remote_arg = (remote_root or "").strip()
    if local_arg or remote_arg:
        chosen_local = Path(local_arg or str(DEFAULT_LOCAL_ROOT)).expanduser().resolve()
        chosen_remote = remote_arg or DEFAULT_REMOTE_ROOT
        return [("自定义目录", chosen_local, chosen_remote)]

    filter_key = (only or "").strip().lower()
    if filter_key in ("", "all"):
        return [
            (label, path.expanduser().resolve(), remote)
            for _key, label, path, remote in DEFAULT_TARGETS
        ]

    matched = [
        (label, path.expanduser().resolve(), remote)
        for key, label, path, remote in DEFAULT_TARGETS
        if key == filter_key
    ]
    if not matched:
        valid = ", ".join(k for k, *_ in DEFAULT_TARGETS)
        raise ValueError(f"Unknown target '{only}'; expected one of: all, {valid}")
    return matched


def discover_pending_folders(local_root: Path, force: bool = False) -> list[tuple[Path, dict]]:
    """Find video folders that need local M5 MLX voice swapping."""
    if not local_root.is_dir():
        return []
    pending: list[tuple[Path, dict]] = []
    for child in sorted(local_root.iterdir(), key=lambda p: p.name, reverse=True):
        if not child.is_dir() or child.name.startswith("."):
            continue
        swap_dir = child / "_voice_swap"
        manifest_path = swap_dir / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            _log(f"跳过损坏的 manifest：{manifest_path} ({exc})")
            continue

        if not force and manifest.get("needs_local_voice_swap") is False:
            continue

        video_name = str(manifest.get("video_filename") or "").strip()
        timeline_name = str(manifest.get("timeline_filename") or "timeline.json").strip()
        if not video_name:
            continue
        if not (child / video_name).is_file() and not (swap_dir / "original_edge.mp4").is_file():
            continue
        timeline_path = swap_dir / timeline_name
        if not timeline_path.is_file():
            continue

        done_marker = swap_dir / "swapped.done.json"
        if not force and done_marker.is_file():
            done_info = _read_done_marker(done_marker)
            prev_timeline_sha = str(done_info.get("timeline_sha256") or "").strip()
            if not prev_timeline_sha or prev_timeline_sha == _sha256_file(timeline_path):
                continue

        pending.append((child, manifest))
    return pending


def process_folder(
    folder: Path,
    manifest: dict,
    *,
    swap_script: Path,
    ref_audio: Path,
    ref_text: Path,
    model: str,
    ffprobe_bin: str,
    rclone_bin: str | None,
    remote_root: str,
    upload: bool,
    label: str = "视频",
) -> Path:
    swap_dir = folder / "_voice_swap"
    video_name = str(manifest["video_filename"]).strip()
    timeline_path = swap_dir / str(manifest.get("timeline_filename") or "timeline.json")
    bgm_name = str(manifest.get("bgm_filename") or "bgm.m4a").strip()
    bgm_path = swap_dir / bgm_name if bgm_name else None
    bgm_volume = float(manifest.get("bgm_volume", 0.22))
    timeline_sha = _sha256_file(timeline_path)

    done_marker = swap_dir / "swapped.done.json"
    prev_done = _read_done_marker(done_marker)
    prev_timeline_sha = str(prev_done.get("timeline_sha256") or "").strip()
    cloud_regenerated = bool(prev_timeline_sha and prev_timeline_sha != timeline_sha)

    main_video = folder / video_name
    backup_video = swap_dir / "original_edge.mp4"
    if (not backup_video.is_file() or cloud_regenerated) and main_video.is_file():
        if cloud_regenerated:
            _log(f"检测到云端重新生成了视频与时间轴，刷新原始备份 -> {backup_video.name}")
        else:
            _log(f"备份原始 Edge 配音视频 -> {backup_video.name}")
        shutil.copy2(main_video, backup_video)

    with tempfile.TemporaryDirectory(prefix="voice_swap_", dir=str(swap_dir)) as tmp:
        tmp_out = Path(tmp) / video_name
        cmd = [
            sys.executable,
            str(swap_script),
            "--video",
            str(backup_video),
            "--timeline",
            str(timeline_path),
            "--ref-audio",
            str(ref_audio),
            "--ref-text",
            str(ref_text),
            "--model",
            model,
            "--bgm-volume",
            f"{bgm_volume:.3f}",
            "--out",
            str(tmp_out),
        ]
        if bgm_path and bgm_path.is_file():
            cmd.extend(["--bgm", str(bgm_path)])

        _log(f"开始为《{label} / {folder.name}》合成你的克隆声音...")
        subprocess.run(cmd, env=_mlx_env(), check=True)

        has_v, has_a, dur = _probe_video_streams(tmp_out, ffprobe_bin)
        if not (has_v and has_a and dur > 1.0):
            raise RuntimeError(f"换声输出校验失败：video={has_v}, audio={has_a}, duration={dur:.2f}s")

        # Atomic replacement inside the same directory
        staged = folder / f".{video_name}.swapping"
        shutil.move(str(tmp_out), str(staged))
        os.replace(staged, main_video)

    done_payload = {
        "schema_version": 1,
        "video_filename": video_name,
        "swapped_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "model": model,
        "ref_audio": str(ref_audio),
        "ref_audio_sha256": _sha256_file(ref_audio),
        "timeline_sha256": timeline_sha,
        "source_provider": manifest.get("voice_provider", "edge"),
        "duration_sec": round(dur, 3),
        "size_bytes": main_video.stat().st_size,
    }
    done_marker.write_text(json.dumps(done_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if upload and rclone_bin:
        upload_swapped_folder(rclone_bin, remote_root, folder, video_name, done_marker)

    _log(f"✅ 完成换声并归档：{main_video} ({main_video.stat().st_size / 1048576:.2f} MB, {dur:.2f}s)")
    _notify_macos(f"{label}已换为你的声音", folder.name)
    return main_video


def main() -> None:
    parser = argparse.ArgumentParser(
        description="自动拉取并把《社会热点新闻》与《硅谷AI前沿每日情报》切换为本机 M5 克隆人声"
    )
    parser.add_argument(
        "--local-root",
        default="",
        help="覆盖本机目录（留空则同时处理 ~/社会热点新闻 与 ~/硅谷AI前沿每日情报）",
    )
    parser.add_argument(
        "--remote-root",
        default="",
        help="覆盖 rclone 远端目录（留空则同时同步热点新闻与硅谷AI前沿每日情报）",
    )
    parser.add_argument(
        "--only",
        choices=["all", "hot-news", "sv-ai"],
        default="all",
        help="仅处理指定栏目：all（默认，两个都处理）/ hot-news（社会热点新闻）/ sv-ai（硅谷AI前沿每日情报）",
    )
    parser.add_argument("--ref-audio", default=str(DEFAULT_REF_AUDIO), help="本机参考干声 WAV")
    parser.add_argument("--ref-text", default=str(DEFAULT_REF_TEXT), help="本机参考干声文本")
    parser.add_argument("--swap-script", default="", help="swap_voice_mlx.py 路径（默认自动查找同目录或 ~/voice-clone/bin/）")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"MLX TTS 模型（默认 {DEFAULT_MODEL}）")
    parser.add_argument("--no-sync", action="store_true", help="跳过从 Google Drive 拉取，仅扫描本地目录")
    parser.add_argument("--no-upload", action="store_true", help="跳过回传 Google Drive，仅更新本地文件")
    parser.add_argument("--force", action="store_true", help="强制重新换声（忽略 swapped.done.json）")
    parser.add_argument("--open", dest="open_after", action="store_true", help="换声完成后自动打开视频预览")
    args = parser.parse_args()

    lock_path = DEFAULT_LOCK_FILE.expanduser()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = lock_path.open("w")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        _log("已有另一个自动换声任务正在运行，本次跳过。")
        return

    ref_audio = Path(args.ref_audio).expanduser().resolve()
    ref_text = Path(args.ref_text).expanduser().resolve()

    if not ref_audio.is_file() or not ref_text.is_file():
        raise SystemExit(
            f"未找到参考声音素材（需要 {ref_audio} 与 {ref_text}）。请先确认 ~/voice-clone/ref.wav 与 ref.txt 存在。"
        )

    if args.swap_script.strip():
        swap_script = Path(args.swap_script).expanduser().resolve()
    else:
        sibling = Path(__file__).resolve().parent / "swap_voice_mlx.py"
        swap_script = sibling if sibling.is_file() else DEFAULT_SWAP_SCRIPT.expanduser().resolve()
    if not swap_script.is_file():
        raise SystemExit(f"找不到换声脚本：{swap_script}")

    ffprobe_bin = _find_bin("ffprobe", required=True)
    assert ffprobe_bin is not None
    need_rclone = (not args.no_sync) or (not args.no_upload)
    rclone_bin = _find_bin("rclone", required=need_rclone)

    targets = resolve_targets(args.local_root, args.remote_root, only=args.only)
    outputs: list[Path] = []
    total_pending = 0

    for label, local_root, remote_root in targets:
        if not args.no_sync and rclone_bin:
            try:
                sync_from_drive(rclone_bin, remote_root, local_root, label=label)
            except subprocess.CalledProcessError as exc:
                _log(f"⚠️ Google Drive《{label}》拉取失败（exit={exc.returncode}），继续扫描本机已有目录。")

        pending = discover_pending_folders(local_root, force=args.force)
        if not pending:
            _log(f"《{label}》没有需要换声的新视频。")
            continue

        total_pending += len(pending)
        _log(f"《{label}》发现 {len(pending)} 条待换声视频。")
        for folder, manifest in pending:
            try:
                out_mp4 = process_folder(
                    folder,
                    manifest,
                    swap_script=swap_script,
                    ref_audio=ref_audio,
                    ref_text=ref_text,
                    model=args.model,
                    ffprobe_bin=ffprobe_bin,
                    rclone_bin=rclone_bin,
                    remote_root=remote_root,
                    upload=not args.no_upload,
                    label=label,
                )
                outputs.append(out_mp4)
            except Exception as exc:
                _log(f"❌ 处理《{label} / {folder.name}》失败：{exc}")

    if total_pending == 0:
        _log("本次扫描全部栏目均无待换声视频。")
        return

    if args.open_after and outputs and sys.platform == "darwin":
        subprocess.run(["open", str(outputs[0])], check=False)


if __name__ == "__main__":
    main()
