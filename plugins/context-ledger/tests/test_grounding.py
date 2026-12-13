"""Semantic select keeps a paraphrase whose words do not pass the lexical floor."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "skills" / "context-ledger" / "scripts" / "lookup.py"


def _u() -> str:
    return str(uuid.uuid4())


class ParaphraseGroundingTests(unittest.TestCase):
    def test_different_wording_stays_grounded_when_the_fit_is_close(self) -> None:
        applicability = "Before a package change ships"
        action = "Require a live call on the installed copy"
        situation = "A library edit is ready"
        need = "What proof is required"
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            env = {
                "PATH": "/usr/bin:/bin",
                "HOME": tmp,
                "CONTEXT_LEDGER_DATA": str(data),
                "CONTEXT_LEDGER_EMBEDDING_TABLE": json.dumps({
                    "default": 1.6,
                    "distances": {
                        f"{situation}\n{applicability}": 0.2,
                        f"{need}\n{action}": 0.2,
                        "Booking a train\nBefore a package change ships": 1.5,
                        "Which seat\nRequire a live call on the installed copy": 1.4,
                    },
                }),
            }
            init = subprocess.run(
                [sys.executable, "-m", "context_ledger", "--data", str(data),
                 "init", "--scope", "example", "--actor", "owner"],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(init.returncode, 0, init.stderr)
            sys.path.insert(0, str(ROOT))
            from context_ledger.store import Store

            store = Store(data, actor_channel="agent")
            store.record(
                {
                    "request_id": _u(),
                    "occurred_at": None,
                    "actor": "owner",
                    "body": {
                        "kind": "decision",
                        "summary": "Prove the installed copy",
                        "situation": applicability,
                        "action": action,
                        "rationale": "A suite can pass while the install is stale",
                        "constraints": [],
                        "applicability": applicability,
                        "entities": ["plugin"],
                        "scope": "fleet",
                        "evidence": [],
                        "sensitivity": "model_safe",
                        "approval": {"state": "none", "authority_ref": None},
                        "trace": {"type": "agent_conclusion", "criticality": 3, "approver": "owner"},
                    },
                    "outcome": {"status": "pending", "note": "", "evidence": []},
                },
                mcp=False,
            )
            store.close()
            body = json.dumps({"situation": situation, "need": need, "query": "library edit proof"})
            proc = subprocess.run(
                [sys.executable, str(HELPER), "select", "--json", body],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["verdict"], "grounded")
            self.assertFalse(payload["grounding"]["lexical_ok"])
            self.assertTrue(payload["grounding"]["paraphrase"])
            far = json.dumps({
                "situation": "Booking a train",
                "need": "Which seat",
                "query": "train seat",
            })
            far_proc = subprocess.run(
                [sys.executable, str(HELPER), "select", "--json", far],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(far_proc.returncode, 0, far_proc.stderr)
            far_payload = json.loads(far_proc.stdout)
            self.assertEqual(far_payload["verdict"], "ungrounded")
            self.assertFalse(far_payload["grounding"]["lexical_ok"])


if __name__ == "__main__":
    unittest.main()
