"""Behavior contracts for the ablation-winner comet-control router."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[3]
SKILL = PLUGIN / "skills" / "comet-control"
SKILL_MD = (SKILL / "SKILL.md").read_text(encoding="utf-8")
PLUGIN_JSON = PLUGIN / "plugin.json"
MANIFEST = PLUGIN / "plugin" / "comet_control" / "extension" / "manifest.json"
GROK_PLUGIN = PLUGIN / ".grok-plugin" / "plugin.json"


class SkillRouterContractTests(unittest.TestCase):
    def test_api_first_and_lease_bans(self):
        self.assertIn("API-first", SKILL_MD)
        self.assertIn("Never expose lease tokens", SKILL_MD)
        self.assertIn("No Chrome", SKILL_MD)
        self.assertIn("form_plan.py", SKILL_MD)
        self.assertIn("verified_absent", SKILL_MD)

    def test_no_agent_facing_reference_markdown(self):
        refs = SKILL / "references"
        self.assertTrue(refs.is_dir(), "keep an empty references/ (.gitkeep) after ablation C")
        self.assertEqual([p.name for p in refs.glob("*.md")], [])

    def test_versions_aligned(self):
        version = json.loads(PLUGIN_JSON.read_text())["version"]
        self.assertEqual(json.loads(MANIFEST.read_text())["version"], version)
        self.assertEqual(json.loads(GROK_PLUGIN.read_text())["version"], version)


if __name__ == "__main__":
    unittest.main()
