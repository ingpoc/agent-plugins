"""Regression tests for the WF-06 CI and review-policy leftovers."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class WF06RegressionTests(unittest.TestCase):
    def test_origin_ci_does_not_skip_draft_pull_requests(self) -> None:
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()

        self.assertRegex(workflow, r"(?m)^  pull_request:\s*(?:#.*)?$")
        self.assertNotRegex(
            workflow,
            r"(?im)^\s*if\s*:.*github\.event\.pull_request\.draft",
        )

    def test_review_policy_logs_leftover_nits_as_new_issues(self) -> None:
        scripts = ROOT / "plugins/batched-change-list/skills/batched-change-list/scripts"
        sys.path.insert(0, str(scripts))
        import manage_findings

        verdict, must_fix = manage_findings.parse_review_reply(
            "VERDICT: PASS\nMust-fix: none\nNits: wording only"
        )
        self.assertEqual((verdict, must_fix), ("PASS", "none"))
        verdict, must_fix = manage_findings.parse_review_reply(
            "VERDICT: CHANGES\n## Must-fix\n1. fix it\nNits: none"
        )
        self.assertEqual(verdict, "CHANGES")
        self.assertNotIn("Nits", must_fix)


if __name__ == "__main__":
    unittest.main()
