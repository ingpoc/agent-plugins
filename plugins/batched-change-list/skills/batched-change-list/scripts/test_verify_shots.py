import base64
import copy
import json
import unittest
from pathlib import Path

import manage_findings
import render
import verify_shots

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/findings.json"
DONE = "Selecting the item opens its details in the installed view."
EVIDENCE = "Checked: the installed view; Expected: the item opens; Observed: the row opens"


def document():
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    data["findings"][0]["done_when"] = DONE
    return data


def pair(before, after, shows=DONE):
    return {"before": {"base64": base64.b64encode(before).decode("ascii")},
            "after": {"base64": base64.b64encode(after).decode("ascii")}, "shows": shows}


class VerifyShotTests(unittest.TestCase):
    def test_identical_pair_is_rejected(self):
        with self.assertRaisesRegex(ValueError, verify_shots.IDENTICAL):
            verify_shots.judge(document(), "ISSUE-01", pair(b"same-shot", b"same-shot"))

    def test_after_shot_matching_an_earlier_one_is_rejected(self):
        data = document()
        data["findings"][0]["verification_shots"] = [
            {"role": "before", "sha256": verify_shots.digest(b"original"), "bytes": 8, "at": "2026-12-01T00:00:00Z"},
            {"role": "after", "sha256": verify_shots.digest(b"first-after"), "bytes": 11, "at": "2026-12-01T00:01:00Z",
             "done_when": DONE},
        ]
        with self.assertRaisesRegex(ValueError, verify_shots.IDENTICAL):
            verify_shots.judge(data, "ISSUE-01", pair(b"original", b"first-after"))

    def test_unrelated_shot_does_not_match_done_when(self):
        with self.assertRaisesRegex(ValueError, verify_shots.UNRELATED):
            verify_shots.judge(document(), "ISSUE-01", pair(b"before-shot", b"after-shot", shows="The printer is online."))

    def test_pair_is_required(self):
        with self.assertRaisesRegex(ValueError, verify_shots.PAIR):
            verify_shots.judge(document(), "ISSUE-01", {"before": {"base64": base64.b64encode(b"only-before").decode("ascii")}, "shows": DONE})

    def test_before_must_be_the_earlier_shot_when_one_exists(self):
        data = document()
        data["findings"][0]["verification_shots"] = [{"role": "before", "sha256": verify_shots.digest(b"original"), "bytes": 8, "at": "2026-12-01T00:00:00Z"}]
        with self.assertRaisesRegex(ValueError, verify_shots.BEFORE_EARLIER):
            verify_shots.judge(data, "ISSUE-01", pair(b"unrelated-before", b"fresh-after"))

    def test_distinct_pair_is_stored_and_a_repeat_after_is_rejected(self):
        data = document()
        judged = verify_shots.record(data, "ISSUE-01", pair(b"before-shot", b"after-shot"), at="2026-12-03T00:00:00Z")
        self.assertNotEqual(judged["before"]["sha256"], judged["after"]["sha256"])
        self.assertEqual(judged["done_when"], DONE)
        roles = [row["role"] for row in data["findings"][0]["verification_shots"]]
        self.assertEqual(roles, ["before", "after"])
        with self.assertRaisesRegex(ValueError, verify_shots.IDENTICAL):
            verify_shots.judge(data, "ISSUE-01", pair(b"before-shot", b"after-shot"))
        page = render.render(data, EXAMPLE.parent)
        self.assertIn(DONE, page)
        self.assertNotIn(base64.b64encode(b"after-shot").decode("ascii"), page)

    def test_shot_reused_from_another_finding_is_rejected(self):
        data = document()
        other = copy.deepcopy(data["findings"][0])
        other["id"] = "ISSUE-02"
        other["verification_shots"] = [{"role": "after", "sha256": verify_shots.digest(b"other-shot"), "bytes": 10, "at": "2026-12-01T00:00:00Z", "done_when": "Other result."}]
        data["findings"].append(other)
        with self.assertRaisesRegex(ValueError, verify_shots.IDENTICAL):
            verify_shots.judge(data, "ISSUE-01", pair(b"before-shot", b"other-shot"))

    def test_path_pair_is_accepted(self):
        data = document()
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            before, after = Path(tmp) / "before.png", Path(tmp) / "after.png"
            before.write_bytes(b"png-before")
            after.write_bytes(b"png-after")
            judged = verify_shots.judge(data, "ISSUE-01", {"before": str(before), "after": str(after), "shows": DONE})
        self.assertEqual(judged["before"]["sha256"], verify_shots.digest(b"png-before"))


