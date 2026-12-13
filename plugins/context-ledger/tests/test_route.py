"""Default find is direct. A named exception is helper, with that reason on the attempt."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from context_ledger.contracts import LedgerError  # noqa: E402
from context_ledger.store import Store, init_ledger  # noqa: E402

HELPER = ROOT / "skills" / "context-ledger" / "scripts" / "lookup.py"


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

    def last(self) -> sqlite3.Row:
        return self.store.open().execute(
            "select path, reason, state, tool from access_log order by seq desc limit 1"
        ).fetchone()

    def test_default_find_is_direct(self) -> None:
        self.store.find({"query": "zzzz unmatched phrase"}, mcp=True)
        row = self.last()
        self.assertEqual(row["tool"], "find")
        self.assertEqual(row["state"], "empty")
        self.assertEqual(row["path"], "direct")
        self.assertIsNone(row["reason"])

    def test_each_exception_is_helper_with_its_number(self) -> None:
        # Numbers are the rule, not read back from the router.
        for name, number in (
            ("mac_worker_only", 1),
            ("many_records", 2),
            ("conflict", 3),
            ("reworded_empty", 4),
            ("repeated_capture", 5),
        ):
            self.store.find({"query": "zzzz unmatched phrase", "exception": name}, mcp=True)
            row = self.last()
            self.assertEqual(row["state"], "empty", name)
            self.assertEqual(row["path"], "helper", name)
            self.assertEqual(row["reason"], number, name)

    def test_unknown_exception_stays_direct_and_errors(self) -> None:
        with self.assertRaises(LedgerError):
            self.store.find({"query": "zzzz unmatched phrase", "exception": "because"}, mcp=True)
        row = self.last()
        self.assertEqual(row["state"], "error")
        self.assertEqual(row["path"], "direct")
        self.assertIsNone(row["reason"])

    def test_helper_cli_records_the_exception(self) -> None:
        env = os.environ.copy()
        env["CONTEXT_LEDGER_DATA"] = str(self.data)
        env["HOME"] = self.tmp.name
        proc = subprocess.run(
            [sys.executable, str(HELPER), "find", "--query", "zzzz unmatched phrase",
             "--exception", "conflict"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        row = self.last()
        self.assertEqual(row["path"], "helper")
        self.assertEqual(row["reason"], 3)
        line = json.loads(proc.stderr.strip().splitlines()[-1])
        self.assertEqual(line["path"], "helper")
        self.assertEqual(line["reason"], 3)
        self.assertEqual(line["state"], "empty")


if __name__ == "__main__":
    unittest.main()
