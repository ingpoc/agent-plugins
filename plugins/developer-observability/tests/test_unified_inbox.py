"""Phase-1 Inbox rework: P0/P1 behavior through public interfaces + real loader."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))

from backend import unified_issues  # noqa: E402

NOW = datetime(2026, 12, 13, 7, 30, tzinfo=timezone.utc)


def _finding(**overrides):
    base = {
        "finding_key": "col-fixture0001aaaa",
        "kind": "failure",
        "source": "samantha:samantha-activity.jsonl",
        "status": "active",
        "headline": "samantha: tool_error/cua_act failed 7x",
        "error_class": "app_error",
        "workflow_id": "wf:samantha:samantha-activity.jsonl",
        "step_id": "step:samantha-cua_act",
        "owner_ref": "owner:samantha",
        "latest_evidence": {"project": "samantha", "tool": "cua_act"},
        "rank": 9,
        "first_seen": "2026-12-03T06:02:07Z",
        "last_seen": "2026-12-12T18:00:00Z",
        "failed_attempt_count": 96,
        "failure_attempt_times": [
            "2026-12-01T00:00:00Z",
            "2026-12-05T00:00:00Z",
            "2026-12-08T00:00:00Z",
            "2026-12-10T00:00:00Z",
            "2026-12-11T00:00:00Z",
            "2026-12-12T00:00:00Z",
            "2026-12-12T12:00:00Z",
        ],
        "failure_attempt_times_complete": True,
        "confirmed_recovery_count": 0,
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
        "first_seen": {"at": "2026-12-03T09:13:19+00:00", "pr": "132", "round": None, "source": "created_at"},
        "state": "blocked",
        "status_raw": "blocked",
        "last_seen_at": "2026-12-12T10:00:00+00:00",
        "last_evidence": {"kind": "fail", "at": "2026-12-12T10:00:00+00:00", "summary": "gate red", "ref": "check:run1:BCL-204"},
        "attempts": 4,
        "events": [
            {"kind": "first_seen", "at": "2026-12-03T09:13:19+00:00"},
            {"kind": "fail", "at": "2026-12-05T09:00:00+00:00", "ref": "job:j1"},
            {"kind": "fail", "at": "2026-12-08T09:00:00+00:00", "ref": "job:j2"},
            {"kind": "fail", "at": "2026-12-10T09:00:00+00:00", "ref": "check:c1:BCL-204"},
            {"kind": "blocked", "at": "2026-12-12T10:00:00+00:00", "ref": "check:run1:BCL-204"},
        ],
        "summary": "Merge gate failing",
        "impact": "Blocks release",
        "done_when": "CI green",
        "needs_you": True,
        "_inbox_project": "agent-plugins",
        "_collector_refs": [],
    }
    base.update(overrides)
    return base


class GoldenAndDeriveTests(unittest.TestCase):
    def test_golden_score_is_79(self):
        g = unified_issues.golden_score_example()
        self.assertEqual(g["score"], 79)
        c = g["components"]
        raw = (40 * c["I"] + 25 * c["R"] + 15 * c["G"] + 10 * c["A"] + 10 * c["B"]) * c["F"]
        self.assertEqual(int(round(raw)), 79)

    def test_derive_prefers_latest_evidence_project(self):
        self.assertEqual(
            unified_issues.derive_project(_finding(latest_evidence={"project": "brandgpt"}, source="samantha:x")),
            "brandgpt",
        )
        self.assertEqual(unified_issues.derive_project(_finding()), "samantha")


class AccountingAndIdentityTests(unittest.TestCase):
    def test_every_input_accounted_with_namespaced_ids(self):
        findings = [
            _finding(finding_key="col-fixture0001aaaa", status="active"),
            _finding(finding_key="col-fixture0002bbbb", status="stale",
                     last_seen="2026-11-01T00:00:00Z", failure_attempt_times=[], confirmed_recovery_count=0),
            _finding(finding_key="col-fixture0003cccc", status="recovered",
                     confirmed_recovery_count=2, failure_attempt_times=[]),
            _finding(finding_key="col-fixture0004dddd", status="active"),
            _finding(finding_key="col-fixture0004dddd", status="active"),  # dup fingerprint
        ]
        bcl = [
            _bcl(id="OBS-02", _inbox_project="agent-plugins", state="blocked"),
            _bcl(id="OBS-02", _inbox_project="likeminded", state="untested",
                 title="Different likeminded OBS-02",
                 last_evidence={"kind": "pass", "at": "2026-12-12T00:00:00Z"},
                 events=[{"kind": "first_seen", "at": "2026-12-01T00:00:00Z"}]),
            _bcl(id="BCL-2", state="resolved",
                 events=[{"kind": "resolved", "at": "2026-12-10T00:00:00+00:00"}]),
            _bcl(id="BCL-3", state="parked"),
        ]
        doc = {
            "generated_at": "2026-12-12T18:00:00Z",
            "findings": findings,
            "snapshot_id": "fix-s1",
            "coverage_gaps": [],
        }
        metas = [
            {"source": "bcl:agent-plugins", "status": "ok", "input_count": 3},
            {"source": "bcl:likeminded", "status": "ok", "input_count": 1},
            {"source": "bcl:bcl-e2e-scratch", "status": "excluded", "input_count": 0,
             "reason": unified_issues.SCRATCH_REASON, "detail": "scratch"},
        ]
        # findings 5 + bcl inputs 4 = 9 (scratch contributes 0)
        payload = unified_issues.merge_inbox(
            findings_doc=doc, bcl_issues=bcl, now=NOW,
            source_metas=metas,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": len(findings)},
        )
        acc = payload["accounting"]
        self.assertTrue(acc["balanced"], acc)
        self.assertEqual(acc["input"], acc["rows"] + acc["excluded_ingested"])
        ids = {r["issue_id"] for r in payload["issues"]}
        self.assertIn("agent-plugins:OBS-02", ids)
        self.assertIn("likeminded:OBS-02", ids)
        self.assertIn(unified_issues.SCRATCH_REASON, acc["excluded_by_reason"])

    def test_explicit_collector_merge_receipt(self):
        key = "col-abcdef0123456789"
        findings = [_finding(finding_key=key, status="active")]
        bcl = [_bcl(
            id="OBS-23",
            _collector_refs=[key],
            title="Voice latency",
        )]
        doc = {"generated_at": "2026-12-12T18:00:00Z", "findings": findings, "snapshot_id": "m1"}
        payload = unified_issues.merge_inbox(
            findings_doc=doc, bcl_issues=bcl, now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 1},
            source_metas=[{"source": "bcl:agent-plugins", "status": "ok", "input_count": 1}],
        )
        ids = [r["issue_id"] for r in payload["issues"]]
        self.assertEqual(ids.count("agent-plugins:OBS-23"), 1)
        self.assertNotIn(key, ids)
        self.assertTrue(any(r.get("basis") == "explicit_observability_issue_ref" for r in payload["merge_receipts"]))
        survivor = next(r for r in payload["issues"] if r["issue_id"] == "agent-plugins:OBS-23")
        self.assertIn(key, survivor["aliases"])


class FreshnessAndRankingTests(unittest.TestCase):
    def test_unknown_timestamp_not_current_and_no_snapshot_at(self):
        issue = _bcl(
            id="BCL-13",
            first_seen={"at": None, "source": "legacy_gap"},
            last_seen_at=None,
            last_evidence=None,
            events=[{"kind": "first_seen", "at": None}],
            attempts=0,
        )
        # strip dated events
        issue["events"] = []
        record = unified_issues.bcl_to_record(issue, now=NOW, project_id="agent-plugins")
        self.assertEqual(record["freshness"], "unknown")
        self.assertEqual(record["score_components"]["F"], unified_issues.F_UNKNOWN)
        self.assertLess(record["score"], 26)

    def test_last_evidence_dict_drives_freshness_and_stale_recheck(self):
        issue = _bcl(
            id="BCL-18",
            last_seen_at=None,
            last_evidence={"kind": "inconclusive", "at": "2026-11-17T13:18:19Z", "summary": "check"},
            events=[{"kind": "inconclusive", "at": "2026-11-17T13:18:19Z", "ref": "check:x:BCL-18"}],
        )
        record = unified_issues.bcl_to_record(issue, now=NOW, project_id="agent-plugins")
        self.assertEqual(record["freshness"], "stale")
        self.assertEqual(record["triage_state"], "needs_recheck")

    def test_recurrence_uses_30d_not_lifetime_and_breadth_unknown(self):
        finding = _finding(
            failed_attempt_count=96,
            # Distinct execution times — identical stamps are one mirrored failure (P1-7)
            failure_attempt_times=[
                "2026-12-10T00:00:00Z",
                "2026-12-11T00:00:00Z",
                "2026-12-12T00:00:00Z",
            ],
            failure_attempt_times_complete=True,
            confirmed_recovery_count=5,  # alone must not force regression
        )
        record = unified_issues.finding_to_record(finding, now=NOW)
        self.assertEqual(record["failed_runs_30d"], 3)
        mirrored = unified_issues.finding_to_record(
            _finding(failure_attempt_times=["2026-12-12T00:00:00Z"] * 3,
                     failure_attempt_times_complete=True, confirmed_recovery_count=0),
            now=NOW,
        )
        self.assertEqual(mirrored["failed_runs_30d"], 1)
        self.assertEqual(record["score_components"]["labels"]["B"], "unknown")
        self.assertEqual(record["score_components"]["B"], 0.0)
        self.assertEqual(record["score_components"]["labels"]["G"], "unknown")

    def test_blocked_does_not_force_functional_impact(self):
        issue = _bcl(state="blocked", title="Something unclear", impact="")
        record = unified_issues.bcl_to_record(issue, now=NOW, project_id="agent-plugins")
        self.assertEqual(record["score_components"]["labels"]["I"], "unknown_impact")
        self.assertEqual(record["score_components"]["I"], unified_issues.I_UNKNOWN)

    def test_critical_current_sorts_first(self):
        critical = _finding(
            finding_key="col-fixture-crit",
            headline="critical workflow outage cannot proceed",
            kind="failure",
            last_seen=NOW.isoformat(),
            failure_attempt_times=[(NOW - timedelta(hours=1)).isoformat()] * 8,
        )
        stale = _finding(
            finding_key="col-fixture-stale",
            status="stale",
            last_seen="2026-11-01T00:00:00Z",
            failure_attempt_times=[],
        )
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": [stale, critical], "snapshot_id": "c1"},
            bcl_issues=[],
            now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 2},
        )
        self.assertEqual(payload["issues"][0]["issue_id"], "col-fixture-crit")


class CompactTests(unittest.TestCase):
    def test_compact_strictly_under_3000_final_bytes(self):
        findings = [
            _finding(
                finding_key=f"col-fixture{i:04d}{'a'*12}",
                headline=("Finding headline with unicode café — " + ("x" * 40)) * 3,
                last_seen="2026-12-12T17:00:00Z",
            )
            for i in range(30)
        ]
        bcl = [_bcl(id=f"BCL-{i}", title=("Title " + "y" * 80), _inbox_project="agent-plugins") for i in range(20)]
        doc = {"generated_at": "2026-12-12T18:00:00Z", "findings": findings, "snapshot_id": "s" * 80}
        payload = unified_issues.merge_inbox(
            findings_doc=doc, bcl_issues=bcl, now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": len(findings)},
            source_metas=[{"source": "bcl:agent-plugins", "status": "ok", "input_count": len(bcl)}],
        )
        packed = unified_issues.compact_inbox(payload, limit=12)
        final = json.dumps(packed["structured"], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.assertLess(len(final), 3000, len(final))
        self.assertEqual(packed["bytes"], len(final))
        # Behavior: compact page is bounded by limit and total rows stay in counts
        self.assertLessEqual(len(packed["structured"]["issues"]), 12)
        self.assertEqual(packed["structured"]["counts"]["rows"], len(payload["issues"]))

    def test_compact_progress_on_oversized_metadata_and_empty(self):
        payload = {
            "snapshot_id": "S" * 500,
            "scope": "all",
            "coverage": {"stale_count": 0, "warning": "W" * 500},
            "counts": {"rows": 0, "active_incidents": 0, "needs_recheck": 0},
            "issues": [],
        }
        packed = unified_issues.compact_inbox(payload, limit=8)
        final = json.dumps(packed["structured"], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.assertLess(len(final), 3000)

    def test_compact_one_oversized_row(self):
        payload = {
            "snapshot_id": "s",
            "scope": "all",
            "coverage": {"stale_count": 0},
            "counts": {"rows": 1, "active_incidents": 1, "needs_recheck": 0},
            "issues": [{
                "issue_id": "id-" + ("z" * 200),
                "title": "t" * 500,
                "why": "w" * 500,
                "consequence": "c" * 500,
                "score": 10,
                "workflow_state": "blocked",
                "freshness": "current",
                "next_action": "inspect",
                "triage_state": "workflow",
            }],
        }
        packed = unified_issues.compact_inbox(payload, limit=8)
        final = json.dumps(packed["structured"], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.assertLess(len(final), 3000)


class PrivacyAndErrorsTests(unittest.TestCase):
    def test_titles_redacted_and_fixture_ids_independent(self):
        finding = _finding(
            finding_key="col-fixture-secret1",
            headline="path /Users/gurusharan/secret and token sk-abcdefghijklmnop",
        )
        record = unified_issues.finding_to_record(finding, now=NOW)
        self.assertNotIn("/Users/gurusharan", record["title"])
        self.assertNotIn("sk-abcdefghijklmnop", record["title"])
        self.assertTrue(record["issue_id"].startswith("col-fixture"))

    def test_missing_findings_is_explicit_source(self):
        doc, meta = unified_issues.load_findings_document(Path("/no/such/findings.json"))
        self.assertEqual(meta["status"], "missing")
        self.assertEqual(meta["error"], "findings_missing")
        payload = unified_issues.merge_inbox(
            findings_doc=doc, bcl_issues=[], now=NOW, findings_meta=meta, source_metas=[],
        )
        self.assertIn("source_unavailable", payload["accounting"]["excluded_by_reason"])


class ReadOnlyAndLoaderTests(unittest.TestCase):
    def test_build_inbox_does_not_write_findings(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "findings.json"
            doc = {"generated_at": "2026-12-12T18:00:00Z", "findings": [_finding()], "snapshot_id": "ro1"}
            path.write_text(json.dumps(doc))
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            with mock.patch.object(unified_issues, "load_bcl_issues_safe", return_value=([], [], [])):
                payload = unified_issues.build_inbox(findings_path=path, now=NOW)
            self.assertTrue(payload["accounting"]["balanced"], payload["accounting"])
            self.assertEqual(
                payload["accounting"]["input"],
                payload["accounting"]["rows"] + payload["accounting"]["excluded_ingested"],
            )
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_loader_discovers_projects_and_namespaces_collisions(self):
        """Loader-level: go through discover + build_issues with temp state_dir fixtures."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Minimal tracker docs for two projects sharing bare OBS-02
            for project, folder, issue_title, status in (
                ("agent-plugins", "ingpoc--agent-plugins", "AP OBS-02", "blocked"),
                ("likeminded", "likeminded", "LM OBS-02", "untested"),
            ):
                proj_dir = root / folder
                proj_dir.mkdir(parents=True)
                tracker = {
                    "title": f"{project} list",
                    "tracking": {
                        "list_id": "1" if project == "agent-plugins" else "bcl-r1",
                        "project": project,
                        "last_written_at": "2026-12-12T10:00:00Z",
                        "plan": {"groups": [{"id": "g1", "status": "open", "finding_ids": ["OBS-02"]}]},
                    },
                    "findings": [{
                        "id": "OBS-02",
                        "title": issue_title,
                        "status": status,
                        "summary": issue_title,
                        "created_at": "2026-12-01T00:00:00Z",
                        "details": {},
                    }],
                }
                name = "132.json" if project == "agent-plugins" else "bcl-r1.json"
                (proj_dir / name).write_text(json.dumps(tracker))
            # Scratch project
            scratch = root / "bcl-e2e-scratch"
            scratch.mkdir()
            (scratch / "list.json").write_text(json.dumps({
                "title": "scratch",
                "tracking": {"list_id": "list", "project": "bcl-e2e-scratch",
                             "last_written_at": "2026-12-12T10:00:00Z",
                             "plan": {"groups": []}},
                "findings": [{"id": "SCRATCH-1", "title": "scratch", "status": "in_progress"}],
            }))

            findings_path = root / "findings.json"
            findings_path.write_text(json.dumps({
                "generated_at": "2026-12-12T18:00:00Z",
                "snapshot_id": "loader1",
                "findings": [_finding()],
                "coverage_gaps": [],
            }))
            before = hashlib.sha256(findings_path.read_bytes()).hexdigest()

            # Patch configured projects / state root via env
            with mock.patch.dict(os.environ, {"BCL_STATE_DIR": str(root)}):
                # round_view discovers from BCL_STATE_DIR
                projects = [p["id"] for p in unified_issues.discover_inbox_projects()]
                self.assertIn("agent-plugins", projects)
                self.assertIn("likeminded", projects)
                self.assertIn("bcl-e2e-scratch", projects)
                issues, metas, _revs = unified_issues.load_bcl_issues_safe()
                scratch_meta = next(m for m in metas if "scratch" in str(m.get("source")))
                self.assertEqual(scratch_meta.get("reason"), unified_issues.SCRATCH_REASON)
                namespaced = {f"{i.get('_inbox_project')}:{i.get('id')}" for i in issues}
                self.assertIn("agent-plugins:OBS-02", namespaced)
                self.assertIn("likeminded:OBS-02", namespaced)
                payload = unified_issues.build_inbox(
                    findings_path=findings_path,
                    bcl_issues=issues,
                    source_metas=metas,
                    now=NOW,
                )
            self.assertEqual(hashlib.sha256(findings_path.read_bytes()).hexdigest(), before)
            ids = {r["issue_id"] for r in payload["issues"]}
            self.assertIn("agent-plugins:OBS-02", ids)
            self.assertIn("likeminded:OBS-02", ids)
            self.assertTrue(payload["accounting"]["input_by_source"].get("findings.json", 0) >= 1)


