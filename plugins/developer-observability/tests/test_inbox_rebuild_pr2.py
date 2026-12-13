"""PR 2 acceptance: reconcile + pure ranking through production build_inbox.

Every case starts with real files on disk and `unified_issues.build_inbox`
(or `load_inventory`). Inline copies of bugs are not mutation evidence —
see scripts/mutate_inbox_pr2.py.
"""
from __future__ import annotations

import json
import math
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend import inbox_authority as authority  # noqa: E402
from backend import inbox_domain as domain  # noqa: E402
from backend import inbox_ingest as ingest  # noqa: E402
from backend import unified_issues  # noqa: E402
from collector import analyze  # noqa: E402
from inbox_prod_helpers import write_findings, write_tracker  # noqa: E402

def _fixed_clock() -> datetime:
    return datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _band_for_score(score: int) -> str:
    """Public band cutoffs (Critical≥25 / High≥20 / Medium≥15 / Low<15)."""
    if score >= 25:
        return "Critical"
    if score >= 20:
        return "High"
    if score >= 15:
        return "Medium"
    return "Low"


class OwnersListIndexing(unittest.TestCase):
    def test_config_owners_map_through_real_ingest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {
                    "samantha": {"label": "Samantha", "owners": ["owner:samantha"]},
                    "likeminded": {"label": "Likeminded", "owners": ["owner:Like-minded-app"]},
                    "agent-plugins": {"label": "Agent Plugins"},
                }
            }))
            findings = write_findings(root, [
                {"finding_key": "col-aaa11111", "owner_ref": "owner:samantha",
                 "status": "active", "kind": "failure",
                 "event_timeline": [{"outcome": "failure", "at": _iso(_fixed_clock() - timedelta(hours=1)), "run_id": "r1"}]},
                {"finding_key": "col-bbb22222", "owner_ref": "owner:Like-minded-app",
                 "status": "active", "kind": "failure",
                 "event_timeline": [{"outcome": "failure", "at": _iso(_fixed_clock() - timedelta(hours=1)), "run_id": "r2"}]},
                {"finding_key": "col-ccc33333", "owner_ref": "owner:unknown-thing",
                 "status": "active", "kind": "failure",
                 "event_timeline": [{"outcome": "failure", "at": _iso(_fixed_clock() - timedelta(hours=1)), "run_id": "r3"}]},
            ])
            write_tracker(root, "agent-plugins", "1", findings=[{"id": "T-1", "status": "untested"}],
                          written=_iso(_fixed_clock()))
            payload = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=_fixed_clock(),
            )
            by_id = {r["id"]: r for r in payload["rows"]}
            self.assertEqual(by_id["col-aaa11111"]["project"], "samantha")
            self.assertEqual(by_id["col-bbb22222"]["project"], "likeminded")
            self.assertEqual(by_id["col-ccc33333"]["project"], "unassigned")


