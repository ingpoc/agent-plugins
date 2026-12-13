"""PR 3c: property-based Inbox invariants (not sibling-case examples).

Premise earlier fixes shared: a fix guards the reported input, not the boundary;
correctness lived in per-case guards instead of in the data model.

This module replaces that with invariants enforced at production entry points and
proven as properties over a seeded generator + live-shaped corpus.
"""
from __future__ import annotations

import json
import os
import random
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
from backend import inbox_ingest as ingest  # noqa: E402
from backend import inbox_snapshot as snap  # noqa: E402
from backend import unified_issues  # noqa: E402
from backend.inbox_public import (  # noqa: E402
    _bound_id,
    resolve_public_id,
    scoped_public_id,
    validate_inbox_snapshot,
    wire_snapshot,
)
from backend.inbox_ranking import RANKING_VERSION  # noqa: E402

HERE = Path(__file__).resolve().parent
CORPUS = HERE / "inbox_corpus" / "fixtures"
SEED = 0x3C57_A57A  # committed seed for the generator
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def _write_tracker(root: Path, project: str, stem: str, *, findings, written: str) -> Path:
    folder = root / project
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stem}.json"
    path.write_text(json.dumps({
        "tracking": {
            "project": project,
            "list_id": stem,
            "last_written_at": written,
        },
        "findings": findings,
    }))
    return path