class ViewerHttpCompactTests(unittest.TestCase):
    def test_http_and_mcp_compact_both_under_budget(self):
        from viewer import inbox_payload

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "findings.json"
            path.write_text(json.dumps({
                "generated_at": "2026-12-12T18:00:00Z",
                "findings": [_finding(finding_key=f"col-fixturehttp{i:02d}", headline="h" * 60)
                             for i in range(15)],
                "snapshot_id": "http1",
            }))
            os.environ["DEVOBS_FINDINGS_JSON"] = str(path)
            try:
                with mock.patch("backend.unified_issues.load_bcl_issues_safe", return_value=([], [], [])):
                    out = inbox_payload({"project": ["all"], "compact": ["1"], "limit": ["8"]})
                raw = json.dumps(out, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                self.assertLess(len(raw), 3000, len(raw))
                self.assertEqual(out.get("kind"), "inbox")
            finally:
                os.environ.pop("DEVOBS_FINDINGS_JSON", None)


class CoverageAgeTests(unittest.TestCase):
    """P1-6: recompute ages at read time from coverage_details.last_event_at / stale_after_s."""

    # Fixed review clock (Asia/Calcutta afternoon Dec 13 ≈ 07:30Z was earlier; use noon Z for 22.6/4.7/2.6d)
    REVIEW_NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)

    def test_coverage_ages_recomputed_from_last_event_at_not_frozen_gap(self):
        # Frozen gap ages pretend the world stopped at collect (~14h earlier) — must be ignored
        # when last_event_at is present. Real last_event timestamps from Mini at review.
        doc = {
            "generated_at": "2026-12-12T18:00:37Z",
            "findings": [],
            "coverage_gaps": [
                {"source": "samantha:voice.log", "status": "stale", "age_seconds": 100},  # lie
                {"source": "agent-plugins:origin-ci", "status": "stale", "age_seconds": 100},
                {"source": "bcl_events", "status": "stale", "age_seconds": 100},
            ],
            "coverage_details": {
                "samantha:samantha-activity.jsonl": {
                    "status": "collected",
                    "collector_heartbeat_at": "2026-12-13T11:55:00Z",
                    "last_event_at": "2026-12-13T11:50:00Z",
                    "stale_after_s": 86400,
                },
                "samantha:voice.log": {
                    "status": "stale",
                    "collector_heartbeat_at": "2026-12-12T18:00:37Z",
                    "last_event_at": "2026-11-20T18:21:32.664000Z",
                    "age_seconds": 1899544,
                    "stale_after_s": 86400,
                },
                "agent-plugins:origin-ci": {
                    "status": "stale",
                    "collector_heartbeat_at": "2026-12-12T18:00:37Z",
                    "last_event_at": "2026-12-08T14:39:53.242075Z",
                    "age_seconds": 357643,
                    "stale_after_s": 86400,
                },
                "bcl_events": {
                    "status": "stale",
                    "collector_heartbeat_at": "2026-12-12T18:00:37Z",
                    "last_event_at": "2026-12-10T17:09:57.497503+00:00",
                    "age_seconds": 175839,
                    "stale_after_s": 86400,
                },
            },
        }
        cov = unified_issues.source_freshness(doc, [], now=self.REVIEW_NOW)
        by = {s["source"]: s for s in cov["sources"]}
        voice = by["samantha:voice.log"]
        ci = by["agent-plugins:origin-ci"]
        bcl = by["bcl_events"]
        activity = by["samantha:samantha-activity.jsonl"]
        # Ages recomputed from last_event_at (~22.6d, ~4.7d, ~2.6d) — not frozen 100s
        # Review reported ~22.6 / ~4.7 / ~2.6 days; tolerate half-day clock skew on the fixed NOW
        self.assertAlmostEqual(voice["age_seconds"] / 86400.0, 22.6, delta=0.2)
        self.assertAlmostEqual(ci["age_seconds"] / 86400.0, 4.7, delta=0.2)
        self.assertAlmostEqual(bcl["age_seconds"] / 86400.0, 2.6, delta=0.2)
        self.assertNotEqual(voice["age_seconds"], 100)
        self.assertEqual(voice["status"], "stale")
        self.assertEqual(ci["status"], "stale")
        self.assertEqual(bcl["status"], "stale")
        self.assertIn(activity["status"], {"ok", "healthy-idle"})
        self.assertTrue(cov["warning"])
        self.assertIn("samantha:voice.log", cov["warning"])
        self.assertRegex(cov["warning"], r"~22\.[67]d")
        self.assertEqual(cov["oldest"]["source"], "samantha:voice.log")

    def test_coverage_status_distinguishes_missing_unavailable_delayed_stale_healthy_idle(self):
        now = self.REVIEW_NOW
        doc = {
            "generated_at": (now - timedelta(hours=2)).isoformat(),
            "findings": [],
            "coverage_gaps": [
                {"source": "late.source", "status": "stale", "stale_after_s": 86400},
            ],
            "coverage_details": {
                "late.source": {
                    "status": "collected",
                    "last_event_at": (now - timedelta(hours=12)).isoformat(),
                    "collector_heartbeat_at": (now - timedelta(minutes=5)).isoformat(),
                    "stale_after_s": 86400,
                },
                "idle.source": {
                    "status": "collected",
                    "last_event_at": (now - timedelta(hours=3)).isoformat(),
                    "collector_heartbeat_at": (now - timedelta(minutes=2)).isoformat(),
                    "stale_after_s": 86400,
                },
            },
        }
        metas = [
            {"source": "bcl:gone", "status": "unavailable", "input_count": 0, "error": "tracker_unavailable"},
            {"source": "bcl:missing", "status": "missing", "input_count": 0, "error": "findings_missing"},
        ]
        cov = unified_issues.source_freshness(doc, metas, now=now)
        by = {s["source"]: s for s in cov["sources"]}
        self.assertEqual(by["late.source"]["status"], "delayed")
        self.assertEqual(by["idle.source"]["status"], "healthy-idle")
        self.assertEqual(by["bcl:gone"]["status"], "unavailable")
        self.assertEqual(by["bcl:missing"]["status"], "missing")
        self.assertTrue(any(s["status"] == "missing" for s in cov["sources"]))


