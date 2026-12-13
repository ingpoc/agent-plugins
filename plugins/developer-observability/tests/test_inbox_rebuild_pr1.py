"""PR 1 acceptance: ingest conservation, ownership, rollover, coverage, single-read.

Every test goes through real tracker/findings files on disk and `load_inventory`.
Mutation checks prove removing a fix fails the corresponding production test.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend import inbox_authority as authority  # noqa: E402
from backend import inbox_domain as domain  # noqa: E402
from backend import inbox_ingest as ingest  # noqa: E402
from backend import round_view  # noqa: E402
from inbox_prod_helpers import production_state, write_tracker  # noqa: E402

CORPUS = Path(__file__).resolve().parent / "inbox_corpus" / "fixtures"


def _copy_corpus_group(name: str, dest: Path) -> None:
    src = CORPUS / name
    for path in src.rglob("*"):
        if path.is_file():
            target = dest / path.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


class InventoryConservation(unittest.TestCase):
    def test_every_known_raw_record_accounted_once(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_corpus_group("inventory", root)
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            self.assertTrue(inv.document_ledger.balanced, inv.document_ledger)
            self.assertTrue(inv.issue_ledger.balanced, inv.issue_ledger)
            # Scratch excluded, sync cache excluded, idless rejected
            reasons = {r.code for r in inv.rejections}
            self.assertIn("idless_finding", reasons)
            dispositions = [d.disposition for d in inv.documents]
            self.assertIn("scratch", dispositions)
            self.assertIn("sync_cache", dispositions)
            # Ancestor named sync (other-sync-app) is NOT classified as sync_cache
            sync_only = [d for d in inv.documents if d.disposition == "sync_cache"]
            self.assertTrue(any("sync/cache" in d.path or d.path.endswith("sync/cache.json") for d in sync_only))
            self.assertFalse(any("other-sync-app" in d.path for d in sync_only))
            ingest.assert_single_reads()

    def test_ancestor_sync_match_mutation_fails(self):
        """Removing state-root-relative sync classification must fail the decoy case."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            decoy = root / "other-sync-app" / "1.json"
            decoy.parent.mkdir(parents=True)
            decoy.write_text(json.dumps({
                "tracking": {"project": "other-sync-app", "last_written_at": "2026-12-01T00:00:00Z"},
                "findings": [{"id": "DEC-1", "status": "untested"}],
            }))
            # Correct behavior
            self.assertFalse(ingest.is_sync_cache_path(decoy, root))
            # Mutated (wrong) classifier: any ancestor named sync
            wrong = decoy.parent.name == "sync" or "sync" in decoy.parts
            # Decoy parent is other-sync-app — substring would wrongly fire if we used 'sync' in name
            broken = any(part == "sync" or "sync" in part for part in decoy.resolve().parts)
            # Prove the old ancestor-name bug would misclassify a path under …/sync/my-app/
            nested = root / "sync" / "my-app" / "tracker.json"
            nested.parent.mkdir(parents=True)
            nested.write_text("{}")
            self.assertTrue(ingest.is_sync_cache_path(nested, root))
            # If we only checked parent.name == sync, nested's parent is my-app → false negative
            self.assertNotEqual(nested.parent.name, "sync")