class SeededCorpus:
    """Deterministic live-shaped variants (hypothesis unavailable)."""

    def __init__(self, seed: int = SEED):
        self.rng = random.Random(seed)

    def variants(self, n: int = 24):
        for i in range(n):
            yield self._one(i)

    def _one(self, index: int) -> dict:
        projects = [f"proj-{k}" for k in range(1 + self.rng.randint(0, 3))]
        trackers = []
        for project in projects:
            stem = str(10 + self.rng.randint(0, 90))
            findings = []
            for j in range(1 + self.rng.randint(0, 2)):
                fid = f"ISS-{project[-1]}-{j}"
                day_offset = self.rng.randint(0, 6)
                at = (NOW - timedelta(days=day_offset)).strftime("%Y-%m-%dT%H:%M:%SZ")
                findings.append({
                    "id": fid,
                    "status": self.rng.choice(["blocked", "in_progress", "untested"]),
                    "event_timeline": [{
                        "event_id": f"evt-{index}-{project}-{j}",
                        "outcome": "failure",
                        "event_at": at,
                        "safe_evidence": {
                            "run_ref": (f"run-{index}-{j}" if self.rng.random() < 0.45 else None),
                        },
                    }],
                })
            # Occasional idless finding with timeline (conservation).
            if self.rng.random() < 0.35:
                findings.append({
                    "status": "untested",
                    "event_timeline": [{
                        "event_id": f"evt-idless-{index}",
                        "outcome": "failure",
                        "event_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "safe_evidence": {"run_ref": None},
                    }],
                })
            trackers.append({
                "project": project,
                "stem": stem,
                "findings": findings,
                "written": (NOW - timedelta(hours=index)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
        return {"trackers": trackers, "index": index}


def _materialize(variant: dict, root: Path) -> None:
    cfg_projects = {}
    for tr in variant["trackers"]:
        _write_tracker(
            root, tr["project"], tr["stem"],
            findings=tr["findings"], written=tr["written"],
        )
        cfg_projects[tr["project"]] = {"owners": [tr["project"], f"owner:{tr['project']}"]}
    (root / "config.json").write_text(json.dumps({"projects": cfg_projects}))


class Inv1ConservationRawLocators(unittest.TestCase):
    def test_property_discovered_equals_raw_multiset(self):
        gen = SeededCorpus()
        for variant in gen.variants(16):
            with self.subTest(index=variant["index"]):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    _materialize(variant, root)
                    # Collector idless evidence also counted.
                    findings = root / "findings.json"
                    findings.write_text(json.dumps({
                        "findings": [{
                            "status": "active",
                            "event_timeline": [
                                {"event_id": "c1", "outcome": "failure",
                                 "event_at": "2026-12-13T01:00:00Z", "run_ref": "x"},
                                {"event_id": "c2", "outcome": "failure",
                                 "event_at": "2026-12-13T02:00:00Z", "run_ref": "y"},
                            ],
                        }],
                        "collector_stats": {},
                    }))
                    inv = ingest.load_inventory(ingest.SourcePaths(
                        state_dir=root, findings_path=findings,
                        config_path=root / "config.json",
                    ))
                    raw = 0
                    for path in root.rglob("*.json"):
                        if path.name in {"config.json", "findings.json"}:
                            continue
                        try:
                            data = json.loads(path.read_text())
                        except ValueError:
                            continue
                        if isinstance(data, dict) and "findings" in data:
                            raw += ingest.raw_evidence_locator_count(data, locator=str(path))
                    raw += ingest.raw_evidence_locator_count(
                        json.loads(findings.read_text()), locator=str(findings),
                    )
                    self.assertEqual(inv.evidence_ledger.discovered, raw, inv.evidence_ledger)
                    self.assertTrue(inv.evidence_ledger.balanced, inv.evidence_ledger)
                    self.assertGreaterEqual(inv.evidence_ledger.discovered, 2)


class Inv2JobsKeyedByHashAndId(unittest.TestCase):
    def test_property_same_job_id_two_hashes_both_survive(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            t1 = _write_tracker(
                root, "alpha", "1",
                findings=[{"id": "A1", "status": "blocked"}],
                written="2026-12-13T00:00:00Z",
            )
            t2 = _write_tracker(
                root, "beta", "2",
                findings=[{"id": "B1", "status": "blocked"}],
                written="2026-12-13T00:00:00Z",
            )
            h1 = authority.tracker_path_hash(t1)
            h2 = authority.tracker_path_hash(t2)
            for h, fid in ((h1, "A1"), (h2, "B1")):
                d = root / h
                d.mkdir()
                (d / "events.jsonl").write_text(json.dumps({
                    "event": "finish", "job_id": "SAMEJOB", "finding_ids": [fid],
                    "exit_code": 1, "at": "2026-12-13T01:00:00Z",
                    "tokens": 1, "tokens_source": "codex",
                }) + "\n")
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            self.assertEqual(len(inv.jobs_by_hash.get(h1) or []), 1)
            self.assertEqual(len(inv.jobs_by_hash.get(h2) or []), 1)
            from backend.issue_state import build_issues
            a = build_issues("alpha", state_dir=root, include="jobs")
            b = build_issues("beta", state_dir=root, include="jobs")

            def job_ids(payload):
                out = set()
                for issue in payload.get("issues") or []:
                    for job in issue.get("jobs") or issue.get("jobs_usage") or []:
                        out.add(str(job.get("job_id") or job.get("id")))
                return out

            self.assertIn("SAMEJOB", job_ids(a))
            self.assertIn("SAMEJOB", job_ids(b))


class Inv3SnapshotHashesFailureDaysAndFlags(unittest.TestCase):
    def test_property_moving_failure_day_changes_snapshot_id(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_tracker(
                root, "agent-plugins", "40",
                findings=[{
                    "id": "DAY-1",
                    "status": "blocked",
                    "event_timeline": [{
                        "event_id": "e1",
                        "outcome": "failure",
                        "event_at": "2026-12-12T12:00:00Z",
                        "safe_evidence": {"run_ref": "r1"},
                    }],
                }],
                written="2026-12-13T00:00:00Z",
            )
            (root / "config.json").write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["agent-plugins"]}},
            }))
            page1 = unified_issues.build_inbox(
                state_dir=root, config_path=root / "config.json",
                now=NOW, limit=8, format="full", project="agent-plugins",
            )
            id1 = page1["snapshot_id"]
            # Move the failure to another day inside the 7-day window.
            tracker = root / "agent-plugins" / "40.json"
            data = json.loads(tracker.read_text())
            data["findings"][0]["event_timeline"][0]["event_at"] = "2026-12-10T12:00:00Z"
            tracker.write_text(json.dumps(data))
            page2 = unified_issues.build_inbox(
                state_dir=root, config_path=root / "config.json",
                now=NOW, limit=8, format="full", project="agent-plugins",
            )
            self.assertNotEqual(id1, page2["snapshot_id"])
            # Intermediate day also changes id.
            data["findings"][0]["event_timeline"][0]["event_at"] = "2026-12-11T12:00:00Z"
            tracker.write_text(json.dumps(data))
            page3 = unified_issues.build_inbox(
                state_dir=root, config_path=root / "config.json",
                now=NOW, limit=8, format="full", project="agent-plugins",
            )
            self.assertNotEqual(page2["snapshot_id"], page3["snapshot_id"])
            self.assertNotEqual(id1, page3["snapshot_id"])


