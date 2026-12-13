"""Astra #170 post-merge findings folded into #172 — production-entry tests.

Each case asserts observable behavior through build_inbox / build_issues /
HTTP·MCP. Mutations in mutate_inbox_pr3.py (and rewritten pr2 cases) must
fail these when the fix is removed.
"""
from __future__ import annotations

import builtins
import io
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend import inbox_authority as authority  # noqa: E402
from backend import inbox_ingest as ingest  # noqa: E402
from backend import unified_issues  # noqa: E402
from backend.finding_text import redact  # noqa: E402
from inbox_prod_helpers import write_findings, write_tracker  # noqa: E402

CORPUS = Path(__file__).resolve().parent / "inbox_corpus" / "fixtures"
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def _copy_group(name: str, dest: Path) -> None:
    import shutil
    src = CORPUS / name
    for path in src.rglob("*"):
        if path.is_file():
            target = dest / path.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def _disk_issue_count(root: Path) -> int:
    n = 0
    for path in root.rglob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if "main_sha" in data and "pull_requests" in data and "tracking" not in data:
            continue
        findings = data.get("findings")
        if isinstance(findings, list):
            n += len(findings)
    return n


class F1ConservationContradictoryOwnership(unittest.TestCase):
    def test_contradictory_ownership_accounts_descendants(self):
        """Disk input count == ledger discovered; rejected descendants; no silent drop."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_group("rollover", root)
            p = root / "agent-plugins" / "117.json"
            data = json.loads(p.read_text())
            data["tracking"]["project"] = "agent-plugins"
            data["tracking"]["project_id"] = "likeminded"
            data["findings"][0]["verification_evidence"] = [
                {"outcome": "fail", "timestamp": "2026-12-01T00:00:00Z"},
                {"outcome": "fail", "timestamp": "2026-12-01T01:00:00Z"},
            ]
            p.write_text(json.dumps(data, indent=2))
            disk_n = _disk_issue_count(root)
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            self.assertEqual(disk_n, inv.issue_ledger.discovered, inv.issue_ledger)
            self.assertTrue(inv.issue_ledger.balanced, inv.issue_ledger)
            self.assertTrue(inv.evidence_ledger.balanced, inv.evidence_ledger)
            self.assertGreater(inv.issue_ledger.rejected, 0)
            self.assertTrue(
                any(r.code == "ownership_ambiguous" for r in inv.rejections),
                inv.rejections,
            )
            # Production page still builds; conservation holds.
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=root / "none.json",
                config_path=root / "config.json", now=NOW,
            )
            self.assertIn("rows", page)


class F3AuthorityPersisted(unittest.TestCase):
    def test_acu07_excluded_obs_r_active_through_build_inbox(self):
        """Authority winner is not the highest number; outcomes via build_inbox."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_group("rollover", root)
            inv = ingest.load_inventory(ingest.SourcePaths(
                state_dir=root, findings_path=root / "none.json",
            ))
            by_id = {i.identity.key: i for i in inv.issues}
            self.assertEqual(str(by_id["ACU-07"].authority.tracker_id), "99")
            self.assertEqual(by_id["ACU-07"].workflow_state, "verified_fixed")
            self.assertEqual(str(by_id["OBS-R"].authority.tracker_id), "50")
            self.assertEqual(by_id["OBS-R"].workflow_state, "in_progress")
            # 99 < 117 and 50 < 100 — winner is not the highest number.
            self.assertLess(int(str(by_id["ACU-07"].authority.tracker_id)), 117)
            self.assertLess(int(str(by_id["OBS-R"].authority.tracker_id)), 100)
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=root / "none.json",
                config_path=root / "config.json", now=NOW,
            )
            rows = {r["id"]: r for r in page["rows"]}
            self.assertNotIn("ACU-07", rows)  # excluded_recovery
            self.assertIn("OBS-R", rows)
            self.assertEqual(rows["OBS-R"]["workflow_state"], "in_progress")


