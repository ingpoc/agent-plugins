"""Cache-hit rate and per-job budgets are computed from labeled usage rows."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
from collector import usage_efficiency, grok_usage  # noqa: E402


class RateTests(unittest.TestCase):
    def test_cache_hit_rate_is_read_over_total_input(self):
        tokens = {"uncached_input": 60, "cache_read": 30, "cache_write": 10, "output": 5, "total": 105}
        self.assertEqual(usage_efficiency.cache_hit_rate(tokens), 0.3)
        self.assertEqual(usage_efficiency.total_input_tokens(tokens), 100)

    def test_incomplete_tokens_yield_no_rate(self):
        self.assertIsNone(usage_efficiency.cache_hit_rate({"uncached_input": 1}))
        self.assertIsNone(usage_efficiency.cache_hit_rate({
            "input_tokens": 10, "cached_input_tokens": 20,
        }))  # cache_read > total input


class SummarizeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "usage.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_harness_rate_and_budget_from_labeled_grok_job(self):
        job = grok_usage.normalize({
            "sessionId": "01a1a539-2d57-7440-b3ef-71915b6f0e8b",
            "updatedAt": "2026-12-02T03:00:00Z",
            "session": {
                "inputTokens": 100, "cachedReadTokens": 40, "cacheCreationTokens": 0,
                "outputTokens": 10, "reasoningTokens": 2, "totalTokens": 110,
                "costUsdTicks": 100000000, "primaryModelId": "grok-4.7-build",
            },
            "turns": [],
            "kind": "job", "project": "agent-plugins", "backlog_id": "DO-30",
        })
        grok_usage.record_job(self.db, job)
        result = usage_efficiency.summarize(self.db, budgets={"job": 50})
        harness = {row["harness"]: row for row in result["cache_hit_rate_per_harness"]}
        self.assertEqual(harness["grok-build"]["cache_hit_rate"], 0.4)
        self.assertEqual(harness["grok-build"]["cache_read_tokens"], 40)
        self.assertEqual(harness["grok-build"]["total_input_tokens"], 100)
        budget = result["per_job_budgets"][0]
        self.assertTrue(budget["over_budget"])
        self.assertEqual(budget["backlog_id"], "DO-30")
        self.assertEqual(budget["budget"], 50)


if __name__ == "__main__":
    unittest.main()
