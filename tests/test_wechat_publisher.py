"""Unit tests for the local WeChat Channels publisher helper."""

from __future__ import annotations

import unittest

from scripts.publish_wechat_channels import (
    extract_hashtags,
    format_wechat_short_title,
    parse_musk_wechat_copy,
    parse_sv_ai_meta,
    release_asset_urls,
)


class WeChatPublisherTests(unittest.TestCase):
    def test_format_wechat_short_title(self) -> None:
        self.assertEqual(
            format_wechat_short_title("AI产出刚超人类，400人实测交卷却加0？今天看清真相 #Shorts"),
            "AI产出刚超人类，400人实测交",
        )
        self.assertLessEqual(len(format_wechat_short_title("超长标题" * 10)), 16)
        self.assertEqual(format_wechat_short_title("太短", fallback="每日科技前沿简报"), "每日科技前沿简报")
        self.assertNotIn("#", format_wechat_short_title("英伟达发布新架构 #NVIDIA #AI"))

    def test_parse_musk_wechat_copy(self) -> None:
        sample = """=== 微信视频号一键发布素材（2026-12-09） ===

【短标题 / 封面大字】
马斯克xAI与英伟达Rubin新动向

【正文描述 + 话题标签（直接全选复制粘贴到视频号发布框）】
【12月9日科技简报】45秒速览今日全球科技核心动态：
1️⃣ 特斯拉 Robotaxi 推进新城市路测
2️⃣ 英伟达 Rubin 架构供应链曝光
#马斯克 #黄仁勋 #英伟达 #特斯拉 #AI前沿

【今日 MP4 视频直链】
https://example.com/video.mp4
"""
        short_title, desc, tags = parse_musk_wechat_copy(sample, "2026-12-09")
        self.assertEqual(short_title, "马斯克xAI与英伟达Rubin新")
        self.assertIn("特斯拉 Robotaxi", desc)
        self.assertNotIn("今日 MP4 视频直链", desc)
        self.assertEqual(tags, ["马斯克", "黄仁勋", "英伟达", "特斯拉", "AI前沿"])

    def test_parse_sv_ai_meta(self) -> None:
        meta = {
            "title": "AI产出刚超人类，400人实测却加0？ #Shorts",
            "description": "【硅谷 AI 前沿每日情报 | 2026-12-09】\n核心摘要内容。\n\n#AI新闻 #硅谷AI #Shorts",
            "tags": ["AI新闻", "硅谷AI", "OpenAI", "Shorts"],
        }
        short_title, desc, tags = parse_sv_ai_meta(meta, "2026-12-09")
        self.assertGreaterEqual(len(short_title), 6)
        self.assertLessEqual(len(short_title), 16)
        self.assertNotIn("#Shorts", desc)
        self.assertNotIn("Shorts", tags)
        self.assertIn("AI新闻", tags)

    def test_extract_hashtags_and_urls(self) -> None:
        self.assertEqual(extract_hashtags("内容 #AI #Shorts #AI #马斯克"), ["AI", "马斯克"])
        musk_urls = release_asset_urls("musk", "2026-12-09")
        self.assertTrue(musk_urls["video"].endswith("/daily-videos/2026-12-09-daily-briefing.mp4"))
        self.assertTrue(musk_urls["copy"].endswith("/daily-videos/2026-12-09-wechat-copy.txt"))

        sv_urls = release_asset_urls("sv-ai", "2026-12-09")
        self.assertTrue(
            sv_urls["video"].endswith("/silicon-valley-ai-daily/silicon_valley_ai_daily_2026-12-09.mp4")
        )
        self.assertTrue(
            sv_urls["meta"].endswith("/silicon-valley-ai-daily/silicon_valley_ai_daily_2026-12-09_meta.json")
        )


if __name__ == "__main__":
    unittest.main()