class F2CrossProjectJoin(unittest.TestCase):
    def test_foreign_trail_and_job_do_not_cross_projects(self):
        from backend.issue_state import build_issues

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Two projects, shared bare issue id.
            ap = write_tracker(
                root, "agent-plugins", "120",
                findings=[{"id": "SHARED-X", "status": "blocked"}],
                written="2026-12-01T00:00:00Z",
            )
            write_tracker(
                root, "other-app", "10",
                findings=[{"id": "SHARED-X", "status": "untested"}],
                written="2026-12-01T00:00:00Z",
            )
            ap_hash = authority.tracker_path_hash(ap)
            job_dir = root / ap_hash
            job_dir.mkdir()
            (job_dir / "events.jsonl").write_text(
                json.dumps({
                    "event": "issue_failed_first",
                    "finding_ids": ["SHARED-X"],
                    "at": "2026-12-01T11:55:00Z",
                    "run_id": "foreign-run",
                    "summary": "foreign first fail",
                }) + "\n"
                + json.dumps({
                    "event": "finish",
                    "job_id": "ASTRA_F2_FOREIGN_JOB",
                    "finding_ids": ["SHARED-X"],
                    "at": "2026-12-01T12:00:00Z",
                    "exit_code": 1,
                    "repo": "agent-plugins",
                }) + "\n"
            )
            import os
            os.environ["BCL_STATE_DIR"] = str(root)
            try:
                other = build_issues(
                    "other-app", issue_id="SHARED-X", include="trail,jobs", state_dir=root,
                )
            finally:
                os.environ.pop("BCL_STATE_DIR", None)
            issue = other.get("issue") or (other.get("issues") or [None])[0]
            self.assertIsInstance(issue, dict, other)
            trail = issue.get("trail") or []
            first = next((s for s in trail if s.get("step") == "first_fail"), None)
            if first:
                self.assertNotEqual(first.get("source"), "issue_failed_first event", first)
            jobs = issue.get("jobs_usage") or []
            job_ids = {j.get("job_id") for j in jobs if isinstance(j, dict)}
            self.assertNotIn("ASTRA_F2_FOREIGN_JOB", job_ids, jobs)


class F4SingleTrackerOpen(unittest.TestCase):
    def test_build_issues_opens_each_tracker_json_once(self):
        from backend.issue_state import build_issues
        import os

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(
                root, "agent-plugins", "119",
                findings=[{"id": "T-1", "status": "blocked"}],
                written="2026-12-01T00:00:00Z",
            )
            write_tracker(
                root, "agent-plugins", "120",
                findings=[{"id": "T-2", "status": "blocked"}],
                written="2026-12-02T00:00:00Z",
            )
            opens: dict[str, int] = {}
            real_read = Path.read_text

            def spy_read(self, *args, **kwargs):
                path = str(self)
                if path.endswith(".json") and str(root) in path:
                    opens[path] = opens.get(path, 0) + 1
                return real_read(self, *args, **kwargs)

            os.environ["BCL_STATE_DIR"] = str(root)
            try:
                with mock.patch.object(Path, "read_text", spy_read):
                    build_issues("agent-plugins", scope="now", state_dir=root)
            finally:
                os.environ.pop("BCL_STATE_DIR", None)
            tracker_opens = {
                p: n for p, n in opens.items()
                if p.endswith("/119.json") or p.endswith("/120.json")
            }
            self.assertTrue(tracker_opens, opens)
            for path, n in tracker_opens.items():
                self.assertEqual(n, 1, f"{path} opened {n} times; all={tracker_opens}")