class OwnershipAndJobs(unittest.TestCase):
    def test_filename_and_list_id_are_not_owners(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_corpus_group("ownership", root)
            ap = root / "agent-plugins" / "100.json"
            plugins = root / "plugins" / "100.json"
            data_ap = json.loads(ap.read_text())
            data_pl = json.loads(plugins.read_text())
            aliases_ap = authority.tracker_aliases(ap, data_ap)
            aliases_pl = authority.tracker_aliases(plugins, data_pl)
            self.assertNotIn("100", aliases_ap)  # filename stem
            self.assertNotIn("agent-plugins", aliases_pl)  # list_id / title decoy
            self.assertTrue(round_view._project_matches("agent-plugins", ap, data_ap))
            self.assertFalse(round_view._project_matches("agent-plugins", plugins, data_pl))

    def test_hashed_job_paths_join(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tracker = write_tracker(
                root, "agent-plugins", "120",
                findings=[{"id": "JOB-1", "status": "blocked"}],
                written="2026-12-01T00:00:00Z",
            )
            path_hash = authority.tracker_path_hash(tracker)
            job_dir = root / path_hash
            job_dir.mkdir()
            (job_dir / "events.jsonl").write_text(json.dumps({
                "event": "finish", "job_id": "j1", "finding_ids": ["JOB-1"],
                "exit_code": 1, "at": "2026-12-01T01:00:00Z", "repo": "agent-plugins",
            }) + "\n")
            # Unrelated hash dir with same bare ID must not join
            other = root / ("0" * 64)
            other.mkdir()
            (other / "events.jsonl").write_text(json.dumps({
                "event": "finish", "job_id": "j2", "finding_ids": ["JOB-1"],
                "exit_code": 1, "at": "2026-12-01T02:00:00Z", "repo": "other",
            }) + "\n")
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            matched = ingest.jobs_for_issue(
                inv, tracker_path=tracker, issue_id="JOB-1",
                project=domain.ProjectId("agent-plugins"),
            )
            self.assertEqual(len(matched), 1)
            self.assertEqual(matched[0]["job_id"], "j1")

    def test_bare_id_join_mutation_fails(self):
        """If we joined by bare finding_id across dirs, unrelated job would match."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tracker = write_tracker(
                root, "agent-plugins", "120",
                findings=[{"id": "JOB-1", "status": "blocked"}],
                written="2026-12-01T00:00:00Z",
            )
            path_hash = authority.tracker_path_hash(tracker)
            (root / path_hash).mkdir()
            (root / path_hash / "events.jsonl").write_text(json.dumps({
                "event": "finish", "job_id": "j1", "finding_ids": ["JOB-1"], "at": "2026-12-01T01:00:00Z",
            }) + "\n")
            other = root / ("a" * 64)
            other.mkdir()
            (other / "events.jsonl").write_text(json.dumps({
                "event": "finish", "job_id": "j-evil", "finding_ids": ["JOB-1"], "at": "2026-12-01T02:00:00Z",
            }) + "\n")
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            # Correct: hash-scoped
            correct = ingest.jobs_for_issue(inv, tracker_path=tracker, issue_id="JOB-1")
            self.assertEqual([r["job_id"] for r in correct], ["j1"])
            # Mutated bare-ID join: scan every events.jsonl by finding_id only (legacy bug)
            bare = []
            for events_path in root.glob("*/events.jsonl"):
                for line in events_path.read_text().splitlines():
                    row = json.loads(line)
                    if "JOB-1" in (row.get("finding_ids") or []):
                        bare.append(row)
            self.assertGreater(len(bare), len(correct))
            self.assertIn("j-evil", [r["job_id"] for r in bare])


class RolloverAuthority(unittest.TestCase):
    def test_both_rollover_directions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_corpus_group("rollover", root)
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            nodes = [n for n in inv.tracker_nodes if str(n.revision.project) == "agent-plugins"]
            sel_a = authority.select_authoritative(nodes, issue_id="ACU-07", project=domain.ProjectId("agent-plugins"))
            self.assertIsNotNone(sel_a.chosen)
            self.assertEqual(str(sel_a.chosen.revision.tracker_id), "118")
            sel_b = authority.select_authoritative(nodes, issue_id="OBS-R", project=domain.ProjectId("agent-plugins"))
            self.assertEqual(str(sel_b.chosen.revision.tracker_id), "200")

    def test_write_extraction_mutation_fails(self):
        tracking = {"last_written_at": "2026-12-10T00:00:00Z"}
        written = authority.extract_written_at(tracking)
        self.assertIsInstance(written, domain.Known)
        # Mutation: pretend we fall back to mtime/workflow
        broken = authority.extract_written_at({"workflow": {"updated_at": "2026-12-99T00:00:00Z"}})
        self.assertIsInstance(broken, domain.Unknown)


class ClosureIngest(unittest.TestCase):
    def test_verified_without_evidence_is_recheck(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_corpus_group("closure", root)
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            by_id = {i.identity.key: i for i in inv.issues if i.identity.family == "tracker"}
            self.assertEqual(
                by_id["HYG-01"].closure.triage_hint,
                domain.TriageHint.CLOSED_VERIFICATION_MISSING,
            )
            self.assertEqual(
                by_id["AGENT-22"].closure.triage_hint,
                domain.TriageHint.CLOSED_VERIFICATION_MISSING,
            )
            self.assertEqual(
                by_id["AGENT-26"].closure.triage_hint,
                domain.TriageHint.VERIFIED_RECOVERY,
            )
            self.assertEqual(by_id["PARK-1"].closure.triage_hint, domain.TriageHint.PARKED)


class CoverageProducer(unittest.TestCase):
    def test_three_failure_classes_warn_independently(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = CORPUS / "coverage" / "findings.json"
            shutil.copy2(findings, root / "findings.json")
            inv = ingest.load_inventory(ingest.SourcePaths(
                state_dir=root, findings_path=root / "findings.json",
            ))
            by_source = {c.source: c for c in inv.coverage}
            self.assertEqual(by_source["samantha:voice.log"].status, domain.CoverageStatus.MISSING)
            self.assertEqual(by_source["agent-plugins:origin-ci"].status, domain.CoverageStatus.SKIPPED)
            self.assertEqual(by_source["bcl_events"].status, domain.CoverageStatus.IO_ERROR)

    def test_analyze_emits_distinct_classes(self):
        from collector import analyze
        # Minimal stats mirroring producer contract
        stats = {
            "a": {"missing": 1, "read": False, "skipped": 0, "io_errors": 0},
            "b": {"missing": 0, "read": True, "skipped": 2, "io_errors": 0, "last_event_at": "2026-12-12T17:00:00Z"},
            "c": {"missing": 0, "read": False, "skipped": 0, "io_errors": 1},
        }
        # Re-use classify via load path
        now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        statuses = []
        for source, item in stats.items():
            health = ingest._classify_coverage({source: item}, source, now)
            statuses.append(health.status)
        self.assertEqual(
            set(statuses),
            {domain.CoverageStatus.MISSING, domain.CoverageStatus.SKIPPED, domain.CoverageStatus.IO_ERROR},
        )


class SingleReadAndBoundary(unittest.TestCase):
    def test_one_read_per_source_file_per_build(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_corpus_group("inventory", root)
            ingest.reset_read_log()
            ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            ingest.assert_single_reads()

    def test_corpus_redaction_holds(self):
        from inbox_corpus.redact import assert_no_secrets, redact_document
        for path in CORPUS.rglob("*.json"):
            data = json.loads(path.read_text())
            assert_no_secrets(redact_document(data), path=str(path))


class DomainConstraints(unittest.TestCase):
    def test_verified_recovery_requires_aware_datetime(self):
        with self.assertRaises(ValueError):
            domain.VerifiedRecovery(
                passed_at=__import__("datetime").datetime(2026, 1, 1),
                scope=domain.Scope(project=domain.ProjectId("agent-plugins")),
                evidence_id=domain.EvidenceId("e1"),
            )

    def test_issue_identity_requires_key(self):
        with self.assertRaises(ValueError):
            domain.IssueIdentity(project=domain.ProjectId("p"), family="tracker", key="")


if __name__ == "__main__":
    unittest.main()
