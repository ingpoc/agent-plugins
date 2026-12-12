"""Task labels are observable on every usage write."""
import os
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
from collector import usage_labels, grok_usage, cursor_runs  # noqa: E402
from collector import codex_usage  # noqa: E402


class ResolveTests(unittest.TestCase):
    def test_env_and_cwd_fill_labels(self):
        labels = usage_labels.resolve(
            environ={"OBSERVABILITY_TASK_KIND": "review", "OBSERVABILITY_PROJECT": "agent-plugins",
                     "OBSERVABILITY_BACKLOG_ID": "DO-19"},
            cwd="/tmp/unrelated",
        )
        self.assertEqual(labels, {"kind": "review", "project": "agent-plugins", "backlog_id": "DO-19"})

    def test_cwd_derives_project_and_backlog(self):
        labels = usage_labels.resolve(
            environ={},
            cwd="/Users/x/code/worktrees/agent-plugins/do-19-29-usage-capture",
            default_kind="job",
        )
        self.assertEqual(labels["kind"], "job")
        self.assertEqual(labels["project"], "agent-plugins")
        self.assertEqual(labels["backlog_id"], "DO-19")

    def test_unknown_when_nothing_matches(self):
        labels = usage_labels.resolve(environ={}, cwd="/")
        self.assertEqual(labels["kind"], "unknown")
        self.assertEqual(labels["backlog_id"], "unknown")
        # Bare filesystem roots do not invent a project name.
        self.assertIn(labels["project"], ("unknown", ""))


class GrokLabelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "usage.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_normalize_and_record_carry_labels(self):
        job = grok_usage.normalize(grok_usage_payload(), environ={
            "OBSERVABILITY_TASK_KIND": "job",
            "OBSERVABILITY_PROJECT": "agent-plugins",
            "OBSERVABILITY_BACKLOG_ID": "DO-19",
        })
        self.assertEqual(job["kind"], "job")
        self.assertEqual(job["project"], "agent-plugins")
        self.assertEqual(job["backlog_id"], "DO-19")
        grok_usage.record_job(self.db, job)
        stored = grok_usage.read_jobs(self.db)["per_job"][0]
        self.assertEqual(stored["backlog_id"], "DO-19")


def grok_usage_payload():
    return {
        "sessionId": "01a1a539-2d57-7440-b3ef-71915b6f0e8b",
        "updatedAt": "2026-12-02T03:00:00Z",
        "session": {
            "inputTokens": 100, "cachedReadTokens": 30, "cacheCreationTokens": 10,
            "outputTokens": 20, "reasoningTokens": 5, "totalTokens": 120,
            "costUsdTicks": 583800000, "primaryModelId": "grok-4.7-build",
        },
        "turns": [],
    }


class CursorLabelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "usage.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_hook_row_includes_labels(self):
        row = cursor_runs.hook_row({
            "hook_event_name": "sessionEnd",
            "session_id": "c6b62c6f-7ead-4fd6-9922-e952131177ff",
            "model_id": "gemini-4-neon-high",
            "workspace_roots": ["/Users/x/code/worktrees/agent-plugins/do-19-29-usage-capture"],
        }, environ={})
        self.assertEqual(row["project"], "agent-plugins")
        self.assertEqual(row["backlog_id"], "DO-19")
        self.assertEqual(row["kind"], "coding")


class CodexLabelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "usage.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_record_stores_labels_in_summary(self):
        summary = {
            "completed_turns": 1, "failed_turns": 0, "invalid_events": 0, "child_spawns": 0,
            "usage": {"input_tokens": 10, "cached_input_tokens": 2, "cache_write_input_tokens": 0,
                      "output_tokens": 3, "reasoning_output_tokens": 0},
            "thread_id": "27fbb6d1-08a3-45f3-b3af-bc40c16acd8b",
            "acceptance": "unknown", "cost": None,
        }
        codex_usage.record(self.db, summary["thread_id"], "coding", summary, labels={
            "kind": "coding", "project": "agent-plugins", "backlog_id": "DO-29",
        })
        import json, sqlite3
        raw = sqlite3.connect(self.db).execute(
            "SELECT summary FROM task_usage WHERE task_id = ?", (summary["thread_id"],)
        ).fetchone()[0]
        stored = json.loads(raw)
        self.assertEqual(stored["project"], "agent-plugins")
        self.assertEqual(stored["backlog_id"], "DO-29")
        self.assertEqual(stored["kind"], "coding")


class EnsureHooksTests(unittest.TestCase):
    def test_writes_durable_grok_and_codex_hooks(self):
        sys.path.insert(0, str(ROOT / "runtime"))
        import ensure_usage_hooks
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            result = ensure_usage_hooks.ensure(home=home)
            grok = home / ".grok/hooks/developer-observability-usage.json"
            codex = home / ".codex/hooks.json"
            self.assertTrue(grok.is_file())
            self.assertTrue(codex.is_file())
            self.assertIn("grok-hook", grok.read_text())
            self.assertIn("codex-hook", codex.read_text())
            self.assertEqual(result["status"], "ok")
            self.assertIn("cursor_agent_shim", result)


if __name__ == "__main__":
    unittest.main()
