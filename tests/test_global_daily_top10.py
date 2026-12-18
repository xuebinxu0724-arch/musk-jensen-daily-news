import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import global_daily_top10_pipeline as pipeline


def _sample_pool():
    pool = {}
    for cat in ("tech", "finance", "geo"):
        pool[cat] = [
            {
                "category": cat,
                "title": f"{cat.upper()} sample headline {i}",
                "source": "TestWire",
                "published": "12月11日",
                "link": f"https://example.com/{cat}/{i}",
            }
            for i in range(1, 7)
        ]
    return pool


class TestGlobalDailyTop10Pipeline(unittest.TestCase):
    def test_strict_quotas_enforced_4_3_3(self):
        pool = _sample_pool()
        skewed = {
            "pulses": [{"label": "Test", "value": "10", "sub": "ok", "tone": "success"}],
            "items": [
                {
                    "rank": i,
                    "category": "tech",
                    "heat": 95 - i,
                    "title": f"Tech story {i}",
                    "summary": "Summary",
                    "metric": "M1",
                    "metricTone": "warning",
                    "impact": "Impact",
                    "signals": ["S1"],
                    "sources": [{"name": "TestWire", "url": f"https://example.com/t/{i}"}],
                }
                for i in range(1, 11)
            ],
        }
        norm = pipeline.normalize_report_data(
            skewed,
            pool,
            valid_categories=["tech", "finance", "geo"],
            strict_quotas={"tech": 4, "finance": 3, "geo": 3},
            report_date="2026-12-11",
        )
        self.assertEqual(len(norm["items"]), 10)
        self.assertEqual(len(norm["pulses"]), 4)
        counts = {"tech": 0, "finance": 0, "geo": 0}
        for it in norm["items"]:
            counts[it["category"]] += 1
        self.assertEqual(counts, {"tech": 4, "finance": 3, "geo": 3})

    def test_render_text_report_and_markdown_archive_contain_expected_sections(self):
        pool = _sample_pool()
        data = pipeline.build_deterministic_fallback(
            "2026-12-11",
            pool,
            {"tech": 4, "finance": 3, "geo": 3},
            ["tech", "finance", "geo"],
        )
        txt_out = pipeline.render_text_report(
            report_date="2026-12-11",
            weekday_zh="星期五",
            heading="全球热点新闻榜 Top 10 · 定制权重版",
            subtitle="测试副标题",
            impact_heading="影响点评",
            footer_left="测试页脚",
            category_meta={
                "tech": {"label": "科技/AI", "short": "科技/AI", "showPct": True},
                "finance": {"label": "财经市场", "short": "财经市场", "showPct": True},
                "geo": {"label": "地缘政治", "short": "地缘政治", "showPct": True},
            },
            data=data,
        )
        self.assertIn("【全球热点新闻榜 Top 10 · 定制权重版】", txt_out)
        self.assertIn("【今日核心脉搏】", txt_out)
        self.assertIn("科技/AI（4条 · 40%）", txt_out)
        self.assertIn("TECH sample headline 1", txt_out)
        self.assertIn("测试页脚", txt_out)

        md_out = pipeline.render_markdown_archive("2026-12-11", data, data)
        self.assertIn("# 全球热点双榜每日文本归档（2026-12-11 · 温哥华 09:00）", md_out)
        self.assertIn("## 一、全球热点新闻榜 Top 10", md_out)
        self.assertIn("## 二、全球社会热点新闻 Top 10", md_out)
        self.assertIn("TECH sample headline 1", md_out)

    def test_social_china_cap_enforced_max_2(self):
        social_pool = {
            "culture": [
                {
                    "category": "culture",
                    "title": f"Global cultural festival {i} in Europe",
                    "source": "BBC Culture",
                    "published": "12月14日",
                    "link": f"https://example.com/culture/{i}",
                }
                for i in range(1, 5)
            ],
            "health": [
                {
                    "category": "health",
                    "title": f"WHO global health update {i}",
                    "source": "Guardian Society",
                    "published": "12月14日",
                    "link": f"https://example.com/health/{i}",
                }
                for i in range(1, 5)
            ],
            "climate": [
                {
                    "category": "climate",
                    "title": f"Alps glacier retreat study {i}",
                    "source": "BBC Environment",
                    "published": "12月14日",
                    "link": f"https://example.com/climate/{i}",
                }
                for i in range(1, 5)
            ],
            "livelihood": [
                {
                    "category": "livelihood",
                    "title": f"UK rail commuter cost update {i}",
                    "source": "Guardian Life",
                    "published": "12月14日",
                    "link": f"https://example.com/livelihood/{i}",
                }
                for i in range(1, 5)
            ],
        }
        china_heavy = {
            "pulses": [{"label": "社会脉搏", "value": "10条", "sub": "测试", "tone": "neutral"}],
            "items": [
                {
                    "rank": i,
                    "category": "livelihood",
                    "region": "china",
                    "heat": 95 - i,
                    "title": f"北京与上海民生新政第{i}条",
                    "summary": "中国国内民生报道摘要",
                    "metric": "国内热点",
                    "metricTone": "warning",
                    "impact": "影响点评",
                    "signals": ["信号1"],
                    "sources": [{"name": "新华社", "url": f"https://example.com/cn/{i}"}],
                }
                for i in range(1, 7)
            ]
            + [
                {
                    "rank": 6 + i,
                    "category": "culture",
                    "region": "global",
                    "heat": 88 - i,
                    "title": f"International museum news {i}",
                    "summary": "Global report summary",
                    "metric": "Global",
                    "metricTone": "success",
                    "impact": "Global impact",
                    "signals": ["Signal 1"],
                    "sources": [{"name": "BBC", "url": f"https://example.com/global/{i}"}],
                }
                for i in range(1, 5)
            ],
        }
        norm = pipeline.normalize_report_data(
            china_heavy,
            social_pool,
            valid_categories=["culture", "health", "climate", "livelihood"],
            strict_quotas=None,
            report_date="2026-12-14",
            max_china_items=2,
        )
        self.assertEqual(len(norm["items"]), 10)
        china_count = sum(1 for it in norm["items"] if pipeline.is_china_item(it))
        self.assertLessEqual(china_count, 2)

    def test_count_chinese_titles_distinguishes_english_fallback(self):
        english_data = {
            "items": [{"title": f"English headline {i}"} for i in range(10)]
        }
        chinese_data = {
            "items": [{"title": f"全球热点新闻第{i}条"} for i in range(8)]
            + [{"title": "English item 1"}, {"title": "English item 2"}]
        }
        self.assertEqual(pipeline.count_chinese_titles(english_data), 0)
        self.assertEqual(pipeline.count_chinese_titles(chinese_data), 8)


if __name__ == "__main__":
    unittest.main()
