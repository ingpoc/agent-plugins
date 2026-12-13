"""Find computes escalate. A caller cannot name the path."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from context_ledger.contracts import LedgerError  # noqa: E402
from context_ledger.store import Store, init_ledger  # noqa: E402

HELPER = ROOT / "skills" / "context-ledger" / "scripts" / "lookup.py"
DOC = ROOT / "skills" / "context-ledger" / "references" / "lookup-subagent.md"


def _body(summary: str) -> dict:
    return {
        "kind": "decision",
        "summary": summary,
        "situation": summary,
        "action": summary,
        "rationale": "because the suite said so",
        "constraints": [],
        "applicability": summary,
        "entities": ["route"],
        "scope": "fleet",
        "evidence": [],
        "sensitivity": "model_safe",
        "approval": {"state": "none", "authority_ref": None},
        "trace": {"type": "agent_conclusion", "criticality": 2, "approver": "owner"},
    }


class RouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir(mode=0o700)
        init_ledger(self.data, None, "example-project", "owner")
        self.store = Store(self.data, actor_channel="agent")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def find(self, **extra):
        args = {"query": "zzzz unmatched phrase", "actor": "box-bot"}
        args.update(extra)
        return self.store.find(args, mcp=True)

    def log(self) -> dict:
        return json.loads((self.data / "attempts.jsonl").read_text(encoding="utf-8").splitlines()[-1])

    def test_default_find_is_direct_and_names_the_caller(self) -> None:
        result = self.find()
        self.assertIsNone(result["escalate"])
        self.assertIsNotNone(result["attempt_id"])
        row = self.log()
        self.assertEqual(row["tool"], "find")
        self.assertEqual(row["state"], "empty")
        self.assertEqual(row["outcome"], "empty")
        self.assertEqual(row["path"], "direct")
        self.assertIsNone(row["reason"])
        self.assertEqual(row["caller"], "box-bot")
        self.assertEqual(row["eligible"], 1)
        self.assertEqual(row["spawn"], 0)
        self.assertEqual(row["attempt_id"], result["attempt_id"])

    def test_reworded_empty_many_and_unknown_are_server_decisions(self) -> None:
        first = self.find(query="zzzz alpha words")
        self.assertIsNone(first["escalate"])
        same = self.find(query="zzzz alpha words", prior_query="zzzz alpha words")
        self.assertIsNone(same["escalate"])
        reworded = self.find(query="zzzz beta words", prior_query="zzzz alpha words")
        self.assertEqual(reworded["escalate"], "reworded_empty")
        self.assertEqual(self.log()["path"], "direct")
        self.assertIsNone(self.log()["reason"])
        with self.assertRaises(LedgerError) as claimed:
            self.find(query="zzzz beta words", prior_query="zzzz alpha words", reason="because")
        self.assertEqual(claimed.exception.code, "INVALID_ARGUMENT")
        self.assertEqual(self.log()["state"], "error")
        self.assertEqual(self.log()["path"], "direct")
        self.assertIsNone(self.log()["reason"])
        followed = self.find(
            query="zzzz beta words",
            prior_query="zzzz alpha words",
            reason="reworded_empty",
            parent_id=reworded["attempt_id"],
        )
        self.assertEqual(followed["escalate"], "reworded_empty")
        self.assertEqual(followed["parent_id"], reworded["attempt_id"])
        row = self.log()
        self.assertEqual(row["path"], "helper")
        self.assertEqual(row["reason"], 4)
        self.assertEqual(row["parent_id"], reworded["attempt_id"])
        self.assertEqual(row["spawn"], 1)
        self.assertEqual(row["doc_tokens"], len(DOC.read_bytes()) // 4)
        self.assertEqual(row["eligible"], 0)
        directs = [
            json.loads(line)
            for line in (self.data / "attempts.jsonl").read_text(encoding="utf-8").splitlines()
            if json.loads(line).get("eligible") == 1
        ]
        self.assertGreaterEqual(len(directs), 1)

    def test_many_records_escalates_only_after_the_floor(self) -> None:
        for n in range(4):
            self.store.record(
                {
                    "request_id": str(uuid.uuid4()),
                    "occurred_at": None,
                    "actor": "owner",
                    "body": _body(f"kite route marker {n}"),
                    "outcome": {"status": "pending", "note": "", "evidence": []},
                },
                mcp=False,
            )
        found = self.find(query="kite route marker")
        self.assertEqual(found["escalate"], "many_records")
        self.assertGreater(len(found["matches"]), 0)
        self.assertEqual(self.log()["path"], "direct")
        self.assertEqual(self.log()["reason"], None)

    def test_a_conflict_the_server_found_escalates(self) -> None:
        left = self.store.record(
            {"request_id": str(uuid.uuid4()), "occurred_at": None, "actor": "owner",
             "body": _body("kite route conflict left"), "outcome": {"status": "pending", "note": "", "evidence": []}},
            mcp=False,
        )
        right = self.store.record(
            {"request_id": str(uuid.uuid4()), "occurred_at": None, "actor": "owner",
             "body": _body("kite route conflict right"), "outcome": {"status": "pending", "note": "", "evidence": []}},
            mcp=False,
        )
        self.store.append_event(
            {"request_id": str(uuid.uuid4()), "decision_id": left["decision_id"],
             "expected_revision": left["revision"], "occurred_at": None, "event_type": "conflict_opened",
             "payload": {"other_id": right["decision_id"], "reason": "same claim"}},
            mcp=False,
        )
        found = self.find(query="kite route conflict")
        self.assertEqual(found["escalate"], "conflict")
        self.assertEqual(self.log()["path"], "direct")
        self.assertIsNone(self.log()["reason"])

    def test_unknown_exception_field_is_an_error_on_the_cli(self) -> None:
        env = os.environ.copy()
        env["CONTEXT_LEDGER_DATA"] = str(self.data)
        env["HOME"] = self.tmp.name
        proc = subprocess.run(
            [sys.executable, str(HELPER), "find", "--query", "zzzz unmatched phrase", "--reason", "because"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        row = self.log()
        self.assertEqual(row["state"], "error")
        self.assertEqual(row["path"], "direct")
        self.assertIsNone(row["reason"])

    def test_sqlite_failure_still_leaves_the_attempt_file(self) -> None:
        self.store.open().execute("pragma query_only=1")
        with self.assertRaises(Exception):
            self.find()
        self.assertEqual(self.log()["tool"], "find")
        self.assertIn(self.log()["state"], {"error", "unavailable"})

    def test_a_failed_log_write_is_counted_on_stderr(self) -> None:
        (self.data / "attempts.jsonl").mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.find()
        self.assertIn('"event":"log_drop"', err.getvalue())
        self.assertIn('"n":1', err.getvalue())


if __name__ == "__main__":
    unittest.main()