class BuildIsolation(unittest.TestCase):
    """Two build_inbox calls in one process must not leak config or band/score."""

    def test_explicit_config_wins_over_stale_observability_config_env(self):
        import os
        with tempfile.TemporaryDirectory() as stale_td, tempfile.TemporaryDirectory() as td:
            stale_cfg = Path(stale_td) / "config.json"
            # Prior request left env pointing at a config without samantha owners.
            stale_cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            previous = os.environ.get("OBSERVABILITY_CONFIG")
            os.environ["OBSERVABILITY_CONFIG"] = str(stale_cfg)
            try:
                root = Path(td)
                cfg = root / "config.json"
                cfg.write_text(json.dumps({
                    "projects": {
                        "samantha": {"owners": ["owner:samantha"]},
                        "agent-plugins": {"label": "Agent Plugins"},
                    }
                }))
                findings = write_findings(root, [
                    {"finding_key": "col-aaa11111", "owner_ref": "owner:samantha",
                     "status": "active", "kind": "failure",
                     "event_timeline": [{
                         "outcome": "failure",
                         "at": _iso(_fixed_clock() - timedelta(hours=1)),
                         "run_id": "r1",
                     }]},
                ])
                write_tracker(
                    root, "agent-plugins", "1",
                    findings=[{"id": "T-1", "status": "untested"}],
                    written=_iso(_fixed_clock()),
                )
                payload = unified_issues.build_inbox(
                    state_dir=root, findings_path=findings, config_path=cfg, now=_fixed_clock(),
                )
                by_id = {r["id"]: r for r in payload["rows"]}
                self.assertEqual(by_id["col-aaa11111"]["project"], "samantha", by_id["col-aaa11111"])
            finally:
                if previous is None:
                    os.environ.pop("OBSERVABILITY_CONFIG", None)
                else:
                    os.environ["OBSERVABILITY_CONFIG"] = previous

    def test_two_builds_same_key_different_inputs_band_matches_score(self):
        """Same finding_key in two temp roots: each build's band == band_for_score(score)."""
        rows = []
        for impact in ("release_blocker", "functional_failure"):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                timeline = [{
                    "outcome": "pass",
                    "at": _iso(_fixed_clock() - timedelta(days=20)),
                    "run_id": "pass-1",
                    "workflow_id": "wf",
                    "step_id": "s1",
                }]
                for i in range(7):
                    timeline.append({
                        "outcome": "failure",
                        "at": _iso(_fixed_clock() - timedelta(hours=1, minutes=i)),
                        "run_id": f"run-{i}",
                        "workflow_id": "wf",
                        "step_id": "s1",
                    })
                findings = write_findings(root, [{
                    "finding_key": "col-golden79",
                    "owner_ref": "owner:agent-plugins",
                    "status": "active",
                    "kind": "failure",
                    "impact_category": impact,
                    "first_seen_at": _iso(_fixed_clock() - timedelta(days=10)),
                    "failure_attempt_times_complete": True,
                    "affected_scopes": ["h1", "h2", "h3", "h4"],
                    "event_timeline": timeline,
                }])
                cfg = root / "config.json"
                cfg.write_text(json.dumps({
                    "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
                }))
                write_tracker(
                    root, "agent-plugins", "1",
                    findings=[{"id": "pad", "status": "untested"}],
                    written=_iso(_fixed_clock()),
                )
                payload = unified_issues.build_inbox(
                    state_dir=root, findings_path=findings, config_path=cfg, now=_fixed_clock(),
                )
                row = next(r for r in payload["rows"] if r["id"] == "col-golden79")
                rows.append(row)
                self.assertEqual(row["band"], _band_for_score(row["score"]), row)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["score"], 79)
        self.assertEqual(rows[0]["band"], "Critical")
        # Second impact must not keep the first build's Critical if score falls below cutoff.
        self.assertNotEqual(rows[0]["score"], rows[1]["score"])
        self.assertEqual(rows[1]["band"], _band_for_score(rows[1]["score"]), rows[1])
        self.assertGreaterEqual(len({r["band"] for r in rows} | {r["score"] for r in rows}), 2)


class TrailFromHashedJobs(unittest.TestCase):
    def test_inventory_loads_trail_from_hash_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tracker = write_tracker(
                root, "agent-plugins", "120",
                findings=[{"id": "TR-1", "status": "blocked"}],
                written=_iso(_fixed_clock()),
            )
            path_hash = authority.tracker_path_hash(tracker)
            job_dir = root / path_hash
            job_dir.mkdir()
            (job_dir / "events.jsonl").write_text("\n".join([
                json.dumps({"event": "finish", "job_id": "j1", "finding_ids": ["TR-1"],
                            "exit_code": 1, "at": _iso(_fixed_clock())}),
                json.dumps({"event": "issue_failed_first", "finding_ids": ["TR-1"],
                            "at": _iso(_fixed_clock() - timedelta(minutes=5))}),
                json.dumps({"event": "fix_verified", "finding_ids": ["TR-1"],
                            "at": _iso(_fixed_clock() - timedelta(minutes=1))}),
            ]) + "\n")
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root), now=_fixed_clock())
            self.assertIn(path_hash, inv.trail_events_by_hash)
            self.assertEqual(len(inv.trail_events_by_hash[path_hash]), 2)
            self.assertEqual(len(inv.jobs_by_hash.get(path_hash) or []), 1)
            from backend.issue_trail import read_trail_events, trail_scope_key
            emitted = read_trail_events(inventory=inv)
            scoped = trail_scope_key(path_hash, "TR-1")
            self.assertIn(scoped, emitted)
            self.assertEqual(len(emitted[scoped]), 2)
            self.assertNotIn("TR-1", emitted)  # never bare-id across projects
            with self.assertRaises(ValueError):
                read_trail_events(state_dir=root)  # independent scan deleted