class F6PrivateTextRedaction(unittest.TestCase):
    def test_private_text_marker_stripped_by_redact(self):
        self.assertNotIn("private-text", redact("private-text-MARKER ~/x", 120).lower())
        self.assertNotIn("SENTINEL_SECRET_PATH_", redact("SENTINEL_SECRET_PATH_/Users/nobody/x", 120))

    def test_private_text_absent_on_http_and_mcp(self):
        import os
        import server as mcp_server
        from viewer import serve

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            marker = "private-text-MARKER-ASTRA-F6"
            findings = write_findings(root, [{
                "finding_key": "col-priv00000001",
                "owner_ref": "owner:agent-plugins",
                "status": f"active {marker}",
                "kind": "failure",
                "headline": f"leak {marker}",
                "what_happened": f"raw {marker}",
                "event_timeline": [{
                    "event_at": "2026-12-13T01:00:00Z",
                    "outcome": "failure",
                    "safe_evidence": {"run_ref": "run-1"},
                }],
                "first_seen_at": "2026-12-01T00:00:00Z",
            }])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            write_tracker(
                root, "agent-plugins", "1",
                findings=[{"id": "pad", "status": "untested"}],
                written="2026-12-13T00:00:00Z",
            )
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=NOW,
            )
            blob = json.dumps({k: v for k, v in page.items() if not str(k).startswith("_")})
            self.assertNotIn(marker, blob)

            env_keys = ("BCL_STATE_DIR", "DEVOBS_FINDINGS_JSON", "OBSERVABILITY_CONFIG")
            previous = {k: os.environ.get(k) for k in env_keys}
            os.environ["BCL_STATE_DIR"] = str(root)
            os.environ["DEVOBS_FINDINGS_JSON"] = str(findings)
            os.environ["OBSERVABILITY_CONFIG"] = str(cfg)
            try:
                result = mcp_server.observability_inbox(limit=8, format="compact")
                structured = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None) or {}
                mcp_blob = json.dumps(structured) + "".join(
                    getattr(c, "text", "") for c in (result.content or [])
                )
                self.assertNotIn(marker, mcp_blob)
                self.assertNotIn("private-text", mcp_blob.lower())

                httpd, _url = serve("astra-f6", port=None, state_dir=root / "viewer-state")
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                try:
                    host, port = httpd.server_address
                    conn = HTTPConnection(host, port, timeout=5)
                    conn.request("GET", "/api/inbox?format=compact&limit=8&project=agent-plugins")
                    body = conn.getresponse().read().decode("utf-8")
                    conn.close()
                    self.assertNotIn(marker, body)
                finally:
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

    def test_committed_fixtures_have_no_private_text_sentinel(self):
        from inbox_corpus.redact import assert_no_secrets
        for path in CORPUS.rglob("*.json"):
            data = json.loads(path.read_text())
            assert_no_secrets(data, path=str(path))


class MiniTimelineShape(unittest.TestCase):
    def test_1103_event_at_run_ref_through_build_inbox(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_group("mini_timeline", root)
            # Fixture fidelity: Mini distribution (collapse cannot pass).
            raw = json.loads((root / "agent-plugins" / "301.json").read_text())
            timeline = (raw.get("findings") or [{}])[0].get("event_timeline") or []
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
            inv = ingest.load_inventory(ingest.SourcePaths(
                state_dir=root, findings_path=root / "none.json",
            ))
            issue = next(i for i in inv.issues if i.identity.key == "MINI-TL")
            tl_disp = [
                loc for loc, d in inv.evidence_ledger.dispositions
                if "timeline[" in loc and d == "accepted"
            ]
            self.assertEqual(len(tl_disp), 1103, len(tl_disp))
            run_ids = {
                str(ev.run_id.value)
                for ev in issue.evidence.events
                if hasattr(ev.run_id, "value")
            }
            self.assertEqual(len(run_ids), 491)
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=root / "none.json",
                config_path=root / "config.json", now=NOW, limit=40, format="full",
            )
            from backend.inbox_public import scoped_public_id
            ranked = page.get("_ranked") or []
            mini = next(r for r in ranked if r.issue.identity.key == "MINI-TL")
            public = scoped_public_id(mini)
            ids = [page["hero"]["id"]] if page.get("hero") else []
            ids.extend(r["id"] for r in page.get("rows") or [])
            self.assertIn(public, ids)