def checking_run(data):
    item = data["findings"][0]
    item.update(status="verified_fixed", verification="The installed view opens the selected item.",
                verification_refs=["live check"])
    data["tracking"] = {"verification_run": {
        "id": "run1", "status": "active", "build": "1", "revision": "abc",
        "installed_at": "2026-11-06T00:00:00Z", "install_evidence": "receipt",
        "checks": {"ISSUE-01": {"state": "checking", "observation": "The row is closed.",
                                "observed_at": "2026-11-06T00:01:00Z", "started_at": "2026-11-06T00:01:00Z"}},
    }}
    return data


class FinishCheckShotTests(unittest.TestCase):
    def test_fixed_recheck_without_a_new_pair_is_rejected(self):
        data = checking_run(document())
        data["findings"][0]["screenshots"] = [{
            "src": "data:image/png;base64," + base64.b64encode(b"earlier-shot").decode("ascii"), "alt": "crop"}]
        operation = {"action": "finish-check", "id": "ISSUE-01", "run_id": "run1", "outcome": "fixed", "evidence": EVIDENCE}
        with self.assertRaisesRegex(ValueError, verify_shots.FIXED_NEEDS_PAIR):
            manage_findings.verification_action(data, data["findings"], operation)
        self.assertEqual(data["tracking"]["verification_run"]["checks"]["ISSUE-01"]["state"], "checking")

    def test_fixed_recheck_rejects_an_identical_after_shot(self):
        data = checking_run(document())
        data["findings"][0]["screenshots"] = [{
            "src": "data:image/png;base64," + base64.b64encode(b"earlier-shot").decode("ascii"), "alt": "crop"}]
        operation = {"action": "finish-check", "id": "ISSUE-01", "run_id": "run1", "outcome": "fixed",
                     "evidence": EVIDENCE, "screenshots": pair(b"earlier-shot", b"earlier-shot")}
        with self.assertRaisesRegex(ValueError, verify_shots.IDENTICAL):
            manage_findings.verification_action(data, data["findings"], operation)
        self.assertNotIn("verification_shots", data["findings"][0])

    def test_fixed_recheck_stores_a_new_pair(self):
        data = checking_run(document())
        earlier = b"earlier-shot"
        data["findings"][0]["screenshots"] = [{
            "src": "data:image/png;base64," + base64.b64encode(earlier).decode("ascii"), "alt": "crop"}]
        operation = {"action": "finish-check", "id": "ISSUE-01", "run_id": "run1", "outcome": "fixed",
                     "evidence": EVIDENCE, "observed_at": "2026-11-06T00:02:00Z",
                     "screenshots": pair(earlier, b"after-shot")}
        manage_findings.verification_action(data, data["findings"], operation)
        check = data["tracking"]["verification_run"]["checks"]["ISSUE-01"]
        self.assertEqual(check["state"], "fixed")
        self.assertEqual(data["findings"][0]["verification_shots"][1]["sha256"], verify_shots.digest(b"after-shot"))

    def test_fixed_without_screenshots_is_unchanged(self):
        data = checking_run(document())
        operation = {"action": "finish-check", "id": "ISSUE-01", "run_id": "run1", "outcome": "fixed", "evidence": EVIDENCE}
        manage_findings.verification_action(data, data["findings"], operation)
        self.assertEqual(data["tracking"]["verification_run"]["checks"]["ISSUE-01"]["state"], "fixed")
        self.assertNotIn("verification_shots", data["findings"][0])


if __name__ == "__main__":
    unittest.main()