class PathHashOnce(unittest.TestCase):
    def test_path_hash_computed_once_per_tracker(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = [{"id": f"ID-{i}", "status": "untested"} for i in range(20)]
            write_tracker(root, "agent-plugins", "50", findings=findings, written=_iso(_fixed_clock()))
            calls = {"n": 0}
            real = authority.tracker_path_hash

            def counted(path):
                calls["n"] += 1
                return real(path)

            original = authority.tracker_path_hash
            authority.tracker_path_hash = counted  # type: ignore
            try:
                inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root), now=_fixed_clock())
                self.assertEqual(len([i for i in inv.issues if i.identity.family == "tracker"]), 20)
                # Once for the tracker document (+ possibly index); never once-per-finding (20+)
                self.assertLessEqual(calls["n"], 3, calls["n"])
            finally:
                authority.tracker_path_hash = original  # type: ignore


class CoverageProducerThroughIngest(unittest.TestCase):
    def test_analyze_build_classes_flow_through_ingest(self):
        stamp = _iso(_fixed_clock())
        stats = {
            "src.missing": {"missing": 1, "skipped": 0, "io_errors": 0, "last_event_at": stamp, "read": False},
            "src.skipped": {"missing": 0, "skipped": 2, "io_errors": 0, "last_event_at": stamp, "read": True},
            "src.io": {"missing": 0, "skipped": 0, "io_errors": 3, "last_event_at": stamp, "read": True},
        }
        doc = analyze.build(events=[], stats=stats, now=_fixed_clock().timestamp())
        self.assertEqual(doc["coverage"]["src.missing"], "missing")
        self.assertEqual(doc["coverage"]["src.skipped"], "skipped")
        self.assertEqual(doc["coverage"]["src.io"], "io_error")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(root, "agent-plugins", "1", findings=[{"id": "X", "status": "untested"}],
                          written=_iso(_fixed_clock()))
            findings_path = root / "findings.json"
            findings_path.write_text(json.dumps(doc))
            inv = ingest.load_inventory(
                ingest.SourcePaths(state_dir=root, findings_path=findings_path), now=_fixed_clock(),
            )
            by_source = {c.source: c.status for c in inv.coverage}
            self.assertEqual(by_source["src.missing"], domain.CoverageStatus.MISSING)
            self.assertEqual(by_source["src.skipped"], domain.CoverageStatus.SKIPPED)
            self.assertEqual(by_source["src.io"], domain.CoverageStatus.IO_ERROR)


class RolloverAmbiguity(unittest.TestCase):
    def test_reverse_direction_older_number_written_later(self):
        """Competing heads: lower PR number with later last_written_at wins (not numeric id)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(
                root, "agent-plugins", "200",
                findings=[{"id": "REV-1", "status": "untested"}],
                written=_iso(_fixed_clock() - timedelta(days=2)),
            )
            write_tracker(
                root, "agent-plugins", "100",
                findings=[{"id": "REV-1", "status": "untested"}],
                written=_iso(_fixed_clock()),  # older number, later write
            )
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root), now=_fixed_clock())
            dated = [
                (str(i.authority.tracker_id), i.authority.written_at.value)
                for i in inv.issues
                if i.identity.key == "REV-1" and isinstance(i.authority.written_at, domain.Known)
            ]
            self.assertEqual(sorted(dated, key=lambda x: x[1])[-1][0], "100")
            self.assertNotIn("missing_write_chronology", {a.code for a in inv.ambiguities})

    def test_missing_last_written_at_is_ambiguity_not_numeric(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(root, "agent-plugins", "10", findings=[{"id": "A-1", "status": "untested"}])
            write_tracker(root, "agent-plugins", "99", findings=[{"id": "A-1", "status": "untested"}])
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root), now=_fixed_clock())
            codes = {a.code for a in inv.ambiguities}
            self.assertIn("missing_write_chronology", codes)
            # Must not invent chronology from numeric id alone
            for issue in inv.issues:
                if issue.identity.key == "A-1":
                    self.assertIsInstance(issue.authority.written_at, domain.Unknown)


class GoldenAndRanking(unittest.TestCase):
    def test_golden_79_arithmetic(self):
        # Contract: round((40I+25R+15G+10A+10B)×F) with golden components → 79 High
        raw = (40 * 0.8) + (25 * 0.75) + (15 * 1.0) + (10 * (1.0 / 3.0)) + (10 * 1.0)
        self.assertEqual(round(raw * 1.0), 79)

    def test_golden_79_through_raw_ingest(self):
        """Seven distinct failed executions + release_blocker + regression + age + breadth + current."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(root, "agent-plugins", "1", findings=[{"id": "pad", "status": "untested"}],
                          written=_iso(_fixed_clock()))
            timeline = []
            # Pass then later failures for G=1
            timeline.append({
                "outcome": "pass", "at": _iso(_fixed_clock() - timedelta(days=20)), "run_id": "pass-1",
                "workflow_id": "wf", "step_id": "s1",
            })
            for i in range(7):
                # Keep newest failure inside the current freshness window (≤6h)
                timeline.append({
                    "outcome": "failure",
                    "at": _iso(_fixed_clock() - timedelta(hours=1, minutes=i)),
                    "run_id": f"run-{i}",
                    "workflow_id": "wf",
                    "step_id": "s1",
                })
            findings = write_findings(root, [{
                "finding_key": "col-golden79",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "impact_category": "release_blocker",
                "first_seen_at": _iso(_fixed_clock() - timedelta(days=10)),
                "failure_attempt_times_complete": True,
                "affected_scopes": ["h1", "h2", "h3", "h4"],
                "event_timeline": timeline,
            }])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}}
            }))
            payload = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=_fixed_clock(),
            )
            row = next(r for r in payload["rows"] if r["id"] == "col-golden79")
            self.assertEqual(row["score"], 79, row)
            # Critical≥25 / High≥20 / Medium≥15 → golden 79 is Critical
            self.assertEqual(row["band"], "Critical")



