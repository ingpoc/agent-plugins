import json
import tempfile
import unittest
from pathlib import Path

import review_brief

DONE = "Selecting the item opens its details in the installed view."


def lane(jobs, *, current=None, must_fix_note=None):
    codex = {"fix_status": "passed", "review_status": "changes_requested", "jobs": jobs}
    if current:
        codex["job"] = current
    if must_fix_note:
        codex["must_fix_note"] = must_fix_note
    return {
        "findings": [{
            "id": "ISSUE-01",
            "title": "The selected item does not open",
            "summary": "UNIQUE-SUMMARY-NOT-IN-DELTA",
            "impact": "Readers cannot review the selected item.",
            "done_when": DONE,
            "recommendation": "Restore the selection action.",
            "observed": "Selecting the item had no effect.",
            "status": "in_progress",
            "source": "User reported",
        }],
        "tracking": {"plan": {"cycle": 1, "round": 1, "groups": [{
            "id": "A", "finding_ids": ["ISSUE-01"], "status": "review", "phase": "review",
            "verify": {"command": "python3 -m unittest test_item"},
            "codex": codex,
        }]}},
    }


class ReviewBriefTests(unittest.TestCase):
    def test_first_review_uses_stored_finding_text(self):
        document = lane([])
        document["tracking"]["plan"]["groups"][0]["codex"] = {"fix_status": "passed"}
        brief = review_brief.build(document, ["ISSUE-01"])
        self.assertEqual(brief["kind"], "full")
        self.assertIn(DONE, brief["brief"])
        self.assertIn("UNIQUE-SUMMARY-NOT-IN-DELTA", brief["brief"])
        self.assertIn("python3 -m unittest test_item", brief["brief"])
        self.assertIn("before", brief["tokens"])
        self.assertIn("after", brief["tokens"])
        self.assertGreater(brief["tokens"]["before"], 0)
        self.assertGreater(brief["tokens"]["after"], 0)

    def test_rereview_sends_log_path_and_excerpt_only(self):
        marker = "FULL-LOG-BODY-" + ("x" * 4000)
        verdict_body = "The export button stays disabled. " + ("prior verdict body " * 40)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "fix.log"
            log.write_text("AssertionError: export stayed disabled\n" + marker, encoding="utf-8")
            document = lane([
                {"id": "review-1", "phase": "review", "exit_code": 0, "finished_phase_status": "changes_requested",
                 "must_fix": verdict_body, "finished_at": "2026-12-03T01:00:00Z", "started_at": "2026-12-03T00:50:00Z",
                 "output_path": str(Path(tmp) / "review.log")},
                {"id": "fix-2", "phase": "fix", "exit_code": 1, "finished_at": "2026-12-03T02:00:00Z",
                 "started_at": "2026-12-03T01:30:00Z", "output_path": str(log), "commit": "abc123",
                 "first_error_line": "AssertionError: export stayed disabled"},
            ])
            Path(tmp, "review.log").write_text("VERDICT: CHANGES\n" + verdict_body, encoding="utf-8")
            brief = review_brief.build(document, ["ISSUE-01"])
        self.assertEqual(brief["kind"], "delta")
        self.assertEqual(brief["since"]["job_id"], "review-1")
        self.assertEqual(brief["log_paths"], [str(log)])
        self.assertEqual(brief["failing_excerpt"], "AssertionError: export stayed disabled")
        self.assertEqual(brief["changed"][0]["commit"], "abc123")
        packed = json.dumps(brief)
        self.assertNotIn(marker, packed)
        self.assertNotIn("prior verdict body prior", packed)
        self.assertNotIn("UNIQUE-SUMMARY-NOT-IN-DELTA", packed)
        self.assertNotIn(DONE, packed)
        self.assertGreater(brief["tokens"]["before"], brief["tokens"]["after"])

    def test_missing_log_still_names_the_path_and_caps_the_excerpt(self):
        long_fix = "Must fix the closed row. " + ("detail " * 200)
        document = lane([
            {"id": "review-1", "phase": "review", "exit_code": 0, "finished_phase_status": "changes_requested",
             "must_fix": long_fix, "finished_at": "2026-12-03T01:00:00Z", "started_at": "2026-12-03T00:50:00Z"},
            {"id": "fix-2", "phase": "fix", "exit_code": 1, "finished_at": "2026-12-03T02:00:00Z",
             "started_at": "2026-12-03T01:30:00Z", "output_path": "/tmp/does-not-exist-bcl-215.log"},
        ])
        brief = review_brief.build(document, ["ISSUE-01"])
        self.assertEqual(brief["log_paths"], ["/tmp/does-not-exist-bcl-215.log"])
        self.assertLessEqual(len(brief["failing_excerpt"]), review_brief.EXCERPT_CHARS)
        self.assertTrue(brief["failing_excerpt"].startswith("Must fix the closed row."))
        self.assertGreater(brief["tokens"]["before"], brief["tokens"]["after"])

    def test_ids_must_share_one_lane(self):
        document = lane([])
        document["findings"].append({**document["findings"][0], "id": "ISSUE-02"})
        document["tracking"]["plan"]["groups"].append({
            "id": "B", "finding_ids": ["ISSUE-02"], "codex": {},
        })
        with self.assertRaisesRegex(ValueError, "one lane"):
            review_brief.build(document, ["ISSUE-01", "ISSUE-02"])


if __name__ == "__main__":
    unittest.main()
