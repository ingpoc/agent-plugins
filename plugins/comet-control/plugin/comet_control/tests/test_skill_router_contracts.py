"""Behavior contracts for the ablation-winner comet-control router."""
from __future__ import annotations

import json
import re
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

    def test_reference_routes_are_on_demand_and_complete(self):
        refs = SKILL / "references"
        expected = ['advanced', 'agent-handbook', 'api-first', 'browser-use', 'comet-capabilities', 'critical-path', 'debugger-blocked', 'devtools', 'extension-install', 'fast-path', 'google-accounts', 'island', 'locator-misses', 'multi-agent', 'native-coexistence', 'observe-feedback', 'operate', 'optimize', 'razorpay-bank-popup', 'secure-copy-keychain', 'speed-bar', 'wrapper-skills']
        self.assertEqual(sorted(p.stem for p in refs.glob("*.md")), expected)
        self.assertIn("Load on demand.", SKILL_MD)
        # Same compact normal-load file size ceiling as the ablation winner.
        self.assertLessEqual(len(SKILL_MD.encode("utf-8")), 1190)
        tables = "\n".join(line for line in SKILL_MD.splitlines() if line.startswith("|"))
        self.assertEqual(set(re.findall(r"references/([a-z-]+)\.md", tables)), {'native-coexistence', 'island', 'api-first', 'operate'})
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

    def test_versions_aligned(self):
        version = json.loads(PLUGIN_JSON.read_text())["version"]
        self.assertEqual(json.loads(MANIFEST.read_text())["version"], version)
        self.assertEqual(json.loads(GROK_PLUGIN.read_text())["version"], version)


if __name__ == "__main__":
    unittest.main()
