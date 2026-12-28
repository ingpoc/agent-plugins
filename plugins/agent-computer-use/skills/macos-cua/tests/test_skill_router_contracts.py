"""Behavior contracts for the ablation-winner macos-cua router."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
SKILL_MD = (SKILL / "SKILL.md").read_text(encoding="utf-8")


class SkillRouterContractTests(unittest.TestCase):
    def test_act_first_and_hard_bans(self):
        self.assertIn("Act-first", SKILL_MD)
        self.assertIn("Never use browser DOM", SKILL_MD)
        self.assertIn("terminal-only", SKILL_MD)
        self.assertIn("Never stop another user's active voice session", SKILL_MD)

    def test_ambiguous_route_names_abstain_path(self):
        self.assertIn("jev_act.py", SKILL_MD)
        self.assertIn("abstain", SKILL_MD)

    def test_reference_routes_are_on_demand_and_complete(self):
        refs = SKILL / "references"
        self.assertTrue((refs / "entry-contract.json").is_file())
        expected = ['actions', 'architecture', 'computer-parity', 'context-ledger', 'cua-driver-mcp', 'displays', 'dynamic-island', 'fast-workflow', 'island-polish-bar', 'lifecycle', 'observe-feedback', 'safety', 'special-surfaces', 'troubleshooting']
        self.assertEqual(sorted(p.stem for p in refs.glob("*.md")), expected)
        self.assertIn("Load on demand.", SKILL_MD)
        # Same compact normal-load file size ceiling as the ablation winner.
        self.assertLessEqual(len(SKILL_MD.encode("utf-8")), 2149)
        tables = "\n".join(line for line in SKILL_MD.splitlines() if line.startswith("|"))
        self.assertEqual(set(re.findall(r"references/([a-z-]+)\.md", tables)), {'fast-workflow', 'context-ledger', 'dynamic-island', 'architecture'})
        targets = {p.resolve() for p in refs.glob("*.md")}
        seen = set()
        pending = [(SKILL / "SKILL.md").resolve()]
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            for link in re.findall(r"\]\(([^)]+)\)", path.read_text()):
                if link.startswith(("https:", "http:", "#", "mailto:")):
                    continue
                target = (path.parent / link.split("#", 1)[0]).resolve()
                self.assertTrue(target.exists(), f"{path.name}: missing {link}")
                if target in targets:
                    pending.append(target)
        self.assertTrue(targets <= seen, f"unrouted: {targets - seen}")


if __name__ == "__main__":
    unittest.main()
