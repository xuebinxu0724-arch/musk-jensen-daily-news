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

    def test_render_interactive_html_contains_expected_sections(self):
        pool = _sample_pool()
        data = pipeline.build_deterministic_fallback(
            "2026-12-11",
            pool,
            {"tech": 4, "finance": 3, "geo": 3},
            ["tech", "finance", "geo"],
        )
        html_out = pipeline.render_interactive_html(
            report_date="2026-12-11",
            weekday_zh="星期五",
            page_title="全球每日热点新闻榜 Top 10",
            badge_text="全球每日热点 · 定制权重版",
            heading="全球热点新闻榜 Top 10",
            subtitle="测试副标题",
            bar_label="今日权重分布",
            impact_heading="影响点评",
            group_btn_label="按领域分组",
            footer_left="测试页脚",
            category_meta={
                "tech": {"label": "科技 / AI", "short": "科技/AI", "colorVar": "--chart-1", "showPct": True},
                "finance": {"label": "财经市场", "short": "财经", "colorVar": "--chart-2", "showPct": True},
                "geo": {"label": "地缘政治", "short": "地缘政治", "colorVar": "--chart-3", "showPct": True},
            },
            data=data,
            include_standalone_theme=True,
        )
        self.assertIn("<!DOCTYPE html>", html_out)
        self.assertIn("全球热点新闻榜 Top 10", html_out)
        self.assertIn("prefers-color-scheme: dark", html_out)
        self.assertIn("TECH sample headline 1", html_out)


if __name__ == "__main__":
    unittest.main()