class CoverageFixtureHasFindings(unittest.TestCase):
    def test_coverage_fixture_findings_ingest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            import shutil
            shutil.copy2(CORPUS / "coverage" / "findings.json", root / "findings.json")
            inv = ingest.load_inventory(ingest.SourcePaths(
                state_dir=root, findings_path=root / "findings.json",
            ))
            self.assertGreaterEqual(len(inv.raw_findings), 1)
            self.assertTrue(any(i.identity.family == "collector" for i in inv.issues))


class F1IdlessFindingEvidence(unittest.TestCase):
    def test_idless_finding_with_timeline_counts_evidence(self):
        """Sibling: evidence discovery independent of issue disposition.

        Production entry only (`load_inventory`). Old tip left timeline evidence
        undiscovered (discovered=0) while still reporting a balanced ledger.
        """
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(
                root, "agent-plugins", "1",
                findings=[{
                    # no id — rejected as issue, but timeline still exists
                    "status": "untested",
                    "event_timeline": [
                        {"outcome": "failure", "event_at": "2026-12-13T01:00:00Z",
                         "safe_evidence": {"run_ref": "r1"}},
                        {"outcome": "failure", "event_at": "2026-12-13T02:00:00Z",
                         "safe_evidence": {"run_ref": "r2"}},
                    ],
                }],
                written="2026-12-13T00:00:00Z",
            )
            inv = ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            # Named production output: evidence ledger must discover the two
            # timeline rows even though the finding is idless/rejected.
            self.assertGreaterEqual(
                inv.evidence_ledger.discovered, 2, inv.evidence_ledger,
            )
            self.assertGreaterEqual(
                inv.evidence_ledger.rejected + inv.evidence_ledger.accepted, 2,
                inv.evidence_ledger,
            )
            self.assertTrue(inv.evidence_ledger.balanced, inv.evidence_ledger)
            self.assertTrue(
                any(r.code == "idless_finding" for r in inv.rejections),
                inv.rejections,
            )


class F2ForeignUnhashedJob(unittest.TestCase):
    def test_foreign_unhashed_job_absent_from_jobs_usage(self):
        """Sibling: un-hashed foreign job must not credit another project's usage."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tracker = write_tracker(
                root, "agent-plugins", "50",
                findings=[{"id": "ISS-1", "status": "blocked"}],
                written="2026-12-13T00:00:00Z",
            )
            path_hash = authority.tracker_path_hash(tracker)
            # Foreign job dir without hash — bare finding_ids only
            foreign = root / "not-a-hash"
            foreign.mkdir()
            (foreign / "events.jsonl").write_text(json.dumps({
                "event": "finish", "job_id": "evil", "finding_ids": ["ISS-1"],
                "exit_code": 1, "at": "2026-12-13T01:00:00Z",
                "tokens": 99, "tokens_source": "codex",
            }) + "\n")
            # Hashed job for the real tracker
            job_dir = root / path_hash
            job_dir.mkdir()
            (job_dir / "events.jsonl").write_text(json.dumps({
                "event": "finish", "job_id": "good", "finding_ids": ["ISS-1"],
                "exit_code": 1, "at": "2026-12-13T01:05:00Z",
                "tokens": 10, "tokens_source": "codex",
            }) + "\n")
            from backend.issue_state import build_issues
            payload = build_issues("agent-plugins", state_dir=root, issue_id="ISS-1", include="jobs")
            issues = payload.get("issues") or []
            self.assertTrue(issues)
            jobs = issues[0].get("jobs") or issues[0].get("jobs_usage") or []
            job_ids = {str(j.get("job_id") or j.get("id")) for j in jobs}
            self.assertIn("good", job_ids)
            self.assertNotIn("evil", job_ids)


class F3SharedStemAuthority(unittest.TestCase):
    def test_shared_120_stem_picks_later_written(self):
        """Sibling: two aliases sharing 120.json — later written_at wins."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Same stem, different folders, both map to agent-plugins via owners.
            early = root / "alias-a"
            late = root / "alias-b"
            early.mkdir()
            late.mkdir()
            (early / "120.json").write_text(json.dumps({
                "tracking": {
                    "project": "agent-plugins",
                    "last_written_at": "2026-12-01T00:00:00Z",
                    "list_id": "120",
                },
                "findings": [{"id": "OBS-R", "status": "blocked"}],
            }))
            (late / "120.json").write_text(json.dumps({
                "tracking": {
                    "project": "agent-plugins",
                    "last_written_at": "2026-12-10T00:00:00Z",
                    "list_id": "120",
                },
                "findings": [{"id": "OBS-R", "status": "in_progress"}],
            }))
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {
                    "agent-plugins": {
                        "owners": ["owner:agent-plugins", "alias-a", "alias-b"],
                        "aliases": ["alias-a", "alias-b"],
                    },
                },
            }))
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=root / "none.json",
                config_path=cfg, now=NOW,
            )
            ranked = page.get("_ranked") or []
            target = next(r for r in ranked if r.issue.identity.key == "OBS-R")
            self.assertEqual(target.issue.workflow_state, "in_progress", target)


