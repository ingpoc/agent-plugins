"""Behavior contracts for the ablation-winner macos-cua router."""
from __future__ import annotations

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

    def test_no_agent_facing_reference_markdown(self):
        refs = SKILL / "references"
        self.assertTrue((refs / "entry-contract.json").is_file())
        self.assertEqual(list(refs.glob("*.md")), [])


if __name__ == "__main__":
    unittest.main()
