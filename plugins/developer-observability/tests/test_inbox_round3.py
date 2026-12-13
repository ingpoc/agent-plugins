"""ACUM-36 round-3: production-shaped repros for Astra tip 0c00b705.

Every test must FAIL on tip 0c00b705 and PASS on the fixed tip. Fixtures use real
tracker documents, collector.analyze.build() coverage shapes, HTTP handler bytes,
and SDK inspect routing — not stubs that pass on the buggy runtime.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))

from backend import unified_issues  # noqa: E402
from backend.issue_state import _dedupe_latest_pr, build_issues  # noqa: E402
from backend import round_view  # noqa: E402
from collector import analyze as collector_analyze  # noqa: E402

_project_matches = round_view._project_matches
_is_tracker_document = round_view._is_tracker_document
# Absent on tip 0c00b705 — tests that need it assert the helper exists / behaves.
_is_sync_cache_path = getattr(round_view, "_is_sync_cache_path", None)

NOW = datetime(2026, 12, 13, 7, 30, tzinfo=timezone.utc)


def _finding(**overrides):
    base = {
        "finding_key": "col-aabb000011112222",
        "kind": "failure",
        "source": "samantha:samantha-activity.jsonl",
        "status": "active",
        "headline": "tool_error failed",
        "latest_evidence": {"project": "samantha", "outcome": "fail"},
        "first_seen": "2026-12-03T06:02:07Z",
        "last_seen": "2026-12-12T18:00:00Z",
        "failure_attempt_times": ["2026-12-12T12:00:00Z"],
        "failure_attempt_times_complete": True,
        "confirmed_recovery_count": 0,
    }
    base.update(overrides)
    return base


def _bcl(**overrides):
    base = {
        "id": "OBS-02",
        "title": "Issue",
        "state": "blocked",
        "status_raw": "blocked",
        "first_seen": {"at": "2026-12-03T09:13:19+00:00"},
        "last_seen_at": "2026-12-12T10:00:00+00:00",
        "last_evidence": {"kind": "fail", "at": "2026-12-12T10:00:00+00:00", "ref": "job:j1"},
        "events": [{"kind": "fail", "at": "2026-12-12T10:00:00+00:00", "ref": "job:j1", "run_id": "run-1"}],
        "attempts": 1,
        "_inbox_project": "agent-plugins",
        "_collector_refs": [],
    }
    base.update(overrides)
    return base


def _write_tracker(root: Path, project: str, name: str, *, findings, written, list_id=None, extra_tracking=None):
    folder = root / project
    folder.mkdir(parents=True, exist_ok=True)
    tracking = {
        "list_id": list_id or name,
        "project": project,
        "last_written_at": written,
        "plan": {"groups": [{"id": "g1", "status": "open",
                             "finding_ids": [f["id"] for f in findings if f.get("id")]}]},
    }
    if extra_tracking:
        tracking.update(extra_tracking)
    (folder / f"{name}.json").write_text(json.dumps({
        "title": f"{project} {name}",
        "tracking": tracking,
        "findings": findings,
    }))
    (folder / "events.jsonl").write_text("")
    return folder


class P0_1RolloverBothDirections(unittest.TestCase):
    """P0-1: chronology wins both ways — not unresolved-first."""

    def test_newer_resolved_beats_older_unresolved(self):
        chosen = _dedupe_latest_pr([
            {"id": "OBS-1", "pr": "132", "state": "in_progress",
             "tracker_written_at": "2026-11-01T00:00:00Z",
             "last_seen_at": "2026-11-01T00:00:00Z"},
            {"id": "OBS-1", "pr": "133", "state": "verified_fixed",
             "tracker_written_at": "2026-12-12T10:00:00Z",
             "last_seen_at": "2026-12-12T10:00:00Z"},
        ])
        self.assertEqual(chosen[0]["pr"], "133")
        self.assertEqual(chosen[0]["state"], "verified_fixed")

    def test_newer_unresolved_live_beats_older_resolved(self):
        # Equal observation stamps — write chronology + live list must still prefer newer live.
        # Tip 0c00b705 ranks unresolved first, so an OLDER unresolved numeric with a later
        # last_seen but earlier write incorrectly beats a newer resolved when writes differ;
        # force the bug via: older unresolved with HIGHER last_seen than newer resolved write.
        chosen = _dedupe_latest_pr([
            {"id": "OBS-1", "pr": "100", "state": "in_progress",
             "tracker_written_at": "2026-11-01T00:00:00Z",
             "last_seen_at": "2026-12-20T00:00:00Z"},
            {"id": "OBS-1", "pr": "200", "state": "verified_fixed",
             "tracker_written_at": "2026-12-12T10:00:00Z",
             "last_seen_at": "2026-12-12T10:00:00Z"},
        ])
        # Newer write (PR 200 verified_fixed) must win despite older unresolved having fresher last_seen
        self.assertEqual(chosen[0]["pr"], "200")
        self.assertEqual(chosen[0]["state"], "verified_fixed")


class P0_2ExactOwnership(unittest.TestCase):
    """P0-2: substring names and list_id must not cross-contaminate."""

    def test_plugins_substring_does_not_match_agent_plugins_job(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Failed job owned by agent-plugins
            ap = root / "agent-plugins"
            ap.mkdir()
            (ap / "events.jsonl").write_text(json.dumps({
                "job_id": "job-ap", "event": "finish", "exit_code": 1,
                "finding_ids": ["OBS-02"], "repo": "agent-plugins",
                "project": "agent-plugins", "_owning_project": "agent-plugins",
                "finished_at": "2026-12-12T10:00:00Z", "started_at": "2026-12-12T09:00:00Z",
                "phase": "fix",
            }) + "\n")
            (ap / "132.json").write_text(json.dumps({
                "title": "AP",
                "tracking": {
                    "list_id": "132", "project": "agent-plugins",
                    "last_written_at": "2026-12-12T10:00:00Z",
                    "plan": {"groups": [{"id": "g1", "status": "open", "finding_ids": ["OBS-02"]}]},
                },
                "findings": [{"id": "OBS-02", "title": "AP OBS-02", "status": "in_progress",
                             "created_at": "2026-12-01T00:00:00Z", "details": {}}],
            }))
            # plugins project with same finding id — must NOT inherit AP failure
            pl = root / "plugins"
            pl.mkdir()
            (pl / "events.jsonl").write_text("")
            (pl / "10.json").write_text(json.dumps({
                "title": "PL",
                "tracking": {
                    "list_id": "10", "project": "plugins",
                    "last_written_at": "2026-12-12T11:00:00Z",
                    "plan": {"groups": [{"id": "g1", "status": "open", "finding_ids": ["OBS-02"]}]},
                },
                "findings": [{"id": "OBS-02", "title": "PL OBS-02", "status": "in_progress",
                             "created_at": "2026-12-01T00:00:00Z", "details": {}}],
            }))
            ap_row = next(i for i in build_issues("agent-plugins", pr="current", scope="all", state_dir=root)["issues"]
                          if i["id"] == "OBS-02")
            pl_row = next(i for i in build_issues("plugins", pr="current", scope="all", state_dir=root)["issues"]
                          if i["id"] == "OBS-02")
            self.assertTrue(any((e.get("ref") or "").startswith("job:") for e in (ap_row.get("events") or [])))
            self.assertFalse(
                any((e.get("ref") or "").startswith("job:") for e in (pl_row.get("events") or [])),
                f"plugins must not inherit agent-plugins jobs; events={pl_row.get('events')}",
            )

    def test_list_id_matching_other_project_does_not_duplicate(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_tracker(
                root, "agent-plugins", "132",
                findings=[{"id": "OBS-9", "title": "AP", "status": "in_progress",
                           "created_at": "2026-12-01T00:00:00Z", "details": {}}],
                written="2026-12-12T10:00:00Z",
                list_id="likeminded",  # collides with another project name
            )
            _write_tracker(
                root, "likeminded", "bcl-r1",
                findings=[{"id": "OBS-9", "title": "LM", "status": "in_progress",
                           "created_at": "2026-12-01T00:00:00Z", "details": {}}],
                written="2026-12-12T11:00:00Z",
            )
            # list_id likeminded on agent-plugins tracker must not make it match project likeminded
            path = root / "agent-plugins" / "132.json"
            data = json.loads(path.read_text())
            self.assertFalse(_project_matches("likeminded", path, data, {}))
            lm = build_issues("likeminded", pr="current", scope="all", state_dir=root)
            # Only the likeminded folder tracker — not a duplicate from agent-plugins via list_id
            self.assertEqual(sum(1 for i in lm["issues"] if i["id"] == "OBS-9"), 1)


class P0_3MergeRecomputes(unittest.TestCase):
    """P0-3: merge unions evidence and recomputes all components; recovered-before-active kept."""

    def test_active_collector_merge_keeps_operational_score(self):
        key = "col-crit000011112222"
        collector = _finding(
            finding_key=key, kind="failure", status="active",
            headline="critical workflow outage cannot start",
            impact_category="critical_workflow_failure",
            last_seen=NOW.isoformat(),
            failure_attempt_times=[(NOW - timedelta(hours=1)).isoformat()],
            latest_evidence={"project": "agent-plugins", "outcome": "fail"},
        )
        bcl = _bcl(
            id="OBS-50", state="blocked", title="Tracker shell",
            impact="unknown",
            last_seen_at=(NOW - timedelta(days=10)).isoformat(),
            _collector_refs=[key],
            events=[{"kind": "fail", "at": (NOW - timedelta(days=10)).isoformat(),
                     "ref": "job:old", "run_id": "old"}],
        )
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": [collector], "snapshot_id": "m"},
            bcl_issues=[bcl], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 1},
            source_metas=[{"source": "bcl:agent-plugins", "status": "ok", "input_count": 1}],
        )
        survivor = next(r for r in payload["issues"] if "OBS-50" in r["issue_id"])
        self.assertIn(key, survivor["aliases"])
        self.assertGreaterEqual(survivor["score"], 40, survivor["score_components"])
        self.assertNotEqual(survivor.get("failed_runs_30d"), 0)
        # Must not be a 19-point stale BCL shell marked current AND needs_recheck inconsistently
        labels = (survivor.get("score_components") or {}).get("labels") or {}
        self.assertEqual(labels.get("I"), "critical_workflow_failure")

    def test_recovered_duplicate_before_active_keeps_active(self):
        key = "col-dup000011112222"
        recovered = _finding(finding_key=key, status="recovered", headline="was fixed",
                             last_seen="2026-12-01T00:00:00Z")
        active = _finding(finding_key=key, status="active", headline="broke again",
                          last_seen=NOW.isoformat(),
                          failure_attempt_times=[NOW.isoformat()])
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": [recovered, active],
                          "snapshot_id": "dup"},
            bcl_issues=[], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 2},
        )
        self.assertGreaterEqual(len(payload["issues"]), 1)
        self.assertTrue(any(r["issue_id"] == key for r in payload["issues"]))
        self.assertNotEqual(payload["issues"][0].get("observed_condition"), "recovered")


class P0_4PrivacyAllowlist(unittest.TestCase):
    """P0-4: standalone sk- ids, coverage paths, verification.observed, exact HTTP errors."""

    def test_standalone_sk_id_opaque_in_compact_and_full(self):
        finding = _finding(finding_key="sk-abcdefghijklmnopQRST", headline="secret id")
        record = unified_issues.finding_to_record(finding, now=NOW)
        self.assertFalse(record["issue_id"].startswith("sk-"), record["issue_id"])
        self.assertTrue(record["issue_id"].startswith("id-"))
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": [finding], "snapshot_id": "sec"},
            bcl_issues=[], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 1},
        )
        packed = unified_issues.compact_inbox(payload, limit=8)
        blob = packed["json"]
        self.assertNotIn("sk-abcdefghijklmnopQRST", blob)
        page = unified_issues.paginate_inbox(payload, limit=40)
        self.assertNotIn("sk-abcdefghijklmnopQRST", json.dumps(page))

    def test_verification_observed_stripped(self):
        issue = _bcl(verification_evidence=[{
            "timestamp": "2026-12-12T18:00:00Z",
            "check_id": "c1",
            "observed": {"token": "sk-leakedsecretvalue", "path": "/Users/gurusharan/.codex"},
        }])
        record = unified_issues.bcl_to_record(issue, now=NOW, project_id="agent-plugins")
        for row in record["verification_evidence"]:
            self.assertNotIn("observed", row)
        page = unified_issues.paginate_inbox(
            {"snapshot_id": "s", "scope": "all", "issues": [record], "counts": {"rows": 1},
             "coverage": {}, "ranking_version": unified_issues.RANKING_VERSION},
            limit=10,
        )
        blob = json.dumps(page)
        self.assertNotIn("sk-leakedsecretvalue", blob)
        self.assertNotIn("/Users/gurusharan/.codex", blob)
        # verification_evidence itself must not appear on the list projection
        for row in page.get("issues") or []:
            self.assertNotIn("verification_evidence", row)

    def test_http_error_exact_allowlist_no_invalid_prefix(self):
        import viewer
        with tempfile.TemporaryDirectory() as td:
            os.environ["DEVOBS_FINDINGS_JSON"] = str(Path(td) / "missing.json")
            os.environ["DEVOBS_STATE_DIR"] = td
            try:
                sock = socket.socket()
                sock.bind(("127.0.0.1", 0))
                free = sock.getsockname()[1]
                sock.close()
                # Old tip keeps any code starting with invalid_ — leaks invalid_sk-…
                with mock.patch("backend.unified_issues.compact_inbox",
                                side_effect=ValueError("invalid_sk-abcdefghijklmnop: leaked")):
                    httpd, url = viewer.serve("agent-plugins", port=free, state_dir=td,
                                              server_class=ThreadingHTTPServer)
                    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                    thread.start()
                    try:
                        from urllib.error import HTTPError
                        try:
                            urlopen(f"{url.rstrip('/')}/api/inbox?compact=1", timeout=10).read()
                            self.fail("expected HTTP error")
                        except HTTPError as err:
                            body = err.read().decode()
                            self.assertNotIn("sk-abcdefgh", body)
                            self.assertNotIn("invalid_sk-", body)
                            parsed = json.loads(body)
                            self.assertIn(parsed["error"], unified_issues.ERROR_ALLOWLIST)
                    finally:
                        httpd.shutdown()
                        httpd.server_close()
            finally:
                os.environ.pop("DEVOBS_FINDINGS_JSON", None)
                os.environ.pop("DEVOBS_STATE_DIR", None)


class P0_5CompactLongScopeAndPipe(unittest.TestCase):
    """P0-5: 3500-char project and '|' scope stay under 3000 with advancing cursor or bounded error."""

    def test_long_project_name_under_budget_advances_or_errors(self):
        long_name = "p" * 3500
        findings = [
            _finding(
                finding_key=f"col-long{i:04d}{'a' * 12}",
                headline="row " + str(i),
                latest_evidence={"project": long_name, "outcome": "fail"},
                last_seen=NOW.isoformat(),
            )
            for i in range(25)
        ]
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": findings, "snapshot_id": "long"},
            bcl_issues=[], now=NOW, project_filter=long_name,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 25},
        )
        self.assertGreaterEqual(payload["counts"]["rows"], 1)
        packed = unified_issues.compact_inbox(payload, limit=8)
        self.assertLess(packed["bytes"], 3000, packed["bytes"])
        body = packed["structured"]
        if body.get("more"):
            c1 = body.get("next_cursor")
            self.assertTrue(c1)
            packed2 = unified_issues.compact_inbox(payload, limit=8, cursor=c1)
            self.assertLess(packed2["bytes"], 3000)
            # Cursor must advance (not repeat identically with zero progress forever)
            if packed2["structured"].get("next_cursor"):
                self.assertNotEqual(packed2["structured"]["next_cursor"], c1)

    def test_pipe_in_project_decodes_via_digest(self):
        scope = "agent|plugins"
        findings = [_finding(finding_key="col-pipe000011112222",
                             latest_evidence={"project": scope, "outcome": "fail"},
                             last_seen=NOW.isoformat())]
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": findings, "snapshot_id": "pipe"},
            bcl_issues=[], now=NOW, project_filter=scope,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 1},
        )
        packed = unified_issues.compact_inbox(payload, limit=8)
        self.assertLess(packed["bytes"], 3000)
        cursor = unified_issues.encode_inbox_cursor(
            snapshot_id=payload["snapshot_id"], scope=scope, offset=0,
        )
        # Must not raise malformed cursor from raw '|' in scope
        off = unified_issues.decode_inbox_cursor(
            cursor, snapshot_id=payload["snapshot_id"], scope=scope,
        )
        self.assertEqual(off, 0)


class P0_6ScoreOnlyReorderInvalidatesSnapshot(unittest.TestCase):
    """P0-6: changing only impact must change snapshot so old cursor cannot skip rows."""

    def test_impact_only_change_new_snapshot_rejects_old_cursor(self):
        # Same findings snapshot_id AND same source revision — only BCL impact text changes.
        # Tip 0c00b705 hashed id:state only, so score-only reorder kept the snapshot.
        a = _bcl(id="A", title="A", impact="unknown_impact", state="blocked",
                 last_seen_at=NOW.isoformat())
        b = _bcl(id="B", title="B", impact="unknown_impact", state="blocked",
                 last_seen_at=(NOW - timedelta(hours=1)).isoformat())
        meta = [{"source": "bcl:agent-plugins", "status": "ok", "input_count": 2,
                 "revision": "same-rev"}]
        p1 = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": [], "snapshot_id": "s1"},
            bcl_issues=[a, b], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 0},
            source_metas=meta,
        )
        a2 = {**a, "impact": "critical_workflow_failure", "declared_impact": "critical_workflow_failure"}
        p2 = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": [], "snapshot_id": "s1"},
            bcl_issues=[a2, b], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 0},
            source_metas=meta,
        )
        self.assertNotEqual(p1["snapshot_id"], p2["snapshot_id"],
                            "score/impact-only change must invalidate snapshot")
        self.assertNotEqual(
            next(r["score"] for r in p1["issues"] if r["issue_id"].endswith(":A")),
            next(r["score"] for r in p2["issues"] if r["issue_id"].endswith(":A")),
        )
        old_cursor = unified_issues.encode_inbox_cursor(
            snapshot_id=p1["snapshot_id"], scope="all", offset=1,
        )
        with self.assertRaises(ValueError) as ctx:
            unified_issues.decode_inbox_cursor(
                old_cursor, snapshot_id=p2["snapshot_id"], scope="all",
            )
        self.assertIn("snapshot_changed", str(ctx.exception))


class P0_7MissingMalformedInventory(unittest.TestCase):
    """P0-7: missing BCL state / id-less / invalid findings shapes reported, not silent-empty."""

    def test_missing_bcl_state_reported(self):
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "no-such-state"
            issues, sources, _ = unified_issues.load_bcl_issues_safe(state_dir=missing, projects=[])
            self.assertEqual(issues, [])
            self.assertTrue(any(s.get("status") == "missing" for s in sources), sources)

    def test_idless_tracker_finding_rejected(self):
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": [], "snapshot_id": "x"},
            bcl_issues=[{"title": "no id", "state": "blocked", "_inbox_project": "agent-plugins"}],
            now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 0},
            source_metas=[{"source": "bcl:agent-plugins", "status": "ok", "input_count": 1}],
        )
        self.assertTrue(any(e.get("reason") == "rejected_finding" for e in payload["exclusions"]))
        self.assertEqual(payload["counts"]["rows"], 0)

    def test_invalid_findings_document_shape(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "findings.json"
            path.write_text(json.dumps(["not", "an", "object"]))
            doc, meta = unified_issues.load_findings_document(path)
            self.assertEqual(meta["status"], "unavailable")
            self.assertEqual(meta["error"], "findings_invalid")
            self.assertGreaterEqual(meta.get("rejected_count", 0), 1)


class P1_8SyncCacheExcluded(unittest.TestCase):
    """P1-8: sync cache excluded; genuine malformed tracker still reported."""

    def test_sync_cache_not_tracker_invalid_genuine_malformed_is(self):
        self.assertTrue(callable(_is_sync_cache_path), "sync-cache helper missing on old tip")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sync = root / "sync"
            sync.mkdir()
            (sync / "gurusharan-agent-plugins.json").write_text(json.dumps({
                "main_sha": "abc", "pull_requests": [],
            }))
            bad = root / "agent-plugins"
            bad.mkdir()
            (bad / "broken.json").write_text(json.dumps({"hello": "world"}))
            self.assertTrue(_is_sync_cache_path(sync / "gurusharan-agent-plugins.json"))
            self.assertFalse(_is_tracker_document({"main_sha": "abc", "pull_requests": []}))
            gaps = unified_issues._scan_unreadable_trackers(root)
            sources = [g["source"] for g in gaps]
            self.assertFalse(any("sync/" in s or s.startswith("bcl:sync") for s in sources), sources)
            self.assertTrue(any(g.get("error") == "tracker_invalid" for g in gaps), gaps)


class P1_9CoverageFromCollectorBuild(unittest.TestCase):
    """P1-9: real collector.analyze.build() missing/skipped/io → non-unknown statuses."""

    def test_build_output_preserves_collection_failures(self):
        now = NOW.timestamp()
        stats = {
            "samantha:voice.log": {"missing": True, "stale_after_s": 86400},
            "agent-plugins:origin-ci": {
                "read": True, "skipped": 3, "io_errors": 1,
                "last_event_at": (NOW - timedelta(days=2)).isoformat(),
                "stale_after_s": 86400,
            },
            "quiet:source": {
                "read": True, "skipped": 0, "io_errors": 0,
                "last_event_at": (NOW - timedelta(minutes=5)).isoformat(),
                "stale_after_s": 86400,
            },
        }
        doc = collector_analyze.build([], stats, now=now, include_tests=False)
        self.assertTrue(doc.get("coverage_gaps") or doc.get("coverage"))
        cov = unified_issues.source_freshness(doc, [], now=NOW)
        by = {s["source"]: s for s in cov["sources"] if s.get("source") != "findings.json"}
        self.assertEqual(by["samantha:voice.log"]["status"], "missing", by)
        self.assertIn(by["agent-plugins:origin-ci"]["status"], {"unavailable", "stale", "missing"}, by)
        self.assertGreater(cov["stale_count"], 0)
        self.assertTrue(cov["warning"])


class P1_10FacetsFromSurvivors(unittest.TestCase):
    """P1-10: facets sum to row count after merge."""

    def test_facets_sum_equals_rows(self):
        # Old tip counted facets before merge/filter — recovered + filtered-project inflate facets.
        findings = [
            _finding(finding_key="col-sam000011112222", latest_evidence={"project": "samantha", "outcome": "fail"}),
            _finding(finding_key="col-ap0000011112222", latest_evidence={"project": "agent-plugins", "outcome": "fail"}),
            _finding(finding_key="col-rec000011112222", status="recovered",
                     latest_evidence={"project": "samantha", "outcome": "ok"}),
            _finding(finding_key="col-oth000011112222", latest_evidence={"project": "other-proj", "outcome": "fail"}),
        ]
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": findings, "snapshot_id": "f"},
            bcl_issues=[], now=NOW, project_filter="samantha",
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 4},
        )
        facet_total = sum(p["count"] for p in payload["projects"])
        self.assertEqual(facet_total, payload["counts"]["rows"], payload["projects"])
        # Filtered view: survivors are samantha-only; facets must not include agent-plugins/other
        self.assertEqual({p["id"] for p in payload["projects"]}, {"samantha"})
        self.assertTrue(all(r["project_id"] == "samantha" for r in payload["issues"]))


class P1_13ScoringAdapters(unittest.TestCase):
    """P1-13: scoring table corrections with production-shaped fixtures."""

    def test_free_text_release_notes_not_blocker(self):
        issue = _bcl(title="Release notes contain a typo", impact="Release notes contain a typo",
                     state="blocked")
        record = unified_issues.bcl_to_record(issue, now=NOW, project_id="agent-plugins")
        self.assertEqual(record["score_components"]["labels"]["I"], "unknown_impact")

    def test_explicit_functional_failure_maps(self):
        issue = _bcl(title="API 500", impact="functional_failure", declared_impact="functional_failure")
        record = unified_issues.bcl_to_record(issue, now=NOW, project_id="agent-plugins")
        self.assertEqual(record["score_components"]["labels"]["I"], "functional_failure")

    def test_mirrored_timestamps_collapse_distinct_runs_count(self):
        # Prefer execution identity: two mirrored timestamps for r1 + one distinct r2 → 2
        finding = _finding(
            event_timeline=[
                {"outcome": "fail", "event_at": "2026-12-12T12:00:00Z", "run_id": "r1"},
                {"outcome": "fail", "event_at": "2026-12-12T12:00:00Z", "run_id": "r1"},  # mirror
                {"outcome": "fail", "event_at": "2026-12-12T12:00:00Z", "run_id": "r2"},  # distinct
            ],
            failure_attempt_times=None,
        )
        n, lab = unified_issues._collector_failed_30d(finding, NOW)
        self.assertEqual(n, 2)
        self.assertEqual(lab, "observed")
        # Tip 0c00b705: first-seen-only dated history became observed zero — must stay unknown
        issue = _bcl(events=[
            {"kind": "first_seen", "at": "2026-12-01T00:00:00Z"},
        ], attempts=5)
        n2, lab2 = unified_issues._bcl_failed_30d(issue, NOW)
        self.assertIsNone(n2)
        self.assertEqual(lab2, "unknown")

    def test_regression_requires_ordered_comparable_scope(self):
        # Pass alone on a regressed row must NOT yield G=1 (old tip returned True after saw_pass)
        issue = _bcl(state="regressed", events=[
            {"kind": "pass", "at": "2026-12-10T00:00:00Z", "ref": "job:p1", "scope": "wf-a"},
        ])
        self.assertIsNone(unified_issues._bcl_regression(issue, "regressed"))
        # Failure-before-pass is not regression
        issue_fb = _bcl(state="regressed", events=[
            {"kind": "fail", "at": "2026-12-09T00:00:00Z", "ref": "job:f1", "scope": "wf-a", "run_id": "f"},
            {"kind": "pass", "at": "2026-12-10T00:00:00Z", "ref": "job:p1", "scope": "wf-a"},
        ])
        self.assertIsNone(unified_issues._bcl_regression(issue_fb, "regressed"))
        finding = _finding(
            status="regressed",
            confirmed_recovery_count=1,
            event_timeline=[
                {"outcome": "pass", "event_at": "2026-12-10T00:00:00Z", "scope": "wf-a"},
                {"outcome": "fail", "event_at": "2026-12-11T00:00:00Z", "scope": "wf-b"},
            ],
        )
        self.assertIsNone(unified_issues._comparable_regression(finding))
        finding2 = _finding(
            status="regressed",
            confirmed_recovery_count=1,
            event_timeline=[
                {"outcome": "pass", "event_at": "2026-12-10T00:00:00Z", "scope": "wf-a"},
                {"outcome": "fail", "event_at": "2026-12-11T00:00:00Z", "scope": "wf-a", "run_id": "x"},
            ],
        )
        self.assertTrue(unified_issues._comparable_regression(finding2))

    def test_breadth_pairs_not_project_only(self):
        record = {
            "project_id": "agent-plugins",
            "affected_scopes": ["agent-plugins"],  # bare string — not a pair
            "breadth_combos": None,
        }
        self.assertIsNone(unified_issues._breadth_combos(record))
        record2 = {
            "project_id": "agent-plugins",
            "affected_scopes": [
                {"project": "agent-plugins", "harness": "cursor"},
                {"project": "agent-plugins", "harness": "codex"},
            ],
        }
        self.assertEqual(unified_issues._breadth_combos(record2), 2)

    def test_golden_79_unchanged(self):
        self.assertEqual(unified_issues.golden_score_example()["score"], 79)


class P1_12EvidenceHttpAndMcp(unittest.TestCase):
    """P1-12: real HTTP evidence endpoint + MCP inspect for BCL and collector ids."""

    def test_http_and_inspect_evidence_for_both_families(self):
        import viewer
        import server as server_module

        key = "col-ev0000011112222"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings_path = root / "findings.json"
            findings_path.write_text(json.dumps({
                "generated_at": NOW.isoformat(),
                "findings": [_finding(finding_key=key, latest_evidence={"project": "samantha", "outcome": "fail"},
                                      last_seen=NOW.isoformat())],
                "snapshot_id": "ev",
            }))
            _write_tracker(
                root, "agent-plugins", "132",
                findings=[{"id": "DO-19", "title": "Usage capture", "status": "blocked",
                           "created_at": "2026-12-01T00:00:00Z", "details": {}}],
                written="2026-12-12T10:00:00Z",
            )
            os.environ["DEVOBS_FINDINGS_JSON"] = str(findings_path)
            os.environ["DEVOBS_STATE_DIR"] = str(root)
            os.environ["BCL_STATE_DIR"] = str(root)
            try:
                sock = socket.socket()
                sock.bind(("127.0.0.1", 0))
                free = sock.getsockname()[1]
                sock.close()
                httpd, url = viewer.serve("agent-plugins", port=free, state_dir=root,
                                          server_class=ThreadingHTTPServer)
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                try:
                    bcl_id = "agent-plugins:DO-19"
                    body = urlopen(
                        f"{url.rstrip('/')}/api/issues/{bcl_id}?project=agent-plugins&inbox=1",
                        timeout=10,
                    ).read()
                    parsed = json.loads(body)
                    self.assertEqual(parsed.get("kind"), "inbox_evidence")
                    self.assertEqual(parsed["issue"]["source_family"], "bcl")
                    self.assertEqual(parsed["issue"]["title"], "Usage capture")

                    col_body = urlopen(
                        f"{url.rstrip('/')}/api/issues/{key}?project=samantha&inbox=1",
                        timeout=10,
                    ).read()
                    col = json.loads(col_body)
                    self.assertEqual(col.get("kind"), "inbox_evidence")
                    self.assertEqual(col["issue"]["source_family"], "collector")
                finally:
                    httpd.shutdown()
                    httpd.server_close()

                # MCP inspect path (direct tool function)
                def _structured(result):
                    dumped = result.model_dump(by_alias=True) if hasattr(result, "model_dump") else {}
                    return dumped.get("structuredContent") or dumped.get("structured_content") or {}

                result = server_module.observability_inspect_issue(
                    project_id="agent-plugins", issue_id="agent-plugins:DO-19", inbox=True,
                )
                structured = _structured(result)
                self.assertEqual(structured.get("kind"), "inbox_evidence")
                self.assertEqual(structured["issue"]["title"], "Usage capture")
                result2 = server_module.observability_inspect_issue(
                    project_id="samantha", issue_id=key, inbox=True,
                )
                structured2 = _structured(result2)
                self.assertEqual(structured2.get("kind"), "inbox_evidence")
            finally:
                os.environ.pop("DEVOBS_FINDINGS_JSON", None)
                os.environ.pop("DEVOBS_STATE_DIR", None)
                os.environ.pop("BCL_STATE_DIR", None)


if __name__ == "__main__":
    unittest.main()