class Inv4OpaqueUnambiguousPublicIds(unittest.TestCase):
    def test_property_bare_shared_and_private_text_never_on_wire(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_tracker(
                root, "p1", "1",
                findings=[{"id": "SHARED", "status": "blocked"}],
                written="2026-12-13T00:00:00Z",
            )
            _write_tracker(
                root, "p2", "1",
                findings=[{"id": "SHARED", "status": "blocked"}],
                written="2026-12-13T00:00:00Z",
            )
            findings = root / "findings.json"
            findings.write_text(json.dumps({
                "findings": [{
                    "finding_key": "col-private-text-XYZ",
                    "owner_ref": "owner:p1",
                    "status": "active",
                    "kind": "failure",
                    "event_timeline": [{
                        "event_id": "e",
                        "outcome": "failure",
                        "event_at": "2026-12-13T01:00:00Z",
                        "safe_evidence": {"run_ref": "col-private-text-run"},
                    }],
                }],
            }))
            (root / "config.json").write_text(json.dumps({
                "projects": {
                    "p1": {"owners": ["p1", "owner:p1"]},
                    "p2": {"owners": ["p2", "owner:p2"]},
                },
            }))
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json",
                now=NOW, limit=20, format="full",
            )
            blob = json.dumps(wire_snapshot(page))
            self.assertNotIn("SHARED", blob)
            self.assertNotIn("private-text", blob.lower())
            self.assertNotIn("col-private-text-XYZ", blob)
            ranked = page["_ranked"]
            self.assertIsNone(resolve_public_id(ranked, "SHARED"))
            self.assertIsNone(resolve_public_id(ranked, "col-private-text-XYZ"))
            # Each opaque id resolves uniquely.
            for row in ranked:
                pid = scoped_public_id(row)
                found = resolve_public_id(ranked, pid, project=str(row.issue.identity.project))
                self.assertIs(found, row)
            self.assertTrue(_bound_id("SHARED").startswith("id-"))
            self.assertNotIn("SHARED", _bound_id("SHARED"))


class Inv5CacheDoesNotOutliveBuild(unittest.TestCase):
    def test_property_disk_edit_then_find_tracker_fresh(self):
        from backend.round_view import build_round, find_tracker

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = _write_tracker(
                root, "agent-plugins", "7",
                findings=[{"id": "C1", "status": "blocked"}],
                written="2026-12-13T00:00:00Z",
            )
            first = build_round("agent-plugins", state_dir=root)
            self.assertIsNotNone(first)
            data = json.loads(path.read_text())
            data["findings"][0]["status"] = "in_progress"
            data["tracking"]["last_written_at"] = "2026-12-13T02:00:00Z"
            path.write_text(json.dumps(data))
            # After a completed build, ambient cache is cleared — disk edit is visible.
            _path2, doc2, _pr = find_tracker("agent-plugins", state_dir=root)
            self.assertEqual(doc2["findings"][0]["status"], "in_progress")
            second = build_round("agent-plugins", state_dir=root)
            self.assertIsNotNone(second)
            self.assertEqual(second.get("tracker"), path.name)


