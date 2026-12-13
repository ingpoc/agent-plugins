"""maintain: dry-run is stable, apply converges, scope is never guessed."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from context_ledger.store import Store, init_ledger  # noqa: E402


def _u() -> str:
    return str(uuid.uuid4())


class MaintainTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir(mode=0o700)
        init_ledger(self.data, None, "example-project", "owner")
        self.store = Store(self.data, actor_channel="owner_cli")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def record(self, **body) -> str:
        actor = body.pop("actor", "owner")
        base = {
            "kind": "decision",
            "summary": "Keep the bypass until Friday",
            "situation": "A short-lived exception",
            "action": "Keep the bypass until Friday",
            "rationale": "The audit replaces it",
            "constraints": [],
            "applicability": "This week only",
            "entities": ["ledger"],
            "evidence": [],
            "sensitivity": "model_safe",
            "approval": {"state": "none", "authority_ref": None},
            "trace": {"type": "agent_conclusion", "criticality": 2, "approver": "owner"},
        }
        base.update(body)
        return self.store.record(
            {"request_id": _u(), "occurred_at": None, "actor": actor,
             "body": base, "outcome": {"status": "pending", "note": "", "evidence": []}},
            mcp=False,
        )["decision_id"]

    def snapshot(self) -> list:
        conn = self.store.open()
        return [
            (row["decision_id"], row["projection_json"])
            for row in conn.execute(
                "select decision_id, projection_json from current_records order by decision_id"
            )
        ]

    def cli(self, *args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "context_ledger", "--data", str(self.data), "maintain", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stderr)

    def test_dry_run_is_stable_and_apply_matches_the_plan(self) -> None:
        actor_only = self.record(
            summary="Last actor is not provenance",
            action="Keep this row",
            rationale="A later actor is not a fixture",
            applicability="The suite",
            actor="owner",
            scope="fleet",
        )
        fixture = self.record(
            summary="Fixture decision for the suite",
            action="Ignore this row",
            rationale="Created by a fixture identity",
            applicability="Nowhere",
            actor="test-agent",
            scope="fleet",
        )
        self.store.append_event(
            {
                "request_id": _u(),
                "decision_id": actor_only,
                "expected_revision": 1,
                "occurred_at": None,
                "actor": "test-agent",
                "event_type": "corrected",
                "payload": {
                    "body": {
                        "kind": "decision",
                        "summary": "Last actor is not provenance",
                        "situation": "The suite",
                        "action": "Keep this row",
                        "rationale": "A later actor is not a fixture",
                        "constraints": [],
                        "applicability": "The suite",
                        "entities": ["ledger"],
                        "scope": "fleet",
                        "evidence": [],
                        "sensitivity": "model_safe",
                        "approval": {"state": "none", "authority_ref": None},
                        "trace": {"type": "agent_conclusion", "criticality": 2, "approver": "owner"},
                    },
                    "reason": "a test actor touched it later",
                },
            },
            mcp=False,
        )
        missing = self.record(
            summary="A real choice with no scope",
            action="Ask which project",
            rationale="Scope was never set",
            applicability="Unknown project",
        )
        ref = self.record(
            scope="fleet",
            evidence=[{"ref": "fixture:seed", "revision": None, "sha256": None, "state": "unverified"}],
        )
        before = self.snapshot()
        first = self.cli()
        second = self.cli()
        self.assertEqual(first, second)
        self.assertTrue(first["data"]["dry_run"])
        actions = {item["id"]: item["action"] for item in first["data"]["items"]}
        self.assertNotIn(actor_only, actions)
        self.assertEqual(actions[fixture], "drop_fixture")
        self.assertEqual(actions[missing], "needs_scope")
        self.assertEqual(actions[ref], "drop_fixture")
        self.assertNotIn("replace_when", json.dumps(first))
        self.assertEqual(self.snapshot(), before)
        stale = subprocess.run(
            [sys.executable, "-m", "context_ledger", "--data", str(self.data), "maintain", "--apply", "not-the-plan"],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertNotEqual(stale.returncode, 0, stale.stderr)
        self.assertEqual(self.snapshot(), before)
        applied = self.cli("--apply", first["data"]["plan"])
        self.assertFalse(applied["data"]["dry_run"])
        self.assertEqual({item["id"] for item in applied["data"]["items"]}, {missing})
        self.assertEqual(applied["data"]["items"][0]["action"], "needs_scope")
        kept = self.store.get({"decision_id": missing}, mcp=False)["record"]
        self.assertNotIn("scope", kept["body"])
        self.assertNotIn("replace_when", json.dumps(kept))


if __name__ == "__main__":
    unittest.main()