class F4IndependentBuildRoundFresh(unittest.TestCase):
    def test_second_build_round_sees_disk_update(self):
        """Sibling: after load_inventory, disk edits must not be masked by a leftover cache."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(
                root, "agent-plugins", "7",
                findings=[{"id": "X", "status": "untested"}],
                written="2026-12-13T00:00:00Z",
            )
            path = root / "agent-plugins" / "7.json"
            ingest.load_inventory(ingest.SourcePaths(state_dir=root))
            data = json.loads(path.read_text())
            data["findings"][0]["status"] = "blocked"
            path.write_text(json.dumps(data))
            # Independent consumer path (round_view tracker read / build_round).
            from backend.round_view import _read_tracker, build_round
            fresh = _read_tracker(path)
            self.assertIsInstance(fresh, dict)
            self.assertEqual(fresh["findings"][0]["status"], "blocked", fresh["findings"][0])
            blob = json.dumps(build_round("agent-plugins", state_dir=root))
            self.assertIn("blocked", blob)


class F6PublicEvidenceRunId(unittest.TestCase):
    def test_private_text_run_id_redacted_on_evidence(self):
        """Sibling: private-text run id cannot survive public evidence path."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_findings(root, [{
                "finding_key": "col-privrun",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "event_timeline": [{
                    "outcome": "failure",
                    "event_at": "2026-12-13T01:00:00Z",
                    "safe_evidence": {"run_ref": "private-text-XYZ-leak"},
                }],
            }])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            write_tracker(root, "agent-plugins", "1",
                          findings=[{"id": "pad", "status": "untested"}],
                          written="2026-12-13T00:00:00Z")
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=NOW,
                project="agent-plugins", limit=20, format="full",
            )
            from backend.inbox_public import scoped_public_id
            ranked = page.get("_ranked") or []
            target = next(r for r in ranked if r.issue.identity.key == "col-privrun")
            public_id = scoped_public_id(target)
            ev = unified_issues.build_inbox_evidence(
                public_id, state_dir=root, findings_path=findings,
                config_path=cfg, now=NOW, project="agent-plugins",
                snapshot_id=page["snapshot_id"],
            )
            self.assertTrue(ev.get("events"), ev)
            self.assertTrue(any(e.get("run_id") for e in ev["events"]), ev)
            blob = json.dumps(ev)
            self.assertNotIn("private-text-XYZ", blob)
            self.assertNotIn("private-text", blob.lower())


