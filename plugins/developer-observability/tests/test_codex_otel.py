"""Codex OTLP → task_usage: fixtures, idempotency, config merge, content redaction."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(ROOT / "runtime" / "collector"))

import codex_otel  # noqa: E402
import ensure_codex_otel  # noqa: E402

CONV = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
TURN = "turn-1"


def metrics_fixture(conversation=CONV, turn=TURN, tokens=None):
    tokens = tokens or {"input": 10, "cached_input": 4, "output": 3, "reasoning_output": 2}
    points = []
    for token_type, value in tokens.items():
        points.append({
            "attributes": [
                {"key": "token_type", "value": {"stringValue": token_type}},
                {"key": "conversation.id", "value": {"stringValue": conversation}},
                {"key": "turn.id", "value": {"stringValue": turn}},
            ],
            "sum": value,
            "count": 1,
        })
    return {
        "resourceMetrics": [{
            "scopeMetrics": [{
                "metrics": [{
                    "name": "turn.token_usage",
                    "histogram": {"dataPoints": points},
                }]
            }]
        }]
    }


class CodexOtelTests(unittest.TestCase):
    def test_metrics_fixture_to_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "task-usage.sqlite3"
            result = codex_otel.ingest_metrics_body(
                metrics_fixture(), database=db,
                environ={"OBSERVABILITY_TASK_KIND": "coding",
                         "OBSERVABILITY_PROJECT": "agent-plugins",
                         "OBSERVABILITY_BACKLOG_ID": "DO-19"},
            )
            self.assertEqual(result["accepted"], 4)
            self.assertEqual(result["conversations"], [CONV])
            import sqlite3
            row = sqlite3.connect(db).execute(
                "SELECT category, summary FROM task_usage WHERE task_id = ?", (CONV,)
            ).fetchone()
            self.assertIsNotNone(row)
            summary = json.loads(row[1])
            self.assertEqual(summary["usage"]["input_tokens"], 10)
            self.assertEqual(summary["usage"]["cached_input_tokens"], 4)
            self.assertEqual(summary["usage"]["output_tokens"], 3)
            self.assertEqual(summary["usage"]["reasoning_output_tokens"], 2)
            self.assertEqual(summary["kind"], "coding")
            self.assertEqual(summary["project"], "agent-plugins")
            self.assertEqual(summary["backlog_id"], "DO-19")
            self.assertEqual(summary["thread_id"], CONV)

    def test_duplicate_delivery_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "task-usage.sqlite3"
            body = metrics_fixture()
            first = codex_otel.ingest_metrics_body(body, database=db)
            second = codex_otel.ingest_metrics_body(body, database=db)
            self.assertEqual(first["accepted"], 4)
            self.assertEqual(second["accepted"], 0)
            self.assertEqual(second["duplicates"], 4)
            import sqlite3
            n = sqlite3.connect(db).execute("SELECT count(*) FROM task_usage").fetchone()[0]
            self.assertEqual(n, 1)

    def test_ignores_gen_ai_client_token_usage(self):
        payload = {
            "resourceMetrics": [{
                "scopeMetrics": [{
                    "metrics": [{
                        "name": "gen_ai.client.token.usage",
                        "histogram": {"dataPoints": [{
                            "attributes": [
                                {"key": "token_type", "value": {"stringValue": "input"}},
                                {"key": "conversation.id", "value": {"stringValue": CONV}},
                            ],
                            "sum": 999,
                        }]},
                    }]
                }]
            }]
        }
        self.assertEqual(codex_otel.extract_token_observations(payload), [])

    def test_content_attributes_dropped(self):
        logs = {
            "resourceLogs": [{
                "scopeLogs": [{
                    "logRecords": [{
                        "attributes": [
                            {"key": "event.name", "value": {"stringValue": "codex.user_prompt"}},
                            {"key": "prompt", "value": {"stringValue": "SECRET_PROMPT"}},
                            {"key": "response", "value": {"stringValue": "SECRET_RESPONSE"}},
                            {"key": "conversation.id", "value": {"stringValue": CONV}},
                        ],
                        "body": {"stringValue": "also secret"},
                    }]
                }]
            }]
        }
        redacted, dropped = codex_otel.drop_content_from_logs(json.loads(json.dumps(logs)))
        self.assertGreaterEqual(dropped, 3)
        blob = json.dumps(redacted)
        self.assertNotIn("SECRET_PROMPT", blob)
        self.assertNotIn("SECRET_RESPONSE", blob)
        self.assertNotIn("also secret", blob)
        result = codex_otel.ingest_logs_body(json.loads(json.dumps(logs)))
        self.assertEqual(result["tokens_recorded"], 0)
        self.assertGreaterEqual(result["content_attributes_dropped"], 3)

    def test_config_merge_twice_one_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / ".codex" / "config.toml"
            cfg.parent.mkdir(parents=True)
            cfg.write_text('model = "gpt-5"\n\n[otel]\nenvironment = "staging"\nlog_user_prompt = true\n')
            first = ensure_codex_otel.write_codex_otel_config(home=home, port=7438)
            text1 = cfg.read_text()
            mtime1 = cfg.stat().st_mtime_ns
            self.assertEqual(first["status"], "updated")
            self.assertEqual(text1.count(ensure_codex_otel.MARKER_BEGIN), 1)
            self.assertIn('environment = "staging"', text1)
            self.assertIn("log_user_prompt = false", text1)
            self.assertIn('model = "gpt-5"', text1)
            self.assertTrue((cfg.parent / "config.toml.bak.developer-observability").is_file())
            second = ensure_codex_otel.write_codex_otel_config(home=home, port=7438)
            self.assertEqual(second["status"], "unchanged")
            self.assertEqual(cfg.read_text(), text1)
            self.assertEqual(cfg.stat().st_mtime_ns, mtime1)
            self.assertEqual(text1.count("[otel]"), 1)

    def test_ensure_writes_no_plist(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            result = ensure_codex_otel.ensure(home=home, port=17901, start_receiver=False)
            self.assertEqual(result["status"], "ok")
            agents = home / "Library/LaunchAgents"
            self.assertFalse(agents.exists() and any(agents.iterdir()))
            self.assertIsNone(result.get("receiver"))

    def test_on_demand_receiver_idle_and_single_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # Ephemeral port; short idle so the process exits.
            port = 17911
            first = ensure_codex_otel.start_receiver_if_needed(
                home=home, port=port, idle_seconds=2,
            )
            self.assertIn(first["status"], {"started", "already_running"}, first)
            self.assertTrue(ensure_codex_otel.port_listening(port=port))
            second = ensure_codex_otel.start_receiver_if_needed(
                home=home, port=port, idle_seconds=2,
            )
            self.assertEqual(second["status"], "already_running")
            # Wait for idle exit.
            import time
            deadline = time.time() + 8
            while time.time() < deadline and ensure_codex_otel.port_listening(port=port):
                time.sleep(0.2)
            self.assertFalse(ensure_codex_otel.port_listening(port=port))


if __name__ == "__main__":
    unittest.main()