class ReconcileInvariants(unittest.TestCase):
    def test_permutation_invariant_unions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(root, "agent-plugins", "1", findings=[{"id": "pad", "status": "untested"}],
                          written=_iso(_fixed_clock()))
            timeline_a = [
                {"outcome": "failure", "at": _iso(_fixed_clock() - timedelta(hours=2)), "run_id": "same-run"},
                {"outcome": "failure", "at": _iso(_fixed_clock() - timedelta(hours=1)), "run_id": "same-run"},
                {"outcome": "failure", "at": _iso(_fixed_clock() - timedelta(hours=3)), "run_id": "other-run"},
            ]
            timeline_b = list(reversed(timeline_a))
            scores = []
            for timeline in (timeline_a, timeline_b):
                findings = write_findings(root, [{
                    "finding_key": "col-dup",
                    "owner_ref": "agent-plugins",
                    "status": "active",
                    "kind": "failure",
                    "impact_category": "functional_failure",
                    "event_timeline": timeline,
                    "failure_attempt_times_complete": True,
                }], name=f"f-{len(scores)}.json")
                payload = unified_issues.build_inbox(
                    state_dir=root, findings_path=findings, now=_fixed_clock(),
                )
                row = next(r for r in payload["rows"] if r["id"] == "col-dup")
                scores.append((row["score"], row["components"]["R"]))
            self.assertEqual(scores[0], scores[1])
            # Exactly two distinct failed run_ids after dedupe: min(1, log2(1+2)/4)
            self.assertAlmostEqual(scores[0][1], min(1.0, math.log2(1 + 2) / 4.0), places=6)

    def test_filter_after_merge_identity_invariance(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(
                root, "agent-plugins", "10",
                findings=[{
                    "id": "ADOPT-1",
                    "status": "untested",
                    "details": {"finding_key": "col-adopted"},
                    "impact_category": "functional_failure",
                }],
                written=_iso(_fixed_clock()),
            )
            findings = write_findings(root, [{
                "finding_key": "col-adopted",
                "owner_ref": "likeminded",
                "status": "active",
                "kind": "failure",
                "impact_category": "functional_failure",
                "event_timeline": [
                    {"outcome": "failure", "at": _iso(_fixed_clock() - timedelta(hours=1)), "run_id": "r1"},
                ],
            }])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {
                    "agent-plugins": {"owners": ["owner:agent-plugins"]},
                    "likeminded": {"owners": ["owner:likeminded", "likeminded"]},
                }
            }))
            global_payload = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=_fixed_clock(),
            )
            scoped = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=_fixed_clock(),
                project="agent-plugins",
            )
            # Survivor scores for shared identities match across global vs filter
            g_by = {r["id"]: r["score"] for r in global_payload["rows"]}
            for row in scoped["rows"]:
                if row["id"] in g_by:
                    self.assertEqual(row["score"], g_by[row["id"]], row)

    def test_exact_recurrence_and_breadth(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(root, "agent-plugins", "1", findings=[{"id": "p", "status": "untested"}],
                          written=_iso(_fixed_clock()))
            findings = write_findings(root, [{
                "finding_key": "col-rb",
                "owner_ref": "agent-plugins",
                "status": "active",
                "kind": "failure",
                "impact_category": "functional_failure",
                "affected_scopes": ["a", "b", "c"],
                "failure_attempt_times_complete": True,
                "event_timeline": [
                    {"outcome": "failure", "at": _iso(_fixed_clock() - timedelta(days=1)), "run_id": "u1"},
                    {"outcome": "failure", "at": _iso(_fixed_clock() - timedelta(days=2)), "run_id": "u2"},
                    {"outcome": "failure", "at": _iso(_fixed_clock() - timedelta(days=3)), "run_id": "u3"},
                ],
            }])
            payload = unified_issues.build_inbox(state_dir=root, findings_path=findings, now=_fixed_clock())
            row = next(r for r in payload["rows"] if r["id"] == "col-rb")
            self.assertAlmostEqual(row["components"]["R"], min(1.0, math.log2(1 + 3) / 4.0), places=6)
            self.assertAlmostEqual(row["components"]["B"], min(1.0, 3.0 / 4.0), places=6)


class DispositionAudit(unittest.TestCase):
    def test_seventy_nine_dispositions_audited(self):
        """Public payload exposes disposition counts only (private receipts stay internal)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings_list = []
            # 78 closed without verification + 1 parked
            closed = []
            for i in range(78):
                closed.append({
                    "id": f"DROP-{i:02d}",
                    "status": "verified_fixed",
                    # no verification_evidence → Closed — verification missing
                })
            closed.append({"id": "PARK-00", "status": "parked"})
            write_tracker(root, "agent-plugins", "79", findings=closed, written=_iso(_fixed_clock()))
            findings = write_findings(root, findings_list)
            inv = ingest.load_inventory(
                ingest.SourcePaths(state_dir=root, findings_path=findings), now=_fixed_clock(),
            )
            recheck = [
                i for i in inv.issues
                if i.identity.key.startswith("DROP-")
                and i.closure.triage_hint == domain.TriageHint.CLOSED_VERIFICATION_MISSING
            ]
            parked = [
                i for i in inv.issues
                if i.identity.key == "PARK-00"
            ]
            self.assertEqual(len(recheck), 78)
            self.assertEqual(len(parked), 1)
            payload = unified_issues.build_inbox(state_dir=root, findings_path=findings, now=_fixed_clock())
            self.assertEqual(payload["disposition_counts"].get("needs_recheck"), 78)
            self.assertEqual(payload["disposition_counts"].get("excluded_parked"), 1)
            self.assertNotIn("disposition_receipts", {k for k in payload if not k.startswith("_")})


class DeletedAdapters(unittest.TestCase):
    def test_finding_to_record_and_bcl_to_record_deleted(self):
        with self.assertRaises(AttributeError):
            getattr(unified_issues, "finding_to_record")
        with self.assertRaises(AttributeError):
            getattr(unified_issues, "bcl_to_record")


class GeneratedTimeNotFreshness(unittest.TestCase):
    def test_generated_at_does_not_supply_freshness(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(root, "agent-plugins", "1", findings=[{"id": "p", "status": "untested"}],
                          written=_iso(_fixed_clock()))
            findings = write_findings(
                root,
                [{
                    "finding_key": "col-stale",
                    "owner_ref": "agent-plugins",
                    "status": "active",
                    "kind": "failure",
                    "impact_category": "functional_failure",
                    # Only undated / no evidence events — generated_at must not freshen
                    "event_timeline": [],
                }],
                generated_at=_iso(_fixed_clock()),
            )
            payload = unified_issues.build_inbox(state_dir=root, findings_path=findings, now=_fixed_clock())
            row = next(r for r in payload["rows"] if r["id"] == "col-stale")
            # Unknown freshness floor (contract): no evidence events → F=0.4
            self.assertEqual(row["components"]["F"], 0.4)


if __name__ == "__main__":
    unittest.main()