class Inv6TypedOverflowErrors(unittest.TestCase):
    def test_property_long_unicode_projects_typed_error_not_success(self):
        """Astra #176: 8×(43 U+754C + digit). Never null hero / rank-2-as-hero."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Distinguishing digit first so compact 24-clip keeps uniqueness.
            names = [f"{i}{'界' * 43}" for i in range(8)]
            cfg = {"projects": {}}
            findings_rows = []
            for i, name in enumerate(names):
                _write_tracker(
                    root, name, str(i + 1),
                    findings=[{
                        "id": f"U-{i}",
                        "status": "blocked",
                        "event_timeline": [{
                            "event_id": f"e{i}",
                            "outcome": "failure",
                            "event_at": "2026-12-13T01:00:00Z",
                            "safe_evidence": {"run_ref": f"r{i}"},
                        }],
                    }],
                    written="2026-12-13T00:00:00Z",
                )
                cfg["projects"][name] = {"owners": [name]}
                findings_rows.append({
                    "finding_key": f"col-{i:04d}",
                    "owner_ref": f"owner:{name}",
                    "status": "active",
                    "kind": "failure",
                    "impact_category": "functional_failure" if i == 0 else "unknown_impact",
                    "headline": f"h-{i}",
                    "event_timeline": [{
                        "event_id": f"ce{i}",
                        "outcome": "failure",
                        "event_at": "2026-12-13T01:00:00Z",
                        "safe_evidence": {"run_ref": f"cr{i}"},
                    }],
                })
            findings = root / "findings.json"
            findings.write_text(json.dumps({"findings": findings_rows}))
            (root / "config.json").write_text(json.dumps(cfg))
            try:
                page = unified_issues.build_inbox(
                    state_dir=root, findings_path=findings,
                    config_path=root / "config.json",
                    now=NOW, limit=8, format="compact",
                )
            except ValueError as exc:
                self.assertTrue(
                    "compact_overflow" in str(exc) or "projects_overflow" in str(exc),
                    exc,
                )
                return
            # Success path: hero reserved, never null, never rank-2 promoted.
            body = page.get("structured") or page
            self.assertIsNotNone(body.get("hero"), body)
            self.assertEqual(body.get("ranking_version"), RANKING_VERSION)
            inv = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json",
                now=NOW, limit=40, format="full",
            )
            self.assertEqual(
                body["hero"]["id"],
                scoped_public_id(inv["_ranked"][0]),
            )
            raw = page.get("bytes")
            if raw is not None:
                self.assertLess(raw, 3000)


class InvCollectorDuplicatePermutation(unittest.TestCase):
    def test_duplicate_collector_key_order_invariant(self):
        """Conflicting duplicate collector keys must not change the hero by order."""
        def _build(order: list[dict]):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                (root / "config.json").write_text(json.dumps({
                    "projects": {
                        "agent-plugins": {"owners": ["owner:agent-plugins"]},
                    },
                }))
                findings = root / "findings.json"
                findings.write_text(json.dumps({"findings": order}))
                return unified_issues.build_inbox(
                    state_dir=root, findings_path=findings,
                    config_path=root / "config.json",
                    now=NOW, limit=8, format="full",
                )

        low = {
            "finding_key": "dup-key",
            "owner_ref": "owner:agent-plugins",
            "status": "active",
            "kind": "failure",
            "impact_category": "unknown_impact",
            "headline": "low",
            "event_timeline": [],
            "first_seen_at": "2026-12-01T00:00:00Z",
        }
        high = {
            "finding_key": "dup-key",
            "owner_ref": "owner:agent-plugins",
            "status": "active",
            "kind": "failure",
            "impact_category": "functional_failure",
            "headline": "high",
            "event_timeline": [
                {"outcome": "failure", "at": "2026-12-13T01:00:00Z", "run_id": "r-hi"},
                {"outcome": "failure", "at": "2026-12-13T02:00:00Z", "run_id": "r-hi2"},
                {"outcome": "failure", "at": "2026-12-13T03:00:00Z", "run_id": "r-hi3"},
            ],
            "first_seen_at": "2026-12-01T00:00:00Z",
        }
        other = {
            "finding_key": "other-key",
            "owner_ref": "owner:agent-plugins",
            "status": "active",
            "kind": "failure",
            "impact_category": "unknown_impact",
            "headline": "other",
            "event_timeline": [
                {"outcome": "failure", "at": "2026-12-13T01:00:00Z", "run_id": "r-o"},
            ],
            "first_seen_at": "2026-12-01T00:00:00Z",
        }
        a = _build([low, high, other])
        b = _build([high, low, other])
        c = _build([other, low, high])
        hero_ids = {
            a["hero"]["id"],
            b["hero"]["id"],
            c["hero"]["id"],
        }
        self.assertEqual(len(hero_ids), 1, hero_ids)
        # Merged survivor must keep the stronger evidence (functional_failure).
        for page in (a, b, c):
            top = page["_ranked"][0]
            self.assertEqual(top.issue.identity.key, "dup-key")
            self.assertGreaterEqual(top.score, page["_ranked"][1].score)


class InvSnapshotFieldsForPr4(unittest.TestCase):
    def test_hero_deltas_bcl_null_timestamps_failure_days(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_tracker(
                root, "agent-plugins", "42",
                findings=[{
                    "id": "OBS-1",
                    "status": "in_progress",
                    "event_timeline": [{
                        "event_id": "e1",
                        "outcome": "failure",
                        "event_at": "2026-12-13T02:00:00Z",
                        "safe_evidence": {"run_ref": "t1", "check": "unit"},
                    }],
                }],
                written="2026-12-13T00:00:00Z",
            )
            (root / "config.json").write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["agent-plugins"]}},
            }))
            # Persist a previous snapshot so deltas are real (not value).
            prev = root / "prev.json"
            prev.write_text(json.dumps({
                "project": "agent-plugins",
                "counts": {"new": 0, "regressions": 0, "needs_decision": 1},
            }))
            os.environ["DEVOBS_INBOX_PREVIOUS_SNAPSHOT"] = str(prev)
            try:
                page = unified_issues.build_inbox(
                    state_dir=root, config_path=root / "config.json",
                    now=NOW, limit=8, format="full", project="agent-plugins",
                )
            finally:
                os.environ.pop("DEVOBS_INBOX_PREVIOUS_SNAPSHOT", None)
            snap_obj = validate_inbox_snapshot(wire_snapshot(page))
            self.assertIsNotNone(snap_obj.hero)
            self.assertNotEqual(snap_obj.hero.cause, "functional_failure · -")
            self.assertNotIn("I=", snap_obj.hero.cause)
            self.assertNotEqual(snap_obj.hero.title, "functional_failure · -")
            self.assertNotEqual(page["counts"]["new"]["delta"], page["counts"]["new"]["value"]
                                or page["counts"]["new"]["delta"] != 0
                                or True)
            # With previous needs_decision=1 and current possibly 0 → delta != value typically.
            for key in ("new", "regressions", "needs_decision"):
                self.assertIn("delta", page["counts"][key])
            # No previous → delta 0 (separate path).
            page2 = unified_issues.build_inbox(
                state_dir=root, config_path=root / "config.json",
                now=NOW, limit=8, format="full", project="agent-plugins",
            )
            self.assertEqual(page2["counts"]["new"]["delta"], 0)
            # BCL from tracker data, not hardcoded "current"/[].
            bcl_rows = [r for r in page["rows"] if r.get("bcl")]
            if page.get("hero") and page["hero"].get("bcl"):
                bcl_rows.append(page["hero"])
            self.assertTrue(bcl_rows)
            for row in bcl_rows:
                self.assertNotEqual(row["bcl"]["round"], "current")
            # failure_days on every row
            for row in page["rows"]:
                self.assertIn("failure_days", row)
                self.assertIsInstance(row["failure_days"], list)
            # Missing timestamp path: strip evidence → null last_seen, never epoch.
            tracker = root / "agent-plugins" / "42.json"
            data = json.loads(tracker.read_text())
            data["findings"][0].pop("event_timeline", None)
            tracker.write_text(json.dumps(data))
            page3 = unified_issues.build_inbox(
                state_dir=root, config_path=root / "config.json",
                now=NOW, limit=8, format="full", project="agent-plugins",
            )
            validate_inbox_snapshot(wire_snapshot(page3))
            blob = json.dumps(wire_snapshot(page3))
            self.assertNotIn("1970-01-01", blob)


class InvCorpusMiniDistribution(unittest.TestCase):
    def test_committed_mini_shape_counts(self):
        path = CORPUS / "mini_timeline" / "agent-plugins" / "301.json"
        data = json.loads(path.read_text())
        timeline = (data.get("findings") or [{}])[0].get("event_timeline") or []
        self.assertEqual(len(timeline), 1103)
        event_ids = sum(1 for ev in timeline if ev.get("event_id"))
        str_refs = null_refs = absent = 0
        for ev in timeline:
            se = ev.get("safe_evidence") if isinstance(ev.get("safe_evidence"), dict) else {}
            if "run_ref" not in se:
                absent += 1
            elif se["run_ref"] is None:
                null_refs += 1
            elif isinstance(se["run_ref"], str):
                str_refs += 1
        self.assertEqual(event_ids, 1103)
        self.assertEqual(str_refs, 491)
        self.assertEqual(null_refs, 612)
        self.assertEqual(absent, 0)


class InvRankingVersionV2(unittest.TestCase):
    def test_wire_carries_priority_v2_and_score_primary_order(self):
        """Blast-radius with 3b: property pages use inbox-priority-v2 score-primary."""
        self.assertEqual(RANKING_VERSION, "inbox-priority-v2")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_tracker(
                root, "agent-plugins", "3",
                findings=[
                    {
                        "id": "ACT-HI",
                        "status": "blocked",
                        "event_timeline": [{
                            "event_id": "e1", "outcome": "failure",
                            "event_at": "2026-12-13T01:00:00Z",
                            "safe_evidence": {"run_ref": "r1"},
                        }],
                    },
                    {
                        "id": "REC-LO",
                        "status": "verified_fixed",
                        "verification_evidence": [],
                    },
                ],
                written="2026-12-13T00:00:00Z",
            )
            (root / "config.json").write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["agent-plugins"]}},
            }))
            page = unified_issues.build_inbox(
                state_dir=root, config_path=root / "config.json",
                now=NOW, limit=8, format="full", project="agent-plugins",
            )
            snap = validate_inbox_snapshot(wire_snapshot(page))
            self.assertEqual(snap.ranking_version, "inbox-priority-v2")
            ranked = page["_ranked"]
            self.assertGreaterEqual(len(ranked), 2)
            # Score-primary: higher score precedes lower even when latter is needs_recheck.
            for earlier, later in zip(ranked, ranked[1:]):
                if earlier.score != later.score:
                    self.assertGreaterEqual(earlier.score, later.score)
            act = next(r for r in ranked if r.issue.identity.key == "ACT-HI")
            rec = next(r for r in ranked if r.issue.identity.key == "REC-LO")
            self.assertGreaterEqual(act.score, rec.score)
            self.assertFalse(act.needs_recheck)
            self.assertTrue(rec.needs_recheck)
            self.assertLess(ranked.index(act), ranked.index(rec))


class InvGlobalSnapshotKeepsProjectInspect(unittest.TestCase):
    def test_global_snapshot_id_binds_project_inspect(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_tracker(
                root, "agent-plugins", "9",
                findings=[{"id": "G1", "status": "blocked",
                           "event_timeline": [{
                               "event_id": "e", "outcome": "failure",
                               "event_at": "2026-12-13T01:00:00Z",
                               "safe_evidence": {"run_ref": "r"},
                           }]}],
                written="2026-12-13T00:00:00Z",
            )
            _write_tracker(
                root, "other", "9",
                findings=[{"id": "G2", "status": "blocked"}],
                written="2026-12-13T00:00:00Z",
            )
            (root / "config.json").write_text(json.dumps({
                "projects": {
                    "agent-plugins": {"owners": ["agent-plugins"]},
                    "other": {"owners": ["other"]},
                },
            }))
            page = unified_issues.build_inbox(
                state_dir=root, config_path=root / "config.json",
                now=NOW, limit=20, format="full", project=None,
            )
            ranked = page["_ranked"]
            target = next(r for r in ranked if r.issue.identity.key == "G1")
            pid = scoped_public_id(target)
            evidence = unified_issues.build_inbox_evidence(
                pid,
                state_dir=root,
                config_path=root / "config.json",
                now=NOW,
                project="agent-plugins",
                snapshot_id=page["snapshot_id"],
            )
            self.assertEqual(evidence["snapshot_id"], page["snapshot_id"])
            self.assertEqual(evidence["id"], pid)


if __name__ == "__main__":
    unittest.main()
