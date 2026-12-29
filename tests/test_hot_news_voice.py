"""Unit tests for hot-news pluggable TTS backend and Mac M5 automatic voice-swapper."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import auto_swap_hot_news_mac as auto_swap  # noqa: E402
import voice_tts  # noqa: E402


class TestVoiceTTS(unittest.TestCase):
    def test_resolve_provider_auto_priority(self) -> None:
        cfg_empty = voice_tts.TTSConfig(provider="auto")
        self.assertEqual(voice_tts.resolve_provider(cfg_empty), "edge")
        self.assertFalse(voice_tts.is_cloned_voice_provider("edge"))

        cfg_minimax = voice_tts.TTSConfig(
            provider="auto", minimax_api_key="mk", minimax_voice_id="mv"
        )
        self.assertEqual(voice_tts.resolve_provider(cfg_minimax), "minimax")
        self.assertTrue(voice_tts.is_cloned_voice_provider("minimax"))

        cfg_both = voice_tts.TTSConfig(
            provider="auto",
            fish_api_key="fk",
            fish_voice_id="fv",
            minimax_api_key="mk",
            minimax_voice_id="mv",
        )
        self.assertEqual(voice_tts.resolve_provider(cfg_both), "fish")
        self.assertTrue(voice_tts.is_cloned_voice_provider("fish"))

    def test_explicit_provider_missing_key_fallback_vs_strict(self) -> None:
        cfg_loose = voice_tts.TTSConfig(provider="fish", strict_provider=False)
        self.assertEqual(voice_tts.resolve_provider(cfg_loose), "edge")

        cfg_strict = voice_tts.TTSConfig(provider="fish", strict_provider=True)
        with self.assertRaises(RuntimeError):
            voice_tts.resolve_provider(cfg_strict)

    def test_cloud_error_falls_back_to_edge(self) -> None:
        cfg = voice_tts.TTSConfig(provider="fish", fish_api_key="fk", fish_voice_id="fv")
        with tempfile.TemporaryDirectory() as tmp:
            out_wav = Path(tmp) / "line.wav"
            with (
                mock.patch.object(voice_tts, "_synthesize_fish", side_effect=RuntimeError("quota")),
                mock.patch.object(voice_tts, "_synthesize_edge", new=mock.AsyncMock(return_value=None)),
                mock.patch.object(voice_tts, "_decode_to_clean_wav", return_value=2.5),
            ):
                dur, used = asyncio.run(voice_tts.synthesize_line_async("测试文本", out_wav, cfg))
            self.assertEqual(dur, 2.5)
            self.assertEqual(used, "edge")


class TestAutoSwapMac(unittest.TestCase):
    def _make_folder(
        self,
        root: Path,
        name: str,
        *,
        needs_swap: bool = True,
        already_done: bool = False,
    ) -> Path:
        folder = root / name
        swap_dir = folder / "_voice_swap"
        swap_dir.mkdir(parents=True)
        (folder / "news.mp4").write_bytes(b"original-mp4")
        (swap_dir / "timeline.json").write_text(
            json.dumps({"total_duration": 10.0, "lines": [{"index": 0, "start": 0.3, "text": "测试"}]}),
            encoding="utf-8",
        )
        (swap_dir / "bgm.m4a").write_bytes(b"bgm-bytes")
        (swap_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "video_filename": "news.mp4",
                    "timeline_filename": "timeline.json",
                    "bgm_filename": "bgm.m4a",
                    "bgm_volume": 0.22,
                    "voice_provider": "edge" if needs_swap else "fish",
                    "needs_local_voice_swap": needs_swap,
                }
            ),
            encoding="utf-8",
        )
        if already_done:
            (swap_dir / "swapped.done.json").write_text("{}", encoding="utf-8")
        return folder

    def test_discover_pending_folders_filters_correctly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_folder(root, "2026-12-18_need_swap", needs_swap=True, already_done=False)
            self._make_folder(root, "2026-12-17_already_done", needs_swap=True, already_done=True)
            self._make_folder(root, "2026-12-16_cloud_cloned", needs_swap=False, already_done=False)

            pending = auto_swap.discover_pending_folders(root, force=False)
            self.assertEqual([p.name for p, _ in pending], ["2026-12-18_need_swap"])

            pending_force = auto_swap.discover_pending_folders(root, force=True)
            self.assertEqual(len(pending_force), 3)

    def test_process_folder_backs_up_replaces_and_marks_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = self._make_folder(root, "2026-12-18_test_news")
            ref_audio = root / "ref.wav"
            ref_text = root / "ref.txt"
            swap_script = root / "swap_voice_mlx.py"
            ref_audio.write_bytes(b"RIFFref")
            ref_text.write_text("参考文本", encoding="utf-8")
            swap_script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

            manifest = json.loads((folder / "_voice_swap" / "manifest.json").read_text(encoding="utf-8"))

            def fake_run(cmd, env=None, check=True):
                out_idx = cmd.index("--out") + 1
                Path(cmd[out_idx]).write_bytes(b"swapped-mp4-data")
                return mock.Mock(returncode=0)

            with (
                mock.patch.object(auto_swap.subprocess, "run", side_effect=fake_run),
                mock.patch.object(auto_swap, "_probe_video_streams", return_value=(True, True, 88.5)),
                mock.patch.object(auto_swap, "upload_swapped_folder") as mock_upload,
                mock.patch.object(auto_swap, "_notify_macos"),
            ):
                out_mp4 = auto_swap.process_folder(
                    folder,
                    manifest,
                    swap_script=swap_script,
                    ref_audio=ref_audio,
                    ref_text=ref_text,
                    model=auto_swap.DEFAULT_MODEL,
                    ffprobe_bin="/usr/bin/ffprobe",
                    rclone_bin="/opt/homebrew/bin/rclone",
                    remote_root="gdrive:test",
                    upload=True,
                )

            self.assertEqual(out_mp4.read_bytes(), b"swapped-mp4-data")
            self.assertEqual((folder / "_voice_swap" / "original_edge.mp4").read_bytes(), b"original-mp4")
            done = json.loads((folder / "_voice_swap" / "swapped.done.json").read_text(encoding="utf-8"))
            self.assertEqual(done["duration_sec"], 88.5)
            self.assertEqual(done["video_filename"], "news.mp4")
            self.assertTrue(done["timeline_sha256"])
            mock_upload.assert_called_once()

    def test_resolve_targets_includes_hot_news_and_sv_ai(self) -> None:
        both = auto_swap.resolve_targets()
        self.assertEqual([label for label, _, _ in both], ["社会热点新闻", "硅谷AI前沿每日情报"])
        self.assertEqual([remote for _, _, remote in both], [
            "gdrive:全球每日热点新闻榜前十/社会热点新闻",
            "gdrive:硅谷AI前沿每日情报",
        ])

        sv_only = auto_swap.resolve_targets(only="sv-ai")
        self.assertEqual(len(sv_only), 1)
        self.assertEqual(sv_only[0][0], "硅谷AI前沿每日情报")
        self.assertEqual(sv_only[0][2], "gdrive:硅谷AI前沿每日情报")

        custom = auto_swap.resolve_targets(local_root="/tmp/custom_dir", remote_root="gdrive:custom")
        self.assertEqual(len(custom), 1)
        self.assertEqual(custom[0][2], "gdrive:custom")

    def test_cloud_regeneration_triggers_reswap_and_refreshes_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = self._make_folder(root, "2026-12-29")
            swap_dir = folder / "_voice_swap"
            timeline_path = swap_dir / "timeline.json"
            old_sha = auto_swap._sha256_file(timeline_path)
            (swap_dir / "original_edge.mp4").write_bytes(b"stale-v1-mp4")
            (swap_dir / "swapped.done.json").write_text(
                json.dumps({"timeline_sha256": old_sha}), encoding="utf-8"
            )

            # Unchanged timeline should be skipped
            self.assertEqual(auto_swap.discover_pending_folders(root, force=False), [])

            # Cloud regenerates timeline + MP4 for the same date
            (folder / "news.mp4").write_bytes(b"fresh-v2-mp4")
            timeline_path.write_text(
                json.dumps({"total_duration": 76.5, "lines": [{"index": 0, "start": 0.35, "text": "新版"}]}),
                encoding="utf-8",
            )
            pending = auto_swap.discover_pending_folders(root, force=False)
            self.assertEqual([p.name for p, _ in pending], ["2026-12-29"])

            ref_audio = root / "ref.wav"
            ref_text = root / "ref.txt"
            swap_script = root / "swap_voice_mlx.py"
            ref_audio.write_bytes(b"RIFFref")
            ref_text.write_text("参考文本", encoding="utf-8")
            swap_script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            manifest = json.loads((swap_dir / "manifest.json").read_text(encoding="utf-8"))

            def fake_run(cmd, env=None, check=True):
                out_idx = cmd.index("--out") + 1
                Path(cmd[out_idx]).write_bytes(b"swapped-v2-mp4")
                return mock.Mock(returncode=0)

            with (
                mock.patch.object(auto_swap.subprocess, "run", side_effect=fake_run),
                mock.patch.object(auto_swap, "_probe_video_streams", return_value=(True, True, 76.5)),
                mock.patch.object(auto_swap, "upload_swapped_folder"),
                mock.patch.object(auto_swap, "_notify_macos"),
            ):
                out_mp4 = auto_swap.process_folder(
                    folder,
                    manifest,
                    swap_script=swap_script,
                    ref_audio=ref_audio,
                    ref_text=ref_text,
                    model=auto_swap.DEFAULT_MODEL,
                    ffprobe_bin="/usr/bin/ffprobe",
                    rclone_bin=None,
                    remote_root="gdrive:硅谷AI前沿每日情报",
                    upload=False,
                    label="硅谷AI前沿每日情报",
                )

            self.assertEqual(out_mp4.read_bytes(), b"swapped-v2-mp4")
            self.assertEqual((swap_dir / "original_edge.mp4").read_bytes(), b"fresh-v2-mp4")
            done = json.loads((swap_dir / "swapped.done.json").read_text(encoding="utf-8"))
            self.assertEqual(done["timeline_sha256"], auto_swap._sha256_file(timeline_path))


if __name__ == "__main__":
    unittest.main()
