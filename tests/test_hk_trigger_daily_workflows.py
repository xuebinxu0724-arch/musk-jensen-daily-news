import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import hk_trigger_daily_workflows as trigger


class TestHKTriggerDailyWorkflows(unittest.TestCase):
    def test_load_env_file_parses_pat_and_ignores_comments(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("# comment\nGH_PAT='github_pat_test_123'\nOTHER=abc\n", encoding="utf-8")
            parsed = trigger.load_env_file(env_path)
            self.assertEqual(parsed["GH_PAT"], "github_pat_test_123")
            self.assertEqual(parsed["OTHER"], "abc")

    def test_trigger_skips_when_archive_exists(self):
        calls = []

        def fake_req(method, path, token, payload=None, **kwargs):
            calls.append((method, path, payload))
            if "/contents/reports/2026-12-21.md" in path:
                return 200, '{"name":"2026-12-21.md"}'
            raise AssertionError(f"Unexpected call: {method} {path}")

        with mock.patch.object(trigger, "github_request", side_effect=fake_req):
            result = trigger.trigger_workflow("daily-news", token="tok", report_date="2026-12-21")

        self.assertEqual(result, "skipped_archived")
        self.assertEqual(len(calls), 1)

    def test_trigger_skips_when_active_run_exists(self):
        calls = []

        def fake_req(method, path, token, payload=None, **kwargs):
            calls.append((method, path, payload))
            if "/contents/" in path:
                return 404, '{"message":"Not Found"}'
            if "/actions/workflows/silicon-valley-ai-daily.yml/runs" in path:
                return 200, json.dumps({"workflow_runs": [{"id": 999, "status": "in_progress"}]})
            raise AssertionError(f"Unexpected call: {method} {path}")

        with mock.patch.object(trigger, "github_request", side_effect=fake_req):
            result = trigger.trigger_workflow("silicon-valley-ai", token="tok", report_date="2026-12-21")

        self.assertEqual(result, "skipped_active")
        self.assertEqual(len(calls), 2)

    def test_trigger_dispatches_with_expected_inputs(self):
        dispatches = []

        def fake_req(method, path, token, payload=None, **kwargs):
            if "/contents/" in path:
                return 404, '{"message":"Not Found"}'
            if "/runs?" in path:
                return 200, json.dumps({"workflow_runs": [{"id": 100, "status": "completed"}]})
            if path.endswith("/dispatches"):
                dispatches.append((method, path, payload))
                return 204, ""
            raise AssertionError(f"Unexpected call: {method} {path}")

        with mock.patch.object(trigger, "github_request", side_effect=fake_req):
            res1 = trigger.trigger_workflow("daily-news", token="tok", report_date="2026-12-22")
            res2 = trigger.trigger_workflow("global-top10", token="tok", report_date="2026-12-22")

        self.assertEqual(res1, "dispatched")
        self.assertEqual(res2, "dispatched")
        self.assertEqual(
            dispatches[0],
            (
                "POST",
                "/repos/xuebinxu0724-arch/musk-jensen-daily-news/actions/workflows/daily-news.yml/dispatches",
                {"ref": "main", "inputs": {"date": "2026-12-22"}},
            ),
        )
        self.assertEqual(
            dispatches[1],
            (
                "POST",
                "/repos/xuebinxu0724-arch/musk-jensen-daily-news/actions/workflows/global-daily-top10.yml/dispatches",
                {"ref": "main", "inputs": {"report_date": "2026-12-22"}},
            ),
        )

    def test_check_token_and_workflows_verifies_all_three(self):
        fake_body = json.dumps(
            {
                "workflows": [
                    {"path": ".github/workflows/daily-news.yml", "state": "active"},
                    {"path": ".github/workflows/silicon-valley-ai-daily.yml", "state": "active"},
                    {"path": ".github/workflows/global-daily-top10.yml", "state": "active"},
                ]
            }
        )
        with mock.patch.object(trigger, "github_request", return_value=(200, fake_body)):
            self.assertTrue(trigger.check_token_and_workflows("tok"))


if __name__ == "__main__":
    unittest.main()
