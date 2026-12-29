"""Unit tests for the Musk & Jensen Huang daily news pipeline."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.config import AppConfig, CategoryConfig, FeedSource, load_config
from src.fetcher import (
    NewsItem,
    deduplicate_items,
    filter_recent_items,
    parse_feed_xml,
)
from src.gdrive_uploader import upload_report_to_gdrive
from src.mailer import markdown_to_html, send_email_report
from src.reporter import (
    README_END_MARKER,
    README_START_MARKER,
    render_report_markdown,
    save_report,
    update_readme_index,
)
from src.summarizer import resolve_ai_provider, summarize_news

SAMPLE_RSS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Google News</title>
    <item>
      <title>Tesla unveils next-gen Robotaxi update - TechCrunch</title>
      <link>https://example.com/tesla-1</link>
      <pubDate>Tue, 01 Dec 2026 08:00:00 GMT</pubDate>
      <source url="https://techcrunch.com">TechCrunch</source>
      <description>&lt;a href="https://example.com/tesla-1"&gt;Tesla unveils next-gen Robotaxi update&lt;/a&gt;</description>
    </item>
    <item>
      <title>Tesla unveils next-gen Robotaxi update - Reuters</title>
      <link>https://example.com/tesla-dup</link>
      <pubDate>Tue, 01 Dec 2026 07:30:00 GMT</pubDate>
      <source url="https://reuters.com">Reuters</source>
      <description>Duplicate story</description>
    </item>
    <item>
      <title>SpaceX Starship reaches orbit milestone</title>
      <link>https://example.com/spacex-1</link>
      <pubDate>Mon, 30 Nov 2026 12:00:00 GMT</pubDate>
      <description>Starship launch success</description>
    </item>
  </channel>
</rss>
"""

SAMPLE_ATOM_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>NVIDIA News</title>
  <entry>
    <title>Jensen Huang announces Rubin architecture roadmap</title>
    <link href="https://example.com/nvidia-1"/>
    <published>2026-12-01T06:00:00Z</published>
    <summary>&lt;p&gt;New AI GPU details.&lt;/p&gt;</summary>
  </entry>