class P1SnapshotBindingExact(unittest.TestCase):
    def test_inbox_prefix_sibling_does_not_bind(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_findings(root, [{
                "finding_key": "col-bind1",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "event_timeline": [{
                    "outcome": "failure", "event_at": "2026-12-13T01:00:00Z",
                    "safe_evidence": {"run_ref": "r1"},
                }],
            }])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            write_tracker(root, "agent-plugins", "1",
                          findings=[{"id": "pad", "status": "untested"}],
                          written="2026-12-13T00:00:00Z")
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=NOW,
                limit=8, format="full", project="agent-plugins",
            )
            row_id = page["rows"][0]["id"] if page.get("rows") else page["hero"]["id"]
            # Same project scope as evidence — snapshot_id must be stable across the two calls.
            exact = page["snapshot_id"]
            unified_issues.build_inbox_evidence(
                row_id, state_dir=root, findings_path=findings,
                config_path=cfg, now=NOW, project="agent-plugins",
                snapshot_id=exact,
            )
            # Old tip accepted prefix / bound slices as snapshot proof — exact equality required.
            fake = exact[:16]
            self.assertNotEqual(fake, exact)
            self.assertTrue(exact.startswith(fake))
            with self.assertRaises(ValueError) as ctx:
                unified_issues.build_inbox_evidence(
                    row_id, state_dir=root, findings_path=findings,
                    config_path=cfg, now=NOW, project="agent-plugins",
                    snapshot_id=fake,
                )
            self.assertIn("snapshot_changed", str(ctx.exception))


class P1ScopedOpaqueIds(unittest.TestCase):
    def test_same_key_two_projects_distinct_public_ids(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_findings(root, [
                {"finding_key": "col-shared", "owner_ref": "owner:samantha",
                 "status": "active", "kind": "failure",
                 "event_timeline": [{"outcome": "failure", "event_at": "2026-12-13T01:00:00Z",
                                     "safe_evidence": {"run_ref": "a"}}]},
                {"finding_key": "col-shared", "owner_ref": "owner:likeminded",
                 "status": "active", "kind": "failure",
                 "event_timeline": [{"outcome": "failure", "event_at": "2026-12-13T01:00:00Z",
                                     "safe_evidence": {"run_ref": "b"}}]},
            ])
            # Duplicate finding_key in one file may collapse — use two trackers instead.
            write_tracker(root, "samantha", "1",
                          findings=[{"id": "SHARED", "status": "blocked"}],
                          written="2026-12-13T00:00:00Z")
            write_tracker(root, "likeminded", "1",
                          findings=[{"id": "SHARED", "status": "blocked"}],
                          written="2026-12-13T00:00:00Z")
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {
                    "samantha": {"owners": ["owner:samantha", "samantha"]},
                    "likeminded": {"owners": ["owner:likeminded", "likeminded"]},
                },
            }))
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg,
                now=NOW, limit=20, format="full",
            )
            # Opaque ids: SHARED source text never appears; projects keep distinct ids.
            from backend.inbox_public import resolve_public_id, scoped_public_id
            ranked = page.get("_ranked") or []
            shared = [r for r in ranked if r.issue.identity.key == "SHARED"]
            self.assertGreaterEqual(len(shared), 2, shared)
            by_project = {str(r.issue.identity.project): scoped_public_id(r) for r in shared}
            self.assertIn("samantha", by_project)
            self.assertIn("likeminded", by_project)
            sam = by_project["samantha"]
            like = by_project["likeminded"]
            self.assertNotEqual(sam, like)
            self.assertNotIn("SHARED", sam)
            self.assertNotIn("SHARED", like)
            self.assertIsNone(resolve_public_id(ranked, "SHARED"))
            self.assertIs(
                resolve_public_id(ranked, sam, project="samantha"),
                next(r for r in shared if str(r.issue.identity.project) == "samantha"),
            )


class P1TimelineDayInSnapshot(unittest.TestCase):
    def test_midnight_changes_snapshot_id(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_findings(root, [{
                "finding_key": "col-day1",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "event_timeline": [{
                    "outcome": "failure", "event_at": "2026-12-13T01:00:00Z",
                    "safe_evidence": {"run_ref": "r1"},
                }],
            }])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            write_tracker(root, "agent-plugins", "1",
                          findings=[{"id": "pad", "status": "untested"}],
                          written="2026-12-13T00:00:00Z")
            t0 = datetime(2026, 12, 13, 23, 30, tzinfo=timezone.utc)
            t1 = datetime(2026, 12, 14, 0, 30, tzinfo=timezone.utc)
            a = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=t0, limit=8, format="full",
            )
            b = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=t1, limit=8, format="full",
            )
            self.assertNotEqual(a["snapshot_id"], b["snapshot_id"])


