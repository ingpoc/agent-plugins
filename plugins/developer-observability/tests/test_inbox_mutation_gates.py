"""CI gates: mutation scripts must kill survivors; assertion lint must be clean.

Any surviving mutant fails the build. Scripts: mutate_inbox_pr2/pr3/pr3b (+ 3c
when present).
"""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
REPO = PLUGIN.parents[1]
SCRIPTS = PLUGIN / "scripts"
PLUGIN_SCRIPTS = PLUGIN / "scripts"

MUTATORS = (
    "mutate_inbox_pr2.py",
    "mutate_inbox_pr3.py",
    "mutate_inbox_pr3b.py",
    "mutate_inbox_pr3c.py",
)


class InboxMutationGates(unittest.TestCase):
    def test_assertion_lint_clean(self):
        lint = PLUGIN_SCRIPTS / "check_inbox_test_assertions.py"
        self.assertTrue(lint.is_file(), lint)
        proc = subprocess.run(
            [sys.executable, str(lint)],
            cwd=str(REPO),
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            self.fail(proc.stdout + proc.stderr)

    def test_mutation_scripts_kill_survivors(self):
        ran = 0
        for name in MUTATORS:
            path = SCRIPTS / name
            if not path.is_file():
                continue
            ran += 1
            with self.subTest(script=name):
                proc = subprocess.run(
                    [sys.executable, str(path)],
                    cwd=str(REPO),
                    capture_output=True,
                    text=True,
                    env={
                        **dict(**{k: v for k, v in __import__("os").environ.items()}),
                        "DEVOBS_SKIP_LAUNCHCTL": "1",
                        "PYTHONDONTWRITEBYTECODE": "1",
                    },
                )
                out = (proc.stdout or "") + (proc.stderr or "")
                if proc.returncode != 0 or "MUTATION_CHECK_FAILED" in out:
                    self.fail(f"{name} failed:\n{out[-4000:]}")
                self.assertIn("MUTATION_CHECK_OK", out, out[-2000:])
        self.assertGreaterEqual(ran, 3, "expected pr2/pr3/pr3b mutators present")


if __name__ == "__main__":
    unittest.main()