</feed>
"""


def _make_config(**overrides) -> AppConfig:
    defaults = dict(
        timezone_offset_hours=8,
        lookback_hours=36,
        max_items_per_category=15,
        min_items_fallback=2,
        categories=[
            CategoryConfig(
                id="musk",
                name="马斯克及旗下公司",
                description="Elon Musk, Tesla, SpaceX, xAI",
                feeds=[FeedSource(label="Test Musk", tag="Tesla", url="https://example.com/rss")],
            ),
            CategoryConfig(
                id="jensen",
                name="黄仁勋及英伟达",
                description="Jensen Huang, NVIDIA",
                feeds=[FeedSource(label="Test NVIDIA", tag="NVIDIA", url="https://example.com/atom")],
            ),
        ],
        ai_provider="",
        gemini_api_key="",
        openai_api_key="",
        openai_base_url="https://api.openai.com/v1",
        ai_model="",
        smtp_host="",
        smtp_port=465,
        smtp_user="",
        smtp_pass="",
        email_to=[],
        email_from="",
        gdrive_folder_id="folder123",
        gdrive_webhook_url="",
        gdrive_webhook_secret="",
        gdrive_client_id="",
        gdrive_client_secret="",
        gdrive_refresh_token="",
        gdrive_upload_as_doc=False,
    )
    defaults.update(overrides)
    return AppConfig(**defaults)


class PipelineTests(unittest.TestCase):
    def test_load_default_sources_config(self) -> None:
        with patch.dict("os.environ", {"OPENAI_BASE_URL": "", "SMTP_PORT": ""}, clear=False):
            cfg = load_config()
        self.assertEqual(cfg.timezone_offset_hours, 8)
        self.assertEqual(cfg.openai_base_url, "https://api.openai.com/v1")
        self.assertEqual(cfg.smtp_port, 465)
        self.assertEqual([c.id for c in cfg.categories], ["musk", "jensen"])
        self.assertGreaterEqual(len(cfg.categories[0].feeds), 4)
        self.assertGreaterEqual(len(cfg.categories[1].feeds), 3)

    def test_parse_rss_and_dedup(self) -> None:
        cfg = _make_config()
        cat = cfg.categories[0]
        parsed = parse_feed_xml(SAMPLE_RSS_XML, cat, cat.feeds[0])
        self.assertEqual(len(parsed), 3)
        self.assertEqual(parsed[0].title, "Tesla unveils next-gen Robotaxi update")
        self.assertEqual(parsed[0].source, "TechCrunch")

        deduped = deduplicate_items(parsed)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0].link, "https://example.com/tesla-1")

    def test_parse_atom(self) -> None:
        cfg = _make_config()
        cat = cfg.categories[1]
        parsed = parse_feed_xml(SAMPLE_ATOM_XML, cat, cat.feeds[0])
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].title, "Jensen Huang announces Rubin architecture roadmap")
        self.assertEqual(parsed[0].snippet, "New AI GPU details.")

    def test_filter_recent_with_fallback(self) -> None:
        now = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        old_item = NewsItem(
            category_id="musk",
            category_name="马斯克及旗下公司",
            tag="Tesla",
            title="Older story",
            link="https://example.com/old",
            source="News",
            published=now - timedelta(hours=72),
            snippet="",
        )
        fresh_item = NewsItem(
            category_id="musk",
            category_name="马斯克及旗下公司",
            tag="Tesla",
            title="Fresh story",
            link="https://example.com/fresh",
            source="News",
            published=now - timedelta(hours=2),
            snippet="",
        )
        # Only 1 fresh item < min_fallback=2 -> keeps both
        res = filter_recent_items([fresh_item, old_item], now, 24, max_items=10, min_fallback=2)
        self.assertEqual(len(res), 2)

        # With min_fallback=1 -> keeps only fresh item
        res2 = filter_recent_items([fresh_item, old_item], now, 24, max_items=10, min_fallback=1)
        self.assertEqual(len(res2), 1)
        self.assertEqual(res2[0].title, "Fresh story")

    def test_summarizer_fallback_and_gemini(self) -> None:
        cfg = _make_config()
        item = NewsItem(
            category_id="musk",
            category_name="马斯克及旗下公司",
            tag="SpaceX",
            title="Starship test flight",
            link="https://example.com/s",
            source="SpaceNews",
            published=datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc),
            snippet="",
        )
        news = {"musk": [item], "jensen": []}

        # No API key -> fallback
        summary, engine = summarize_news(news, cfg, report_date="2026-12-01")
        self.assertIn("Fallback", engine)
        self.assertIn("Starship test flight", summary)

        # Gemini API mocked (including 503 retry recovery)
        cfg_gemini = _make_config(gemini_api_key="fake-key")
        self.assertEqual(resolve_ai_provider(cfg_gemini)[0], "gemini")
        fake_resp = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": "## 今日核心要点\n- 测试摘要"}]}}]}
        ).encode("utf-8")
        cm = MagicMock()
        cm.__enter__.return_value = io.BytesIO(fake_resp)
        err_503 = urllib.error.HTTPError(
            url="https://example.com",
            code=503,
            msg="Service Unavailable",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b'{"error": {"code": 503}}'),
        )
        with (
            patch("urllib.request.urlopen", side_effect=[err_503, cm]) as mock_open,
            patch("time.sleep") as mock_sleep,
        ):
            summary2, engine2 = summarize_news(news, cfg_gemini, report_date="2026-12-01")
        self.assertIn("Gemini", engine2)
        self.assertIn("测试摘要", summary2)
        self.assertEqual(mock_open.call_count, 2)
        mock_sleep.assert_called_once()

    def test_reporter_and_readme_index(self) -> None:
        cfg = _make_config()
        now = datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc)
        md = render_report_markdown(
            report_date="2026-12-01",
            generated_at=now,
            summary_md="## 今日核心要点\n- 要点 1",
            ai_engine="Gemini (gemini-2.5-flash)",
            news_by_category={"musk": [], "jensen": []},
            config=cfg,
        )
        self.assertIn("马斯克 & 黄仁勋 每日动态简报（2026-12-01）", md)
        self.assertIn("2026-12-01 09:00 UTC+8", md)
        self.assertIn("## 附录：当日抓取原始资讯列表", md)

        md_fallback = render_report_markdown(
            report_date="2026-12-01",
            generated_at=now,
            summary_md="## 马斯克及旗下公司\n- 条目",
            ai_engine="Fallback (RSS)",
            news_by_category={"musk": [], "jensen": []},
            config=cfg,
        )
        self.assertNotIn("## 附录：当日抓取原始资讯列表", md_fallback)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reports_dir = root / "reports"
            readme = root / "README.md"
            readme.write_text(
                f"# Title\n{README_START_MARKER}\nold\n{README_END_MARKER}\n",
                encoding="utf-8",
            )
            saved = save_report("2026-12-01", md, reports_dir=reports_dir)
            self.assertTrue(saved.exists())
            updated = update_readme_index(readme_path=readme, reports_dir=reports_dir)
            self.assertTrue(updated)
            self.assertIn("[2026-12-01 每日简报](reports/2026-12-01.md)", readme.read_text("utf-8"))

    def test_mailer_html_and_smtp(self) -> None:
        html_out = markdown_to_html("# 标题\n\n- **重点** [链接](https://example.com)\n")
        self.assertIn("<h1", html_out)
        self.assertIn("<strong>重点</strong>", html_out)
        self.assertIn('href="https://example.com"', html_out)

        # Missing SMTP config skips gracefully
        cfg_empty = _make_config()
        self.assertFalse(send_email_report("Test", "# Hi", cfg_empty))

        # Valid SSL SMTP mocked
        cfg_smtp = _make_config(
            smtp_host="smtp.example.com",
            smtp_port=465,
            smtp_user="bot@example.com",
            smtp_pass="secret",
            email_to=["user@example.com"],
        )
        with patch("smtplib.SMTP_SSL") as mock_ssl:
            sent = send_email_report("日报标题", "# 内容", cfg_smtp)
        self.assertTrue(sent)
        mock_ssl.assert_called_once()

    def test_gdrive_uploader_modes(self) -> None:
        # Unconfigured -> skips gracefully
        self.assertFalse(upload_report_to_gdrive("test.md", "# hi", _make_config()))

        # Webhook mode
        cfg_wh = _make_config(
            gdrive_webhook_url="https://script.google.com/macros/s/fake/exec",
            gdrive_webhook_secret="sec",
        )
        cm = MagicMock()
        cm.__enter__.return_value = io.BytesIO(b'{"ok": true, "fileId": "abc"}')
        fake_opener = MagicMock()
        fake_opener.open.return_value = cm
        with patch("urllib.request.build_opener", return_value=fake_opener):
            ok = upload_report_to_gdrive("2026-12-01.md", "# content", cfg_wh)
        self.assertTrue(ok)
        fake_opener.open.assert_called_once()

        # OAuth2 mode
        cfg_oauth = _make_config(
            gdrive_client_id="cid",
            gdrive_client_secret="csec",
            gdrive_refresh_token="rtok",
            gdrive_folder_id="folder123",
        )
        responses = [
            io.BytesIO(b'{"access_token": "tok123"}'),
            io.BytesIO(b'{"files": []}'),
            io.BytesIO(b'{"id": "newfile", "name": "2026-12-01.md"}'),
        ]
        cms = []
        for buf in responses:
            m = MagicMock()
            m.__enter__.return_value = buf
            cms.append(m)
        with patch("urllib.request.urlopen", side_effect=cms) as mock_open2:
            ok2 = upload_report_to_gdrive("2026-12-01.md", "# content", cfg_oauth)
        self.assertTrue(ok2)
        self.assertEqual(mock_open2.call_count, 3)

    def test_storyboard_and_video_helpers(self) -> None:
        from src.storyboard import build_fallback_storyboard, generate_storyboard
        from src.video_generator import (
            compose_studio_bgm_midi,
            format_ass_time,
            write_ass_subtitles,
        )

        cfg = _make_config()
        sb = build_fallback_storyboard("2026-12-01", {"musk": [], "jensen": []})
        self.assertEqual(len(sb.stories), 3)
        self.assertEqual(sb.date_dot, "2026.12.01")

        # AI JSON storyboard parsing mocked
        fake_json = json.dumps(
            {
                "cover_tags": ["01 算力上星", "02 帝国整合", "03 国会听证"],
                "cover_narration": ["12月1日科技简报", "30秒速览最新动态"],
                "stories": [
                    {
                        "badge": "01 · 算力上星",
                        "title_lines": ["英伟达携手SpaceX", "发布太空超算"],
                        "body": "双方联合发布太空级AI超算系统。",
                        "metrics": [["项目", "Kyber"], ["芯片", "Rubin"]],
                        "footer": "来源：NVIDIA",
                        "theme": "orbital",
                        "narration_lines": ["第一条，算力上星", "英伟达携手SpaceX"],
                    },
                    {
                        "badge": "02 · 马斯克",
                        "title_lines": ["商业帝国整合", "机器人扩产"],
                        "body": "特斯拉加码人形机器人量产。",
                        "metrics": [["焦点", "Tesla"], ["动作", "机床收购"]],
                        "footer": "来源：WSJ",
                        "theme": "robotics",
                        "narration_lines": ["第二条，马斯克动态"],
                    },
                    {
                        "badge": "03 · 黄仁勋",
                        "title_lines": ["国会闭门听证", "生态再扩张"],
                        "body": "黄仁勋出席国会闭门听证会。",
                        "metrics": [["华盛顿", "闭门作证"], ["合作", "Cerebras"]],
                        "footer": "来源：Bloomberg",
                        "theme": "datacenter",
                        "narration_lines": ["第三条，黄仁勋动态"],
                    },
                ],
                "outro_headline": "算力上星 × 监管",
                "outro_quote": "两大巨头正重塑全球AI算力格局。",
                "outro_narration": ["每天上午九点，简报自动送达"],
            },
            ensure_ascii=False,
        )
        cfg_gemini = _make_config(gemini_api_key="fake-key")
        with patch(
            "src.storyboard.call_gemini_with_fallback",
            return_value=(fake_json, "gemini-flash-lite-latest"),
        ):
            sb_ai = generate_storyboard("2026-12-01", "## 简报", {"musk": [], "jensen": []}, cfg_gemini)
        self.assertEqual(sb_ai.stories[0].badge, "01 · 算力上星")
        self.assertEqual(sb_ai.stories[1].theme, "robotics")

        # Video URL included in Markdown report
        now = datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc)
        md_vid = render_report_markdown(
            report_date="2026-12-01",
            generated_at=now,
            summary_md="## 要点",
            ai_engine="Gemini",
            news_by_category={"musk": [], "jensen": []},
            config=cfg,
            video_url="https://example.com/2026-12-01.mp4",
        )
        self.assertIn("https://example.com/2026-12-01.mp4", md_vid)

        # MIDI composer and ASS subtitles
        self.assertEqual(format_ass_time(65.43), "0:01:05.43")
        with tempfile.TemporaryDirectory() as tmp:
            midi = compose_studio_bgm_midi(Path(tmp) / "bgm.mid", duration_sec=10.0)
            self.assertTrue(midi.read_bytes().startswith(b"MThd"))
            ass = Path(tmp) / "sub.ass"
            write_ass_subtitles([(0.5, 2.5, "12月1日科技简报")], ass)
            self.assertIn("12月1日科技简报", ass.read_text(encoding="utf-8"))

    def test_youtube_uploader_and_wechat_notifier(self) -> None:
        from src.storyboard import PublishCopy
        from src.wechat_notifier import send_wechat_publish_reminder
        from src.youtube_uploader import upload_to_youtube_shorts

        pub = PublishCopy(
            wechat_title="英伟达联手SpaceX",
            wechat_cover_subtitle="12月4日 · 马斯克与黄仁勋",
            wechat_description="今日核心动态速览\n#马斯克 #黄仁勋 #英伟达",
            youtube_title="12月4日科技简报 #Shorts",
            youtube_description="每日 AI 动态 #Shorts",
            youtube_tags=["马斯克", "NVIDIA", "Shorts"],
        )

        # Unconfigured -> both skip gracefully
        cfg_empty = _make_config()
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "test.mp4"
            mp4.write_bytes(b"fake-mp4-data")
            self.assertIsNone(upload_to_youtube_shorts(mp4, pub, cfg_empty))
            self.assertFalse(send_wechat_publish_reminder("2026-12-04", pub, cfg_empty))

            # Mocked YouTube OAuth + Resumable Upload
            cfg_yt = _make_config(
                youtube_client_id="yt_cid",
                youtube_client_secret="yt_csec",
                youtube_refresh_token="yt_rtok",
                youtube_privacy_status="unlisted",
            )
            resp_token = MagicMock()
            resp_token.__enter__.return_value = io.BytesIO(b'{"access_token": "yt_tok"}')

            resp_init = MagicMock()
            init_inner = MagicMock()
            init_inner.headers = {"Location": "https://upload.example.com/session123"}
            resp_init.__enter__.return_value = init_inner

            resp_put = MagicMock()
            resp_put.__enter__.return_value = io.BytesIO(b'{"id": "abc123XYZ"}')

            with patch(
                "urllib.request.urlopen",
                side_effect=[resp_token, resp_init, resp_put],
            ):
                yt_res = upload_to_youtube_shorts(mp4, pub, cfg_yt)
            self.assertIsNotNone(yt_res)
            assert yt_res is not None
            self.assertEqual(yt_res.shorts_url, "https://www.youtube.com/shorts/abc123XYZ")
            self.assertEqual(yt_res.privacy_status, "unlisted")

        # Mocked ServerChan + WeCom push
        cfg_wx = _make_config(
            serverchan_sendkey="SCT123",
            wecom_webhook_url="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=fake",
        )
        r_sc = MagicMock()
        r_sc.__enter__.return_value = io.BytesIO(b'{"code": 0}')
        r_wc = MagicMock()
        r_wc.__enter__.return_value = io.BytesIO(b'{"errcode": 0}')
        with patch("urllib.request.urlopen", side_effect=[r_sc, r_wc]) as mock_wx:
            sent = send_wechat_publish_reminder(
                "2026-12-04",
                pub,
                cfg_wx,
                video_url="https://example.com/v.mp4",
                cover_url="https://example.com/c.jpg",
                youtube_url="https://www.youtube.com/shorts/abc123XYZ",
            )
        self.assertTrue(sent)
        self.assertEqual(mock_wx.call_count, 2)

        # HTML email renders fenced code blocks cleanly
        html_out = markdown_to_html("## 素材\n```text\n第一行\n#标签\n```\n")
        self.assertIn("<pre ", html_out)
        self.assertIn("#标签", html_out)

    def test_summarizer_timeout_fallback(self) -> None:
        cfg_gemini = _make_config(gemini_api_key="fake-key")
        item = NewsItem(
            category_id="musk",
            category_name="马斯克及旗下公司",
            tag="SpaceX",
            title="Starship test flight",
            link="https://example.com/s",
            source="SpaceNews",
            published=datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc),
            snippet="",
        )
        news = {"musk": [item], "jensen": []}
        with patch("src.summarizer.call_gemini_with_fallback", side_effect=TimeoutError("read timed out")):
            summary, engine = summarize_news(news, cfg_gemini, report_date="2026-12-08")
        self.assertIn("Fallback", engine)
        self.assertIn("Starship test flight", summary)

    def test_gdrive_media_resumable_upload(self) -> None:
        from src.gdrive_uploader import upload_daily_media_to_gdrive

        cfg_oauth = _make_config(
            gdrive_client_id="cid",
            gdrive_client_secret="csec",
            gdrive_refresh_token="rtok",
            gdrive_folder_id="folder123",
        )
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "video.mp4"
            jpg = Path(tmp) / "cover.jpg"
            mp4.write_bytes(b"mp4-bytes")
            jpg.write_bytes(b"jpg-bytes")

            # Unconfigured skips cleanly
            self.assertEqual(upload_daily_media_to_gdrive([(mp4, "v.mp4")], _make_config()), 0)

            # First file new (POST), second file existing (PATCH)
            r_tok = MagicMock()
            r_tok.__enter__.return_value = io.BytesIO(b'{"access_token": "tok123"}')

            r_find1 = MagicMock()
            r_find1.__enter__.return_value = io.BytesIO(b'{"files": []}')
            r_init1 = MagicMock()
            init1_inner = MagicMock()
            init1_inner.headers = {"Location": "https://upload.example.com/u1"}
            r_init1.__enter__.return_value = init1_inner
            r_put1 = MagicMock()
            r_put1.__enter__.return_value = io.BytesIO(b'{"id": "f1", "name": "v.mp4"}')

            r_find2 = MagicMock()
            r_find2.__enter__.return_value = io.BytesIO(b'{"files": [{"id": "old2", "name": "c.jpg"}]}')
            r_init2 = MagicMock()
            init2_inner = MagicMock()
            init2_inner.headers = {"Location": "https://upload.example.com/u2"}
            r_init2.__enter__.return_value = init2_inner
            r_put2 = MagicMock()
            r_put2.__enter__.return_value = io.BytesIO(b'{"id": "old2", "name": "c.jpg"}')

            with patch(
                "urllib.request.urlopen",
                side_effect=[r_tok, r_find1, r_init1, r_put1, r_find2, r_init2, r_put2],
            ) as mock_open:
                count = upload_daily_media_to_gdrive([(mp4, "v.mp4"), (jpg, "c.jpg")], cfg_oauth)
            self.assertEqual(count, 2)
            self.assertEqual(mock_open.call_count, 7)
            self.assertEqual(mock_open.call_args_list[2].args[0].get_method(), "POST")
            self.assertEqual(mock_open.call_args_list[5].args[0].get_method(), "PATCH")

    def test_gdrive_daily_subfolder_creation(self) -> None:
        cfg_oauth = _make_config(
            gdrive_client_id="cid",
            gdrive_client_secret="csec",
            gdrive_refresh_token="rtok",
            gdrive_folder_id="root_folder",
        )
        r_tok = MagicMock()
        r_tok.__enter__.return_value = io.BytesIO(b'{"access_token": "tok123"}')
        r_find_dir = MagicMock()
        r_find_dir.__enter__.return_value = io.BytesIO(b'{"files": []}')
        r_mkdir = MagicMock()
        r_mkdir.__enter__.return_value = io.BytesIO(b'{"id": "date_dir_15", "name": "2026-12-15"}')
        r_find_file = MagicMock()
        r_find_file.__enter__.return_value = io.BytesIO(b'{"files": []}')
        r_upload = MagicMock()
        r_upload.__enter__.return_value = io.BytesIO(b'{"id": "f99", "name": "2026-12-15.md"}')

        with patch(
            "urllib.request.urlopen",
            side_effect=[r_tok, r_find_dir, r_mkdir, r_find_file, r_upload],
        ) as mock_open:
            ok = upload_report_to_gdrive("2026-12-15.md", "# hi", cfg_oauth, subfolder="2026-12-15")
        self.assertTrue(ok)
        self.assertEqual(mock_open.call_count, 5)
        mkdir_body = json.loads(mock_open.call_args_list[2].args[0].data.decode("utf-8"))
        self.assertEqual(mkdir_body["name"], "2026-12-15")
        self.assertEqual(mkdir_body["parents"], ["root_folder"])
        upload_body = mock_open.call_args_list[4].args[0].data.decode("utf-8")
        self.assertIn("date_dir_15", upload_body)

    def test_editorial_video_renderer_and_subtitle_toggle(self) -> None:
        from src.storyboard import build_fallback_storyboard, sanitize_subtitle_html
        from src.video_generator import (
            _day_of_year_vol,
            _format_cover_title_html,
            _is_acceptable_wikimedia_title,
            _should_burn_subtitles,
            render_daily_video,
        )

        # Version A editorial subtitle bar is enabled by default, and can be disabled via BURN_SUBTITLES=false
        with patch.dict("os.environ", {"BURN_SUBTITLES": ""}, clear=False):
            self.assertTrue(_should_burn_subtitles())
        with patch.dict("os.environ", {"BURN_SUBTITLES": "false"}, clear=False):
            self.assertFalse(_should_burn_subtitles())
        with patch.dict("os.environ", {"BURN_SUBTITLES": "true"}, clear=False):
            self.assertTrue(_should_burn_subtitles())
        self.assertFalse(_should_burn_subtitles(explicit=False))
        self.assertTrue(_should_burn_subtitles(explicit=True))

        # Subtitle sanitizer preserves <b>...</b> and escapes unsafe markup
        self.assertEqual(
            sanitize_subtitle_html("<b>SpaceX</b> <script>x</script> 进展"),
            "<b>SpaceX</b> x 进展",
        )
        self.assertEqual(_day_of_year_vol("2026-12-29"), "VOL.363")
        self.assertIn('<span class="hl">', _format_cover_title_html("SpaceX 芯片联手：英伟达迎大考"))
        self.assertTrue(_is_acceptable_wikimedia_title("File:SpaceX Falcon 9 launch.jpg"))
        self.assertFalse(_is_acceptable_wikimedia_title("File:Elon Musk caricature.png"))
        self.assertFalse(_is_acceptable_wikimedia_title("File:NVIDIA H100 (极客湾Geekerwan).png"))

        sb = build_fallback_storyboard("2026-12-20", {"musk": [], "jensen": []})
        captured_cmds: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs) -> None:
            captured_cmds.append(cmd)
            Path(cmd[-1]).write_bytes(b"fake-mp4")

        with tempfile.TemporaryDirectory() as tmp:
            out_mp4 = Path(tmp) / "out.mp4"
            with (
                patch("shutil.which", return_value="/usr/bin/ffmpeg"),
                patch("src.video_generator._find_chrome", return_value="/usr/bin/google-chrome"),
                patch(
                    "src.video_generator.build_editorial_scenes_spec",
                    return_value=(
                        [{"num": "01", "layout": "dual_cover", "photo_main": "musk", "photo_alt": "jensen"}],
                        {"musk": "data:image/jpeg;base64,AA==", "jensen": "data:image/jpeg;base64,AA=="},
                        [[("测试", "<b>测试</b>")]],
                    ),
                ),
                patch(
                    "src.video_generator._build_editorial_timeline_and_voice",
                    return_value=(Path(tmp) / "voice.wav", [(0.0, 4.0)], [{"start": 0.3, "end": 2.0, "html": "<b>测试</b>"}], 4.0),
                ),
                patch("src.video_generator._render_bgm_wav", return_value=None),
                patch("src.video_generator._mix_audio", return_value=Path(tmp) / "mixed.m4a"),
                patch("src.video_generator._make_grain_data_uri", return_value="data:image/png;base64,AA=="),
                patch("src.video_generator._render_frame_chunk") as mock_render_chunk,
                patch("subprocess.run", side_effect=fake_run),
            ):
                render_daily_video(sb, out_mp4, burn_subtitles=False, workers=1)
            mock_render_chunk.assert_called_once()
            self.assertEqual(len(captured_cmds), 1)
            self.assertIn("libx264", captured_cmds[0])


if __name__ == "__main__":
    unittest.main()
