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
from inbox_prod_helpers import production_state, write_tracker  # noqa: E402

CORPUS = Path(__file__).resolve().parent / "inbox_corpus" / "fixtures"


def _copy_corpus_group(name: str, dest: Path) -> None:
    src = CORPUS / name
    for path in src.rglob("*"):
        if path.is_file():
            target = dest / path.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def _enumerate_raw_issue_locators(root: Path) -> list[str]:
    """Independent disk enumeration of finding locators (not from inventory ledgers).

    Applies the same source-selection policy as ingest (scratch / state-root sync/)
    but never reads ledger dispositions — counts every finding under accepted sources.
    """
    locs: list[str] = []
    scratch = {"bcl-e2e-scratch"}
    for path in sorted(root.rglob("*.json")):
        try:
            rel = path.resolve().relative_to(root.resolve())
        except ValueError:
            continue
        if rel.parts and rel.parts[0].lower() == "sync":
            continue
        folder = path.parent.name
        project_guess = folder.split("--", 1)[-1] if "--" in folder else folder
        if project_guess in scratch or folder.endswith("--bcl-e2e-scratch"):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        findings = data.get("findings")
        if not isinstance(findings, list):
            continue
        # Skip sync-cache shape documents (not issue sources)
        if "main_sha" in data and "pull_requests" in data and "tracking" not in data:
            continue
        locator = str(path)
        for index, _finding in enumerate(findings):
            locs.append(f"{locator}#findings[{index}]")
    return locs


class InventoryConservation(unittest.TestCase):
    def test_every_known_raw_record_accounted_once(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_corpus_group("inventory", root)
            disk_locs = _enumerate_raw_issue_locators(root)
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            self.assertTrue(inv.document_ledger.balanced, inv.document_ledger)
            self.assertTrue(inv.issue_ledger.balanced, inv.issue_ledger)
            # Independent input enumeration must match ledger discovered count.
            ledger_locs = [loc for loc, _ in inv.issue_ledger.dispositions]
            self.assertEqual(len(disk_locs), inv.issue_ledger.discovered, (disk_locs, ledger_locs))
            self.assertEqual(sorted(disk_locs), sorted(ledger_locs))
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

    def test_ancestor_named_sync_is_not_cache_but_root_sync_is(self):
        """Behavior: only state-root-relative `sync/` is excluded (production mutation in mutate script)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            decoy = root / "other-sync-app" / "1.json"
            decoy.parent.mkdir(parents=True)
            decoy.write_text(json.dumps({
                "tracking": {"project": "other-sync-app", "last_written_at": "2026-12-01T00:00:00Z"},
                "findings": [{"id": "DEC-1", "status": "untested"}],
            }))
            nested = root / "sync" / "cache.json"
            nested.parent.mkdir(parents=True)
            nested.write_text(json.dumps({"main_sha": "abc", "pull_requests": []}))
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            sync_only = [d for d in inv.documents if d.disposition == "sync_cache"]
            self.assertTrue(any("/sync/" in d.path.replace("\\", "/") or d.path.replace("\\", "/").endswith("sync/cache.json") for d in sync_only))
            self.assertFalse(any("other-sync-app" in d.path for d in sync_only))
            # Decoy under other-sync-app is accepted as a real tracker, not sync_cache
            projects = {str(n.revision.project) for n in inv.tracker_nodes}
            self.assertIn("other-sync-app", projects)


class OwnershipAndJobs(unittest.TestCase):
    def test_filename_and_list_id_are_not_owners(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_corpus_group("ownership", root)
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            # Same filename stem / list_id decoys must not collapse projects
            by_project = {}
            for issue in inv.issues:
                if issue.identity.key != "SHARED":
                    continue
                by_project.setdefault(str(issue.identity.project), []).append(issue)
            self.assertIn("agent-plugins", by_project)
            self.assertIn("plugins", by_project)
            self.assertEqual(len(by_project["agent-plugins"]), 1)
            self.assertEqual(len(by_project["plugins"]), 1)
            self.assertEqual(str(by_project["agent-plugins"][0].authority.tracker_id), "100")
            self.assertEqual(str(by_project["plugins"][0].authority.tracker_id), "100")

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

    def test_unrelated_hash_dir_does_not_join_by_bare_id(self):
        """Behavior: jobs join by tracker-path hash only (production mutation in mutate script)."""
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
            correct = ingest.jobs_for_issue(inv, tracker_path=tracker, issue_id="JOB-1")
            ids = [r["job_id"] for r in correct]
            self.assertEqual(ids, ["j1"])
            self.assertNotIn("j-evil", ids)
            self.assertEqual(len(ids), 1)


class RolloverAuthority(unittest.TestCase):
    def test_both_rollover_directions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_corpus_group("rollover", root)
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            by_key = {
                i.identity.key: i
                for i in inv.issues
                if str(i.identity.project) == "agent-plugins"
            }
            # Winner is 99 (later write), not the higher number 117.
            self.assertEqual(str(by_key["ACU-07"].authority.tracker_id), "99")
            # Winner is 50 (later write), not the higher number 100.
            self.assertEqual(str(by_key["OBS-R"].authority.tracker_id), "50")

    def test_write_extraction_ignores_workflow_mtime(self):
        """Behavior: only last_written_at/written_at count (production mutation in mutate script)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(
                root, "agent-plugins", "1",
                findings=[{"id": "W-OK", "status": "untested"}],
                written="2026-12-10T00:00:00Z",
            )
            (root / "agent-plugins" / "2.json").write_text(json.dumps({
                "tracking": {
                    "project": "agent-plugins",
                    "list_id": "2",
                    "workflow": {"updated_at": "2026-12-10T00:00:00Z"},
                    "plan": {"groups": [{"id": "g1", "status": "open", "finding_ids": ["W-WF"]}]},
                },
                "findings": [{"id": "W-WF", "status": "untested"}],
            }))
            (root / "agent-plugins" / "3.json").write_text(json.dumps({
                "tracking": {
                    "project": "agent-plugins",
                    "list_id": "3",
                    "mtime": "2026-12-10T00:00:00Z",
                    "plan": {"groups": [{"id": "g1", "status": "open", "finding_ids": ["W-MT"]}]},
                },
                "findings": [{"id": "W-MT", "status": "untested"}],
            }))
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            by_id = {str(n.revision.tracker_id): n for n in inv.tracker_nodes}
            self.assertIsInstance(by_id["1"].revision.written_at, domain.Known)
            self.assertIsInstance(by_id["2"].revision.written_at, domain.Unknown)
            self.assertIsInstance(by_id["3"].revision.written_at, domain.Unknown)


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
        """Coverage classes surface through load_inventory (not private classifiers)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = CORPUS / "coverage" / "findings.json"
            shutil.copy2(findings, root / "findings.json")
            inv = ingest.load_inventory(ingest.SourcePaths(
                state_dir=root, findings_path=root / "findings.json",
            ))
            statuses = {c.status for c in inv.coverage}
            self.assertEqual(
                statuses,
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
