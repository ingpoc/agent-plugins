"""Discipline lint companion: migrated suites must not freeze now or inject stamps."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
MIGRATED = list(TESTS.glob("test_inbox_rebuild*.py")) + list(TESTS.glob("test_inbox_corpus*.py"))


class InboxProdDiscipline(unittest.TestCase):
    def test_migrated_suites_exist(self):
        self.assertTrue(MIGRATED)

    def test_no_frozen_now_or_injected_tracker_written_at(self):
        violations = []
        for path in MIGRATED:
            tree = ast.parse(path.read_text(), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Dict):
                    for key in node.keys:
                        if isinstance(key, ast.Constant) and key.value == "tracker_written_at":
                            violations.append(f"{path.name}:{node.lineno}")
                if isinstance(node, ast.Call):
                    name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                    if name in {"build_issues", "build_inbox", "load_inventory", "merge_inbox"}:
                        for kw in node.keywords:
                            if kw.arg == "now":
                                # load_inventory may take now for build capture — allow only if
                                # value is not a frozen Constant datetime construction in tests.
                                # Forbid explicit now=NOW style Names.
                                if isinstance(kw.value, ast.Name) and kw.value.id.isupper():
                                    violations.append(f"{path.name}:{node.lineno}: frozen now")
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