class P1WireSnapshotOnly(unittest.TestCase):
    def test_mcp_structured_content_is_wire_snapshot_only(self):
        """Sibling: MCP structuredContent must be validator-closed wire_snapshot."""
        import os
        import server as mcp_server
        from backend.inbox_public import validate_inbox_snapshot, wire_snapshot

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_findings(root, [{
                "finding_key": "col-wire1",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "event_timeline": [{
                    "outcome": "failure", "event_at": "2026-12-13T01:00:00Z",
                    "safe_evidence": {"run_ref": "r1"},
                }],
            }])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            write_tracker(root, "agent-plugins", "1",
                          findings=[{"id": "pad", "status": "untested"}],
                          written="2026-12-13T00:00:00Z")
            env_keys = ("BCL_STATE_DIR", "DEVOBS_FINDINGS_JSON", "OBSERVABILITY_CONFIG")
            previous = {k: os.environ.get(k) for k in env_keys}
            os.environ["BCL_STATE_DIR"] = str(root)
            os.environ["DEVOBS_FINDINGS_JSON"] = str(findings)
            os.environ["OBSERVABILITY_CONFIG"] = str(cfg)
            try:
                result = mcp_server.observability_inbox(
                    "agent-plugins", limit=5, format="full",
                )
                structured = getattr(result, "structured_content", None) or getattr(
                    result, "structuredContent", None
                ) or {}
                # Old tip forwarded transport aliases (next_cursor/more) on structuredContent.
                self.assertNotIn("components", structured)
                self.assertNotIn("diagnostics", structured)
                self.assertNotIn("next_cursor", structured)
                self.assertNotIn("more", structured)
                self.assertNotIn("text", structured)
                wire = wire_snapshot(structured)
                self.assertEqual(structured, wire)
                validate_inbox_snapshot(wire)
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value


