"""Phase-1 unified Inbox: accounting, ranking, compact budget, read-only."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))

from backend import unified_issues  # noqa: E402

NOW = datetime(2026, 12, 13, 7, 30, tzinfo=timezone.utc)


def _finding(**overrides):
    base = {
        "finding_key": "col-dc38f92008a89f1a",
        "kind": "failure",
        "source": "samantha:samantha-activity.jsonl",
        "status": "active",
        "headline": "samantha: tool_error/cua_act failed 7x",
        "error_class": "app_error",
        "workflow_id": "wf:samantha:samantha-activity.jsonl",
        "step_id": "step:samantha-cua_act",
        "owner_ref": "owner:samantha",
        "rank": 9,
        "first_seen": "2026-12-03T06:02:07Z",
        "last_seen": "2026-12-12T18:00:00Z",
        "failed_attempt_count": 7,
        "confirmed_recovery_count": 1,
        "project": None,
    }
    base.update(overrides)
    return base


def _bcl(**overrides):
    base = {
        "id": "BCL-204",
        "title": "Release blocker: merge gate red on agent-plugins",
        "area": "batched-change-list",
        "origin": "new",
        "origin_pr": "132",
        "first_seen": {"at": "2026-12-03T09:13:19+00:00", "pr": "132", "round": None, "source": "created_at"},
        "state": "blocked",
        "status_raw": "blocked",
        "last_seen_at": "2026-12-12T10:00:00+00:00",
        "attempts": 4,
        "events": [
            {"kind": "first_seen", "at": "2026-12-03T09:13:19+00:00"},
            {"kind": "fail", "at": "2026-12-05T09:00:00+00:00"},
            {"kind": "fail", "at": "2026-12-08T09:00:00+00:00"},
            {"kind": "blocked", "at": "2026-12-12T10:00:00+00:00"},
        ],
        "summary": "Merge gate failing",
        "impact": "Blocks release",
        "done_when": "CI green",
        "needs_you": True,
    }
    base.update(overrides)
    return base


class GoldenAndDeriveTests(unittest.TestCase):
    def test_golden_score_is_79(self):
        g = unified_issues.golden_score_example()
        self.assertEqual(g["score"], 79)
        self.assertEqual(g["band"], "High")
        c = g["components"]
        raw = (40 * c["I"] + 25 * c["R"] + 15 * c["G"] + 10 * c["A"] + 10 * c["B"]) * c["F"]
        self.assertEqual(int(round(raw)), g["score"])

    def test_derive_project_from_source_when_null(self):
        self.assertEqual(unified_issues.derive_project(_finding()), "samantha")
        self.assertEqual(
            unified_issues.derive_project({"project": None, "workflow_id": "wf:brandgpt:x", "source": ""}),
            "brandgpt",
        )


class AccountingTests(unittest.TestCase):
    def test_every_input_accounted_exactly_once(self):
        findings = [
            _finding(finding_key="f-active", status="active"),
            _finding(finding_key="f-stale", status="stale", last_seen="2026-11-01T00:00:00Z", confirmed_recovery_count=0),
            _finding(finding_key="f-recovered", status="recovered", confirmed_recovery_count=2),
            _finding(finding_key="f-dup", status="active"),  # unique key
            _finding(finding_key="f-dup", status="active"),  # duplicate fingerprint
        ]
        bcl = [
            _bcl(id="BCL-1", state="blocked"),
            _bcl(id="BCL-2", state="resolved", events=[{"kind": "resolved", "at": "2026-12-10T00:00:00+00:00"}]),
            _bcl(id="BCL-3", state="parked"),
            _bcl(id="BCL-1", state="blocked"),  # duplicate id → same fingerprint
        ]
        doc = {
            "schema_version": 1,
            "generated_at": "2026-12-12T18:00:00Z",
            "findings": findings,
            "coverage_gaps": [
                {"source": "samantha:voice.log", "status": "stale", "age_seconds": 22 * 86400},
            ],
            "snapshot_id": "fix-s1",
        }
        payload = unified_issues.merge_inbox(
            findings_doc=doc, bcl_issues=bcl, now=NOW, bcl_mtime=NOW,
        )
        acc = payload["accounting"]
        self.assertTrue(acc["balanced"], acc)
        self.assertEqual(acc["input"], acc["rows"] + acc["excluded"])
        self.assertEqual(acc["input"], len(findings) + len(bcl))
        # No silent drops: every id appears in rows or exclusions
        row_ids = {r["issue_id"] for r in payload["issues"]}
        excl_ids = {e["id"] for e in payload["exclusions"] if e.get("id")}
        self.assertIn("f-active", row_ids)
        self.assertIn("f-stale", row_ids)  # needs_recheck still a row
        self.assertIn("f-recovered", excl_ids)
        self.assertIn("BCL-2", excl_ids)
        self.assertIn("BCL-3", excl_ids)
        # Duplicate finding: one row, one exclusion
        self.assertEqual(sum(1 for e in payload["exclusions"] if e.get("reason") == "merged_into"), 2)
        reasons = acc["excluded_by_reason"]
        self.assertIn("resolved_hidden_by_filter", reasons)
        self.assertIn("parked_hidden_by_filter", reasons)
        self.assertIn("merged_into", reasons)

    def test_stale_not_in_active_incidents(self):
        doc = {
            "generated_at": "2026-12-12T18:00:00Z",
            "findings": [
                _finding(finding_key="a1", status="active", last_seen="2026-12-12T17:00:00Z"),
                _finding(finding_key="s1", status="stale", last_seen="2026-11-01T00:00:00Z"),
            ],
            "snapshot_id": "s2",
        }
        payload = unified_issues.merge_inbox(findings_doc=doc, bcl_issues=[], now=NOW)
        active = [r for r in payload["issues"] if r["triage_state"] != "needs_recheck"]
        recheck = [r for r in payload["issues"] if r["triage_state"] == "needs_recheck"]
        self.assertEqual({r["issue_id"] for r in active}, {"a1"})
        self.assertEqual({r["issue_id"] for r in recheck}, {"s1"})
        self.assertEqual(payload["counts"]["active_incidents"], 1)
        self.assertEqual(payload["counts"]["needs_recheck"], 1)
        # Stale finding must not lead the active group (sort: recheck after active)
        self.assertEqual(payload["issues"][0]["issue_id"], "a1")


class RankingAndCompactTests(unittest.TestCase):
    def test_ranking_deterministic_and_components_sum(self):
        doc = {
            "generated_at": "2026-12-12T18:00:00Z",
            "findings": [
                _finding(finding_key="z", status="active", headline="inconvenience layout", kind="island_layout",
                         failed_attempt_count=1, confirmed_recovery_count=0, last_seen="2026-12-12T17:00:00Z"),
                _finding(finding_key="a", status="active", headline="release blocker CI", kind="failure",
                         failed_attempt_count=7, confirmed_recovery_count=1, last_seen="2026-12-12T17:30:00Z",
                         first_seen="2026-12-03T00:00:00Z"),
            ],
            "snapshot_id": "s3",
        }
        p1 = unified_issues.merge_inbox(findings_doc=doc, bcl_issues=[], now=NOW)
        p2 = unified_issues.merge_inbox(findings_doc=doc, bcl_issues=[], now=NOW)
        ids1 = [r["issue_id"] for r in p1["issues"]]
        ids2 = [r["issue_id"] for r in p2["issues"]]
        self.assertEqual(ids1, ids2)
        for row in p1["issues"]:
            c = row["score_components"]
            raw = (40 * c["I"] + 25 * c["R"] + 15 * c["G"] + 10 * c["A"] + 10 * c["B"]) * c["F"]
            self.assertEqual(int(round(raw)), row["score"], row["why"])
            self.assertIn("why", row)
            self.assertEqual(row["ranking_version"], "inbox-priority-v1")

    def test_compact_under_3kb(self):
        findings = [
            _finding(
                finding_key=f"f-{i}",
                status="active" if i % 5 else "stale",
                headline=f"Finding headline number {i} with extra words " * 3,
                failed_attempt_count=i + 1,
                last_seen="2026-12-12T17:00:00Z" if i % 5 else "2026-10-01T00:00:00Z",
            )
            for i in range(40)
        ]
        bcl = [_bcl(id=f"BCL-{i}", state="blocked" if i % 3 else "resolved") for i in range(20)]
        doc = {"generated_at": "2026-12-12T18:00:00Z", "findings": findings, "snapshot_id": "s4"}
        payload = unified_issues.merge_inbox(findings_doc=doc, bcl_issues=bcl, now=NOW)
        packed = unified_issues.compact_inbox(payload, limit=8)
        self.assertLessEqual(packed["bytes"], 3000, packed["json"][:200])
        body = packed["structured"]
        self.assertIn("snapshot_id", body)
        self.assertIn("issues", body)
        self.assertTrue(len(body["issues"]) <= 8)
        for row in body["issues"]:
            self.assertIn("id", row)
            self.assertIn("score", row)
            self.assertIn("why", row)


class ReadOnlyTests(unittest.TestCase):
    def test_build_inbox_does_not_write_findings_or_tracker(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings_path = root / "findings.json"
            tracker = root / "tracker.json"
            doc = {
                "generated_at": "2026-12-12T18:00:00Z",
                "findings": [_finding()],
                "snapshot_id": "ro1",
            }
            findings_path.write_text(json.dumps(doc))
            tracker.write_text(json.dumps({"issues": [_bcl()]}))
            before_f = hashlib.sha256(findings_path.read_bytes()).hexdigest()
            before_t = hashlib.sha256(tracker.read_bytes()).hexdigest()
            payload = unified_issues.build_inbox(
                findings_path=findings_path,
                bcl_issues=[_bcl()],
                bcl_mtime=NOW,
                now=NOW,
            )
            self.assertTrue(payload["accounting"]["balanced"])
            self.assertEqual(hashlib.sha256(findings_path.read_bytes()).hexdigest(), before_f)
            self.assertEqual(hashlib.sha256(tracker.read_bytes()).hexdigest(), before_t)


class ViewerInboxRouteTests(unittest.TestCase):
    def test_inbox_payload_compact(self):
        from unittest import mock
        import os
        from viewer import inbox_payload

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "findings.json"
            path.write_text(json.dumps({
                "generated_at": "2026-12-12T18:00:00Z",
                "findings": [_finding()],
                "snapshot_id": "v1",
            }))
            os.environ["DEVOBS_FINDINGS_JSON"] = str(path)
            try:
                with mock.patch("backend.unified_issues.load_bcl_issues_safe", return_value=([], NOW)):
                    out = inbox_payload({"project": ["all"], "compact": ["1"], "limit": ["5"]})
                self.assertIn("snapshot_id", out)
                self.assertIn("issues", out)
                raw = json.dumps(out, separators=(",", ":"), ensure_ascii=False)
                self.assertLessEqual(len(raw.encode("utf-8")), 3000)
            finally:
                os.environ.pop("DEVOBS_FINDINGS_JSON", None)


if __name__ == "__main__":
    unittest.main()