class PaginationTests(unittest.TestCase):
    """P1-7: walk next_cursor to the end; union equals total; no duplicates."""

    def test_paginate_inbox_cursor_walk_covers_all_rows_without_duplicates(self):
        findings = [
            _finding(finding_key=f"col-fixturepage{i:03d}", status="active",
                     last_seen="2026-12-12T17:00:00Z",
                     failure_attempt_times=["2026-12-12T00:00:00Z"])
            for i in range(25)
        ]
        bcl = [
            _bcl(id=f"PAGE-{i}", _inbox_project="agent-plugins",
                 title=f"Page issue {i}",
                 last_evidence={"kind": "fail", "at": "2026-12-12T10:00:00Z", "ref": f"job:j{i}"})
            for i in range(15)
        ]
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": "2026-12-12T18:00:00Z", "findings": findings, "snapshot_id": "page1"},
            bcl_issues=bcl, now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": len(findings)},
            source_metas=[{"source": "bcl:agent-plugins", "status": "ok", "input_count": len(bcl)}],
        )
        total = payload["counts"]["rows"]
        self.assertGreater(total, 10)
        seen = []
        cursor = None
        pages = 0
        while True:
            page = unified_issues.paginate_inbox(payload, limit=7, cursor=cursor)
            pages += 1
            ids = [row["issue_id"] for row in page["issues"]]
            seen.extend(ids)
            if not page.get("more"):
                self.assertIsNone(page.get("next_cursor"))
                break
            cursor = page["next_cursor"]
            self.assertIsNotNone(cursor)
            self.assertIn("|", cursor)  # snapshot|scope|offset binding
            self.assertLess(pages, 50)
        self.assertEqual(len(seen), total)
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(set(seen), {r["issue_id"] for r in payload["issues"]})


class InboxUiContractTests(unittest.TestCase):
    """P1-8/P1-10 via the repo's existing Node extract-and-eval UI test pattern (ui_race.mjs)."""

    def test_inbox_ui_payload_gate_and_row_contract(self):
        import subprocess
        script = ROOT / "tests" / "test_inbox_ui.mjs"
        run = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("PASS isInboxPayload", run.stdout)
        self.assertIn("PASS renderInbox row contract", run.stdout)


if __name__ == "__main__":
    unittest.main()