class P1PayloadBudgetOnSentBytes(unittest.TestCase):
    def test_compact_budget_measured_on_structured_content_bytes(self):
        """Sibling: budget applies to exact MCP structuredContent bytes sent."""
        import os
        import server as mcp_server

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_findings(root, [{
                "finding_key": f"col-budget{i:04d}",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "event_timeline": [{
                    "outcome": "failure", "event_at": "2026-12-13T01:00:00Z",
                    "safe_evidence": {"run_ref": f"r{i}"},
                }],
            } for i in range(12)])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            write_tracker(root, "agent-plugins", "1",
                          findings=[{"id": "pad", "status": "untested"}],
                          written="2026-12-13T00:00:00Z")
            env_keys = ("BCL_STATE_DIR", "DEVOBS_FINDINGS_JSON", "OBSERVABILITY_CONFIG")
            previous = {k: os.environ.get(k) for k in env_keys}
            os.environ["BCL_STATE_DIR"] = str(root)
            os.environ["DEVOBS_FINDINGS_JSON"] = str(findings)
            os.environ["OBSERVABILITY_CONFIG"] = str(cfg)
            try:
                from backend.inbox_public import wire_snapshot

                result = mcp_server.observability_inbox(
                    "agent-plugins", limit=20, format="compact",
                )
                structured = getattr(result, "structured_content", None) or getattr(
                    result, "structuredContent", None
                ) or {}
                sent = json.dumps(structured, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                wire = json.dumps(
                    wire_snapshot(structured), separators=(",", ":"), ensure_ascii=False,
                ).encode("utf-8")
                # Budget is on the exact bytes sent — structuredContent must already be wire.
                self.assertEqual(sent, wire, "MCP structuredContent drifted from wire_snapshot")
                self.assertLess(len(sent), 3000, sent[:200])
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value


class P2PublicErrorNoExceptionText(unittest.TestCase):
    def test_forced_exception_exposes_code_only(self):
        """Sibling: error path uses public_error — no exception message text."""
        import os
        import server as mcp_server
        from backend.inbox_public import public_error

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_findings(root, [{
                "finding_key": "col-err1",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "event_timeline": [{
                    "outcome": "failure", "event_at": "2026-12-13T01:00:00Z",
                    "safe_evidence": {"run_ref": "r1"},
                }],
            }])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            env_keys = ("BCL_STATE_DIR", "DEVOBS_FINDINGS_JSON", "OBSERVABILITY_CONFIG")
            previous = {k: os.environ.get(k) for k in env_keys}
            os.environ["BCL_STATE_DIR"] = str(root)
            os.environ["DEVOBS_FINDINGS_JSON"] = str(findings)
            os.environ["OBSERVABILITY_CONFIG"] = str(cfg)
            try:
                with mock.patch(
                    "backend.unified_issues.build_inbox",
                    side_effect=RuntimeError("SECRET_STACK_TRACE_DO_NOT_LEAK: boom"),
                ):
                    result = mcp_server.observability_inbox(
                        "agent-plugins", limit=5, format="full",
                    )
                structured = getattr(result, "structured_content", None) or getattr(
                    result, "structuredContent", None
                ) or {}
                blob = json.dumps(structured)
                self.assertNotIn("SECRET_STACK_TRACE_DO_NOT_LEAK", blob)
                self.assertNotIn("boom", blob)
                self.assertEqual(structured.get("kind"), "inbox")
                self.assertTrue(structured.get("error"))
                self.assertEqual(
                    set(structured) - {"next_step", "snapshot_id", "scope", "next_cursor", "counts"},
                    {"error", "kind"},
                )
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value


class SnapshotHeroDeltasBclTimestamps(unittest.TestCase):
    def test_hero_deltas_bcl_timestamps_and_day_membership(self):
        """PR4 deps: real hero/deltas/BCL/timestamps/day membership on wire."""
        from backend.inbox_public import validate_inbox_snapshot, wire_snapshot

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_findings(root, [{
                "finding_key": "col-hero1",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "impact_category": "functional_failure",
                "event_timeline": [{
                    "outcome": "failure", "event_at": "2026-12-13T01:00:00Z",
                    "safe_evidence": {"run_ref": "r1", "check": "unit"},
                }],
            }])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            # Collector-only: hero is the evidenced issue (no needs_recheck pad).
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg,
                now=NOW, limit=8, format="full", project="agent-plugins",
            )
            snap = validate_inbox_snapshot(wire_snapshot(page))
            self.assertIsNotNone(snap.hero)
            self.assertNotIn("I=", snap.hero.cause)
            self.assertNotIn("round((", snap.hero.cause)
            self.assertNotEqual(snap.hero.last_seen, "1970-01-01T00:00:00.000000Z")
            self.assertTrue(snap.hero.last_seen.startswith("2026-12-13"))
            self.assertIn("new", page["counts"])
            self.assertIn("delta", page["counts"]["new"])
            self.assertEqual(len(page["timeline"]), 7)
            days = {row["day"] for row in page["timeline"]}
            self.assertEqual(len(days), 7)
            self.assertGreaterEqual(sum(row["count"] for row in page["timeline"]), 1)

            # Tracker-backed issue supplies BCL detail when authority is known.
            write_tracker(
                root, "agent-plugins", "42",
                findings=[{
                    "id": "OBS-1",
                    "status": "in_progress",
                    "event_timeline": [{
                        "outcome": "failure", "at": "2026-12-13T02:00:00Z", "run_id": "t1",
                    }],
                }],
                written="2026-12-13T00:00:00Z",
            )
            page2 = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg,
                now=NOW, limit=8, format="full", project="agent-plugins",
            )
            snap2 = validate_inbox_snapshot(wire_snapshot(page2))
            self.assertTrue(
                snap2.bcl_available
                or any(r.bcl is not None for r in snap2.rows)
                or (snap2.hero is not None and snap2.hero.bcl is not None),
                "tracker authority should surface BCL on hero or a row",
            )


if __name__ == "__main__":
    unittest.main()
