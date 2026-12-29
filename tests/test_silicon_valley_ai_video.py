"""Pure-stdlib unit tests for Version A Silicon Valley AI pipeline, video builder, and Drive directory sync."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import silicon_valley_ai_pipeline as sv_pipeline
from scripts import silicon_valley_ai_video_builder as sv_builder
from scripts import upload_to_gdrive


class SiliconValleyAIVersionATests(unittest.TestCase):
    def test_fallback_storyboard_matches_version_a_schema(self) -> None:
        rss_items = [
            {
                "title": "OpenAI launches next-gen agent orchestration for enterprise teams",
                "source": "TechCrunch AI",
                "link": "https://example.com/1",
                "summary": "Enterprise deployment accelerates.",
            },
            {
                "title": "Google DeepMind unveils frontier multimodal benchmark milestone",
                "source": "The Verge AI",
                "link": "https://example.com/2",
                "summary": "New reasoning efficiency.",
            },
        ]
        sb, meta = sv_pipeline.build_rss_fallback_storyboard("2026-12-28", rss_items)
        self.assertEqual(sb.get("style"), "swiss_tech_a")
        self.assertEqual(sb.get("date_dot"), "2026.12.28")
        self.assertEqual(sb.get("issue_label"), "ISSUE 362")
        self.assertIn("cover", sb)
        self.assertEqual(len(sb["cover"].get("photos", [])), 4)

        scenes = sb.get("scenes", [])
        self.assertGreaterEqual(len(scenes), 5)
        self.assertEqual(scenes[0]["layout"], "dual_cover")
        self.assertEqual(scenes[-1]["layout"], "dual_outro")
        for mid in scenes[1:-1]:
            self.assertEqual(mid["layout"], "hero_inset")
            self.assertTrue(mid.get("photo_key"))
            self.assertTrue(mid.get("stat_num"))
            self.assertTrue(mid.get("lines"))

        self.assertIn("title", meta)
        self.assertIn("description", meta)
        self.assertIn("tags", meta)

    def test_storyboard_prompt_specifies_swiss_tech_version_a(self) -> None:
        prompt = sv_pipeline.build_storyboard_prompt("2026-12-28", "# 日报\n- 测试要点")
        for token in ("swiss_tech_a", "dual_cover", "hero_inset", "dual_outro", "highlight_phrase", "photo_key"):
            self.assertIn(token, prompt)

    def test_all_curated_photos_exist_in_repo(self) -> None:
        for key, filename in sv_builder._CURATED_PHOTOS.items():
            path = sv_builder._curated_photo_path(key)
            self.assertIsNotNone(path, f"Missing curated photo for key '{key}' ({filename})")
            assert path is not None
            self.assertGreater(path.stat().st_size, 10_000, f"Curated photo too small: {path}")

    def test_subtitle_sanitization_and_cover_title(self) -> None:
        legacy = '英伟达 <span class="kw-gold">算力翻倍</span> & <script>x</script>突破'
        cleaned = sv_builder.sanitize_subtitle_html(legacy)
        self.assertIn("<b>算力翻倍</b>", cleaned)
        self.assertNotIn("<script>", cleaned)
        self.assertIn("&amp;", cleaned)

        title_html = sv_builder._format_cover_title_html("AI模型突破3倍效率，硅谷巨头全面提速")
        self.assertIn("<br>", title_html)
        self.assertIn('<span class="hl">', title_html)

    def test_wikimedia_filter_and_date_issue_inference(self) -> None:
        self.assertTrue(sv_builder._is_acceptable_wikimedia_title("File:Sam Altman at TechCrunch Disrupt 2024.jpg"))
        self.assertFalse(sv_builder._is_acceptable_wikimedia_title("File:OpenAI_logo.svg"))
        self.assertFalse(sv_builder._is_acceptable_wikimedia_title("File:Geekerwan_RTX_benchmark_watermark.jpg"))
        self.assertFalse(sv_builder._is_acceptable_wikimedia_title("File:Elon_Musk_caricature_cartoon.png"))

        date_dot, issue_no = sv_builder._infer_date_and_issue({"date_label": "2026 · 12 · 28"})
        self.assertEqual(date_dot, "2026.12.28")
        self.assertEqual(issue_no, "ISSUE 362")

    def test_compose_swiss_tech_midi_writes_valid_multitrack_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            midi_path = Path(td) / "swiss.mid"
            sv_builder.compose_swiss_tech_midi(midi_path, duration_sec=20.0)
            data = midi_path.read_bytes()
            self.assertTrue(data.startswith(b"MThd"))
            self.assertGreaterEqual(data.count(b"MTrk"), 1)
            self.assertGreater(len(data), 500)

    def test_normalize_storyboard_supports_version_a_and_legacy(self) -> None:
        legacy_spec = {
            "date_label": "2026 · 12 · 28",
            "scenes": [
                {
                    "layout": "split_vs",
                    "kicker": "硅谷观察",
                    "title_html": "OpenAI 与 Anthropic 路线分化",
                    "data": {"left_value": "2026", "left_label": "企业拐点"},
                    "lines": [{"spoken": "硅谷格局正在变化", "html": '硅谷格局<span class="kw-gold">变化</span>'}],
                },
                {
                    "layout": "stat_hero",
                    "kicker": "算力",
                    "title_html": "数据中心投资攀升",
                    "data": {"stat_value": "100GW", "stat_label": "新增算力"},
                    "lines": [{"spoken": "基础设施投入加速", "html": "基础设施投入<b>加速</b>"}],
                },
                {
                    "layout": "poll_cta",
                    "kicker": "互动",
                    "title_html": "你怎么看这一轮竞争？",
                    "lines": [{"spoken": "欢迎留言讨论", "html": "欢迎留言<b>讨论</b>"}],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.dict(os.environ, {"DISABLE_LIVE_PHOTO_FETCH": "1"}),
                mock.patch.object(sv_builder, "_img_to_data_uri", return_value="data:image/jpeg;base64,AA=="),
            ):
                scenes, photos_uri, pairs = sv_builder.normalize_storyboard_scenes(legacy_spec, Path(td))
                self.assertEqual([s["layout"] for s in scenes], ["dual_cover", "hero_inset", "dual_outro"])
                self.assertGreaterEqual(len(photos_uri), 2)
                self.assertEqual(len(pairs), 3)
                self.assertIn("<b>变化</b>", pairs[0][0][1])

    def test_upload_to_gdrive_mime_and_directory_upload(self) -> None:
        self.assertEqual(upload_to_gdrive.guess_mime(Path("bgm.m4a")), "audio/mp4")
        self.assertEqual(upload_to_gdrive.guess_mime(Path("timeline.json")), "application/json")
        self.assertEqual(upload_to_gdrive.guess_mime(Path("video.mp4")), "video/mp4")

        with tempfile.TemporaryDirectory() as td:
            swap_dir = Path(td) / "_voice_swap"
            swap_dir.mkdir()
            (swap_dir / "manifest.json").write_text('{"schema_version": 1}', encoding="utf-8")
            (swap_dir / "timeline.json").write_text('{"total_duration": 10.0, "lines": []}', encoding="utf-8")
            (swap_dir / "bgm.m4a").write_bytes(b"fake-m4a")

            with (
                mock.patch.object(upload_to_gdrive, "ensure_subfolder", return_value="sub_folder_id") as mock_sub,
                mock.patch.object(
                    upload_to_gdrive,
                    "upload_file_resumable",
                    side_effect=lambda tok, p, fid: {"id": f"id_{p.name}", "name": p.name, "webViewLink": ""},
                ) as mock_up,
            ):
                uploaded = upload_to_gdrive.upload_directory("tok", swap_dir, "parent_id")
                mock_sub.assert_called_once_with("tok", "_voice_swap", "parent_id")
                self.assertEqual(mock_up.call_count, 3)
                self.assertEqual([item["name"] for item in uploaded], ["bgm.m4a", "manifest.json", "timeline.json"])

    def test_smart_trim_never_slices_mid_phrase_or_parenthesis(self) -> None:
        from src.storyboard import _parse_publish_copy, _smart_trim_cn, StorySlide

        # Regression: "马斯克辟谣传闻，黄仁勋转移股份：双雄年终审视" must NOT become "马斯克辟谣传闻，黄仁勋转移股份：双雄"
        t_trimmed = _smart_trim_cn("马斯克辟谣传闻，黄仁勋转移股份：双雄年终审视", 16)
        self.assertLessEqual(len(t_trimmed), 16)
        self.assertEqual(t_trimmed, "马斯克辟谣传闻，黄仁勋转移股份")
        self.assertFalse(t_trimmed.endswith("："))

        # Regression: "特斯拉门把手调查扩至370万辆，英伟达生态面临新考验" must NOT become "...生态面"
        sub_trimmed = _smart_trim_cn("特斯拉门把手调查扩至370万辆，英伟达生态面临新考验", 22)
        self.assertLessEqual(len(sub_trimmed), 22)
        self.assertEqual(sub_trimmed, "特斯拉门把手调查扩至370万辆")

        dummy_story = StorySlide(
            badge="01",
            title_lines=["马斯克否认传闻"],
            body="内容",
            metrics=[],
            footer="信源",
            theme="orbital",
            accent_rgb=(200, 40, 30),
            narration_lines=["口播"],
            headline="马斯克否认采购特权传闻",
        )
        pub = _parse_publish_copy(
            {
                "wechat_title": "马斯克辟谣传闻，黄仁勋转移股份：双雄年终审视",
                "wechat_cover_subtitle": "特斯拉门把手调查扩至370万辆，英伟达生态面临新考验",
                "wechat_description": "完整文案内容。#马斯克 #黄仁勋",
                "youtube_title": "测试标题 #Shorts",
                "youtube_description": "简介 #Shorts",
            },
            "2026-12-29",
            [dummy_story],
        )
        self.assertLessEqual(len(pub.wechat_title), 16)
        self.assertNotIn("：双雄", pub.wechat_title)
        self.assertNotIn("生态面", pub.wechat_cover_subtitle)

    def test_sv_ai_wechat_copy_never_slices_year_or_emits_raw_rss_prefixes(self) -> None:
        # Regression: "硅谷 AI 前沿每日情报（2026-12-29）#Shorts" must NEVER become "硅谷 AI 前沿每日情报（202"
        briefing = (
            "# 硅谷 AI 前沿每日情报 | 2026-12-29\n\n"
            "## 📌 今日核心速览 (30秒快读)\n"
            "- **OpenAI / Anthropic**：AI巨头被曝压缩安全测试 前员工指OpenAI放宽标准（来源：东方财富）\n"
            "- **OpenAI / Anthropic**：建议连夜卸载 Claude，这才叫 AI 安全（来源：爱范儿）\n"
            "- **OpenAI / Anthropic**：GPT-6.3 Astra发布，智能眼镜迎来新看点（来源：VR陀螺）\n"
        )
        title, desc = sv_pipeline.build_wechat_copy(
            "2026-12-29",
            briefing,
            {"title": "硅谷 AI 前沿每日情报（2026-12-29）#Shorts", "description": "desc"},
            None,
        )
        self.assertLessEqual(len(title), 16)
        self.assertNotIn("（202", title)
        self.assertNotIn("OpenAI / Anthropic：", desc)
        self.assertNotIn("（来源：", desc)
        self.assertNotIn("OpenAI…", desc)
        self.assertIn("#硅谷AI", desc)


if __name__ == "__main__":
    unittest.main()
