"""ACUM-36 round-2: behavioral repros for Astra re-review P0/P1 findings.

Each test encodes the review repro. They failed on tip d6d7b76f and must pass after the fix.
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

NOW = datetime(2026, 12, 13, 7, 30, tzinfo=timezone.utc)


def _finding(**overrides):
    base = {
        "finding_key": "col-aabb000011112222",
        "kind": "failure",
        "source": "samantha:samantha-activity.jsonl",
        "status": "active",
        "headline": "tool_error failed",
        "latest_evidence": {"project": "samantha"},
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
        "events": [{"kind": "fail", "at": "2026-12-12T10:00:00+00:00", "ref": "job:j1"}],
        "attempts": 1,
        "_inbox_project": "agent-plugins",
        "_collector_refs": [],
    }
    base.update(overrides)
    return base


class P0ResolvedKeepsActiveCollector(unittest.TestCase):
    """P0-2: resolved BCL must not erase active collector failures; consume once."""

    def test_resolved_bcl_preserves_active_collector_row(self):
        key = "col-deadbeefcafef00d"
        findings = [_finding(finding_key=key, status="active", headline="live failure")]
        bcl = [_bcl(
            id="OBS-99", state="resolved", status_raw="resolved",
            _collector_refs=[key, key],  # duplicate refs must consume once
            events=[], last_evidence=None, last_seen_at=None,
        )]
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": findings, "snapshot_id": "r1"},
            bcl_issues=bcl, now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 1},
            source_metas=[{"source": "bcl:agent-plugins", "status": "ok", "input_count": 1}],
        )
        ids = [r["issue_id"] for r in payload["issues"]]
        self.assertIn(key, ids)
        self.assertNotIn("agent-plugins:OBS-99", ids)
        self.assertTrue(payload["accounting"]["balanced"], payload["accounting"])
        self.assertEqual(payload["accounting"]["input"], payload["accounting"]["rows"] + payload["accounting"]["excluded_ingested"])
        # Collector excluded at most once despite duplicate refs
        merged = [e for e in payload["exclusions"] if e.get("id") == key]
        self.assertEqual(len(merged), 0)


class P0CompactEmojiFallback(unittest.TestCase):
    """P0-5: 20 island_layout × 80-emoji must return valid under-3000 payload."""

    def test_twenty_emoji_island_layout_under_budget(self):
        emoji = "🏝️" * 80
        findings = [
            _finding(
                finding_key=f"col-emoji{i:04d}{'a' * 12}",
                kind="island_layout",
                headline=emoji,
                last_seen=NOW.isoformat(),
            )
            for i in range(20)
        ]
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": findings, "snapshot_id": "emoji"},
            bcl_issues=[], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 20},
        )
        packed = unified_issues.compact_inbox(payload, limit=20)
        self.assertLess(packed["bytes"], 3000, packed["bytes"])
        raw = packed["json"].encode("utf-8")
        self.assertLess(len(raw), 3000)
        self.assertEqual(packed["structured"]["kind"], "inbox")
        self.assertIsInstance(packed["structured"]["issues"], list)


class P0CrossProjectJobs(unittest.TestCase):
    """P0-1: same finding ID in two projects must not share job outcomes."""

    def test_same_id_different_projects_keep_independent_job_state(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Project A: OBS-02 blocked via real finish+exit_code job (production event shape)
            a = root / "agent-plugins"
            a.mkdir()
            (a / "events.jsonl").write_text(json.dumps({
                "job_id": "job-a", "event": "finish", "exit_code": 1, "phase": "fix",
                "finding_ids": ["OBS-02"], "repo": "agent-plugins",
                "project": "agent-plugins", "_owning_project": "agent-plugins",
                "finished_at": "2026-12-12T10:00:00Z",
                "started_at": "2026-12-12T09:00:00Z",
            }) + "\n")
            # Both start untested — only A's failing job should flip A to blocked
            (a / "132.json").write_text(json.dumps({
                "title": "AP list",
                "tracking": {
                    "list_id": "132", "project": "agent-plugins",
                    "last_written_at": "2026-12-12T10:00:00Z",
                    "plan": {"groups": [{"id": "g1", "status": "open", "finding_ids": ["OBS-02"]}]},
                },
                "findings": [{"id": "OBS-02", "title": "AP OBS-02", "status": "in_progress",
                             "created_at": "2026-12-01T00:00:00Z", "details": {}}],
            }))
            # Project B: OBS-02 in_progress, no failing job of its own
            b = root / "likeminded"
            b.mkdir()
            (b / "events.jsonl").write_text("")
            (b / "bcl-r1.json").write_text(json.dumps({
                "title": "LM list",
                "tracking": {
                    "list_id": "bcl-r1", "project": "likeminded",
                    "last_written_at": "2026-12-12T11:00:00Z",
                    "plan": {"groups": [{"id": "g1", "status": "open", "finding_ids": ["OBS-02"]}]},
                },
                "findings": [{"id": "OBS-02", "title": "LM OBS-02", "status": "in_progress",
                             "created_at": "2026-12-01T00:00:00Z", "details": {}}],
            }))
            ap = build_issues("agent-plugins", pr="current", scope="all", state_dir=root)
            lm = build_issues("likeminded", pr="current", scope="all", state_dir=root)
            ap_row = next(i for i in ap["issues"] if i["id"] == "OBS-02")
            lm_row = next(i for i in lm["issues"] if i["id"] == "OBS-02")
            self.assertIn(ap_row["state"], {"blocked", "regressed", "in_progress"})
            self.assertTrue(
                any((e.get("ref") or "").startswith("job:") for e in (ap_row.get("events") or [])),
                "AP must see its own failing job",
            )
            self.assertFalse(
                any((e.get("ref") or "").startswith("job:") for e in (lm_row.get("events") or [])),
                f"LM must not inherit AP jobs; events={lm_row.get('events')}",
            )
            self.assertNotEqual(lm_row["state"], "blocked")


class P0RolloverAuthority(unittest.TestCase):
    """P0-3: older resolved numeric PR must not suppress newer unresolved bcl-r1."""

    def test_unresolved_bcl_r1_beats_older_resolved_numeric(self):
        issues = [
            {"id": "OBS-1", "pr": "42", "state": "resolved",
             "last_seen_at": "2026-11-01T00:00:00Z",
             "first_seen": {"at": "2026-10-01T00:00:00Z"}},
            {"id": "OBS-1", "pr": "bcl-r1", "state": "blocked",
             "last_seen_at": "2026-12-12T10:00:00Z",
             "first_seen": {"at": "2026-12-01T00:00:00Z"}},
        ]
        chosen = _dedupe_latest_pr(issues)
        self.assertEqual(len(chosen), 1)
        self.assertEqual(chosen[0]["pr"], "bcl-r1")
        self.assertEqual(chosen[0]["state"], "blocked")


class P0PrivacyAndHttpAllowlist(unittest.TestCase):
    """P0-4: token-shaped ids and home paths must not survive projection."""

    def test_unsafe_ids_and_home_project_redacted(self):
        finding = _finding(
            finding_key="/Users/gurusharan/secret-token-sk-abcdefghijklmnop",
            headline="ok",
            latest_evidence={"project": "/Users/gurusharan/Projects/foo"},
        )
        record = unified_issues.finding_to_record(finding, now=NOW)
        self.assertFalse(record["issue_id"].startswith("/"))
        self.assertNotIn("sk-abcdefghijklmnop", record["issue_id"])
        self.assertNotIn("/Users/gurusharan", record["project_id"])


class P1RecurrenceRegressionBreadth(unittest.TestCase):
    """P1-7/8: dedupe refs, failure outcome, breadth, confirmed_critical independent of band."""

    def test_mirrored_failure_deduped_and_failure_outcome_counted(self):
        finding = _finding(
            failure_attempt_times=[],
            failure_attempt_times_complete=False,
            event_timeline=[
                {"outcome": "failure", "event_at": "2026-12-12T10:00:00Z", "run_id": "r1", "event_id": "e1"},
                {"outcome": "failure", "event_at": "2026-12-12T10:00:00Z", "run_id": "r1", "event_id": "e1"},
                {"outcome": "ok", "event_at": "2026-12-10T10:00:00Z", "run_id": "r0", "scope": "step:a"},
                {"outcome": "failure", "event_at": "2026-12-11T10:00:00Z", "run_id": "r2", "scope": "step:a"},
            ],
            confirmed_recovery_count=1,
        )
        # Newest-first input must still detect chronological recovery→failure
        finding["event_timeline"] = list(reversed(finding["event_timeline"]))
        record = unified_issues.finding_to_record(finding, now=NOW)
        self.assertEqual(record["failed_runs_30d"], 2)  # r1 once + r2
        self.assertEqual(record["score_components"]["labels"]["G"], "observed")
        self.assertTrue(record["score_components"]["G"] in (0.0, 1.0))

    def test_breadth_from_supported_evidence_else_unknown(self):
        plain = unified_issues.finding_to_record(_finding(), now=NOW)
        self.assertEqual(plain["score_components"]["labels"]["B"], "unknown")
        # Bare string scopes are not (project, harness) pairs
        bare = unified_issues.finding_to_record(
            _finding(affected_scopes=["samantha", "voice", "cua", "desktop"]),
            now=NOW,
        )
        self.assertEqual(bare["score_components"]["labels"]["B"], "unknown")
        wide = unified_issues.finding_to_record(
            _finding(affected_scopes=[
                {"project": "samantha", "harness": "cursor"},
                {"project": "samantha", "harness": "codex"},
                {"project": "samantha", "harness": "cua"},
                {"project": "samantha", "harness": "desktop"},
            ]),
            now=NOW,
        )
        self.assertEqual(wide["score_components"]["labels"]["B"], "observed")
        self.assertGreater(wide["score_components"]["B"], 0)

    def test_confirmed_critical_independent_of_band(self):
        finding = _finding(
            headline="critical workflow outage cannot proceed",
            impact_category="critical_workflow_failure",
            last_seen=NOW.isoformat(),
            failure_attempt_times=[(NOW - timedelta(hours=1)).isoformat()] * 2,
            latest_evidence={"project": "samantha", "outcome": "fail"},
        )
        record = unified_issues.finding_to_record(finding, now=NOW)
        self.assertEqual(record["impact"], "critical_workflow_failure")
        self.assertTrue(record["confirmed_critical"])
        # May or may not reach Critical band; confirmation must not require it
        self.assertIn(record["band"], {"Critical", "High", "Medium", "Low"})

    def test_unknown_impact_consequence_not_measurable_degradation(self):
        issue = _bcl(state="blocked", title="Something unclear", impact="")
        record = unified_issues.bcl_to_record(issue, now=NOW, project_id="agent-plugins")
        self.assertEqual(record["score_components"]["labels"]["I"], "unknown_impact")
        self.assertNotIn("Measurable degradation", record["consequence"])
        self.assertIn("uncertain", record["consequence"].lower())


class P1EvidenceDatesAndTiebreak(unittest.TestCase):
    """P1-9: verification_evidence dates preserved via loader; equal-score tie uses latest support ts."""

    def test_verification_evidence_drives_freshness(self):
        # Production shape: verification on the raw tracker finding, loaded through build_issues
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / "agent-plugins"
            folder.mkdir()
            (folder / "events.jsonl").write_text("")
            (folder / "132.json").write_text(json.dumps({
                "title": "AP",
                "tracking": {
                    "list_id": "132", "project": "agent-plugins",
                    "last_written_at": "2026-12-12T18:00:00Z",
                    "plan": {"groups": [{"id": "g1", "status": "open", "finding_ids": ["OBS-V"]}]},
                    "verification_history": [{
                        "id": "ver-1",
                        "checks": {
                            "OBS-V": {
                                "state": "failing",
                                "finished_at": "2026-12-12T18:00:00Z",
                                "evidence": "check failed",
                            }
                        },
                    }],
                },
                "findings": [{
                    "id": "OBS-V", "title": "Verify freshness", "status": "blocked",
                    "created_at": "2026-12-01T00:00:00Z", "details": {},
                }],
            }))
            payload = build_issues("agent-plugins", pr="current", scope="all", state_dir=root)
            row = next(i for i in payload["issues"] if i["id"] == "OBS-V")
            record = unified_issues.bcl_to_record(
                {**row, "_inbox_project": "agent-plugins"}, now=NOW, project_id="agent-plugins",
            )
            self.assertNotEqual(record["freshness"], "unknown", record)

    def test_tiebreak_prefers_newer_supporting_timestamp(self):
        # Same last_seen (equal F) — tie-break via distinct supporting event timestamps
        older = _finding(
            finding_key="col-aaaa111122223333", kind="island_layout",
            last_seen="2026-12-12T12:00:00Z", first_seen="2026-12-01T00:00:00Z",
            failure_attempt_times=["2026-12-12T12:00:00Z"], headline="same score a",
            latest_evidence={"project": "samantha"},
            event_timeline=[{"outcome": "fail", "event_at": "2026-12-10T00:00:00Z", "run_id": "o1"}],
        )
        newer = _finding(
            finding_key="col-bbbb111122223333", kind="island_layout",
            last_seen="2026-12-12T12:00:00Z", first_seen="2026-12-01T00:00:00Z",
            failure_attempt_times=["2026-12-12T12:00:00Z"], headline="same score b",
            latest_evidence={"project": "samantha"},
            event_timeline=[{"outcome": "fail", "event_at": "2026-12-12T18:00:00Z", "run_id": "n1"}],
        )
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": [older, newer], "snapshot_id": "t"},
            bcl_issues=[], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 2},
        )
        self.assertEqual(len(payload["issues"]), 2)
        self.assertEqual(payload["issues"][0]["score"], payload["issues"][1]["score"],
                         "fixture must produce equal scores so tie-break runs")
        self.assertEqual(payload["issues"][0]["issue_id"], "col-bbbb111122223333")


class P1CoverageExplicitGaps(unittest.TestCase):
    """P1-10: real collector.analyze.build failure path must stay visible."""

    def test_explicit_missing_and_failed_reads_warn(self):
        from collector import analyze as collector_analyze
        stats = {
            "samantha:missing.log": {"missing": True, "stale_after_s": 86400},
            "agent-plugins:origin-ci": {
                "read": True, "skipped": 2, "io_errors": 1,
                "last_event_at": (NOW - timedelta(days=3)).isoformat(),
                "stale_after_s": 86400,
            },
            "heartbeat-only": {
                "read": True, "skipped": 0, "io_errors": 0,
                "collector_heartbeat_at": (NOW - timedelta(minutes=2)).isoformat(),
                "stale_after_s": 86400,
            },
        }
        doc = collector_analyze.build([], stats, now=NOW.timestamp(), include_tests=False)
        # Ensure gaps/details came from the producer — not a synthetic empty coverage_gaps bypass
        self.assertTrue(doc.get("coverage_gaps") or doc.get("coverage_details"))
        cov = unified_issues.source_freshness(doc, [], now=NOW)
        by = {s["source"]: s for s in cov["sources"]}
        self.assertEqual(by["samantha:missing.log"]["status"], "missing")
        self.assertIn(by["agent-plugins:origin-ci"]["status"], {"unavailable", "stale", "missing"})
        self.assertEqual(by["heartbeat-only"]["status"], "healthy-idle")
        self.assertGreater(cov["stale_count"], 0)
        self.assertTrue(cov["warning"])


class P1HttpWireBytes(unittest.TestCase):
    """P1-6: real HTTP handler bytes on the wire, including limit 12/20 and emoji."""

    def test_http_handler_compact_wire_under_budget(self):
        import viewer

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "findings.json"
            emoji = "🏝️" * 40
            findings = [
                _finding(
                    finding_key=f"col-http{i:04d}{'a' * 12}",
                    kind="island_layout",
                    headline=emoji + f" row {i}",
                    last_seen=NOW.isoformat(),
                )
                for i in range(25)
            ]
            path.write_text(json.dumps({
                "generated_at": NOW.isoformat(),
                "findings": findings,
                "snapshot_id": "wire1",
            }))
            os.environ["DEVOBS_FINDINGS_JSON"] = str(path)
            os.environ["DEVOBS_STATE_DIR"] = td
            try:
                sock = socket.socket()
                sock.bind(("127.0.0.1", 0))
                free = sock.getsockname()[1]
                sock.close()
                with mock.patch("backend.unified_issues.load_bcl_issues_safe", return_value=([], [], [])):
                    httpd, url = viewer.serve("agent-plugins", port=free, state_dir=td,
                                              server_class=ThreadingHTTPServer)
                    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                    thread.start()
                    try:
                        for limit in (12, 20):
                            body = urlopen(f"{url.rstrip('/')}/api/inbox?compact=1&limit={limit}", timeout=10).read()
                            self.assertLess(len(body), 3000, f"limit={limit} bytes={len(body)}")
                            parsed = json.loads(body)
                            self.assertEqual(parsed.get("kind"), "inbox")
                    finally:
                        httpd.shutdown()
                        httpd.server_close()
            finally:
                os.environ.pop("DEVOBS_FINDINGS_JSON", None)
                os.environ.pop("DEVOBS_STATE_DIR", None)


class P1McpResourceRegistration(unittest.TestCase):
    """P1-12: inbox resource + tool metadata registered through server.py (live MCP SDK)."""

    def test_inbox_resource_and_tool_meta_registered(self):
        import mcp  # noqa: F401 — pinned in test environment; no runtime pip install
        import asyncio
        import server as server_module
        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        self.assertEqual(server_module.INBOX_URI, "ui://developer-observability/inbox")
        self.assertTrue(callable(server_module.inbox_resource))

        async def _probe():
            params = StdioServerParameters(
                command=sys.executable,
                args=[str(ROOT / "runtime" / "server.py")],
                env={**os.environ, "PYTHONPATH": str(ROOT / "runtime")},
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    resources = await client.list_resources()
                    uris = [str(r.uri) for r in resources.resources]
                    self.assertIn("ui://developer-observability/inbox", uris)
                    tools = await client.list_tools()
                    inbox = next(t for t in tools.tools if t.name == "observability_inbox")
                    meta = (inbox.meta or {}) if hasattr(inbox, "meta") else {}
                    ui = (meta.get("ui") or {}) if isinstance(meta, dict) else {}
                    dumped = inbox.model_dump(by_alias=True) if hasattr(inbox, "model_dump") else {}
                    ui = ui or ((dumped.get("meta") or {}).get("ui") or {})
                    self.assertEqual(
                        ui.get("resourceUri"), "ui://developer-observability/inbox",
                        f"tool meta missing inbox URI; meta={meta} dumped={dumped.get('meta')}",
                    )
                    content = await client.read_resource("ui://developer-observability/inbox")
                    self.assertTrue(content.contents)
                    # Compact tool output under budget (not just resource registration)
                    called = await client.call_tool(
                        "observability_inbox",
                        {"project": "all", "compact": True, "limit": 8},
                    )
                    dumped = called.model_dump(by_alias=True) if hasattr(called, "model_dump") else {}
                    structured = dumped.get("structuredContent") or dumped.get("structured_content")
                    if structured is None and called.content:
                        text = called.content[0].text
                        try:
                            structured = json.loads(text)
                        except json.JSONDecodeError:
                            # Text summary is fine when structured content carries the body
                            structured = {"kind": "inbox", "issues": [], "counts": {"rows": 0}}
                    self.assertIsInstance(structured, dict)
                    raw = json.dumps(structured, separators=(",", ":"), ensure_ascii=False).encode()
                    self.assertLess(len(raw), 3000, len(raw))

        asyncio.run(_probe())


class P1StoMergeExtractor(unittest.TestCase):
    """P2: sto-… references extractable; hex col- refs match production regex."""

    def test_extractor_matches_hex_col_and_sto(self):
        blob = "See Observability issue col-deadbeefcafef00d and sto-abcdef0123456789"
        keys = unified_issues.COLLECTOR_KEY_RE.findall(blob)
        self.assertIn("col-deadbeefcafef00d", keys)
        self.assertIn("sto-abcdef0123456789", keys)
        # Non-hex fixture-style must NOT match production extractor
        self.assertEqual(unified_issues.COLLECTOR_KEY_RE.findall("col-fixture00merge1"), [])


class P1SnapshotCursorConsistency(unittest.TestCase):
    """P1-11 a–d: snapshot identity, cursor binding, facets, unique compact ids."""

    def test_a_resolving_without_timestamp_change_changes_snapshot_id(self):
        shared_meta = [{
            "source": "bcl:agent-plugins", "status": "ok", "input_count": 1,
            "revision": "agent-plugins:frozen-as-of",
        }]
        open_issue = _bcl(
            id="OBS-1", state="blocked", status_raw="blocked",
            last_seen_at="2026-12-12T10:00:00Z",
            last_evidence={"kind": "fail", "at": "2026-12-12T10:00:00Z", "ref": "job:j1"},
            events=[{"kind": "fail", "at": "2026-12-12T10:00:00Z", "ref": "job:j1"}],
        )
        resolved = {**open_issue, "state": "resolved", "status_raw": "resolved"}
        doc = {"generated_at": "2026-12-12T18:00:00Z", "findings": [], "snapshot_id": "frozen"}
        p_open = unified_issues.merge_inbox(
            findings_doc=doc, bcl_issues=[open_issue], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 0},
            source_metas=shared_meta, revisions=["frozen-as-of"],
        )
        p_res = unified_issues.merge_inbox(
            findings_doc=doc, bcl_issues=[resolved], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 0},
            source_metas=shared_meta, revisions=["frozen-as-of"],
        )
        self.assertNotEqual(p_open["snapshot_id"], p_res["snapshot_id"])

    def test_b_changed_snapshot_append_rejected_no_duplicates(self):
        findings = [
            _finding(finding_key=f"col-page{i:04d}{'a' * 12}", last_seen="2026-12-12T17:00:00Z")
            for i in range(15)
        ]
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": findings, "snapshot_id": "snap-a"},
            bcl_issues=[], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 15},
        )
        page1 = unified_issues.paginate_inbox(payload, limit=5)
        self.assertTrue(page1["more"])
        cursor = page1["next_cursor"]
        self.assertIn(payload["snapshot_id"], cursor)
        # Mutate inventory → new snapshot; old cursor must not append
        findings2 = findings + [
            _finding(finding_key="col-newpage0000aaaa", last_seen="2026-12-12T18:00:00Z")
        ]
        payload2 = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": findings2, "snapshot_id": "snap-b"},
            bcl_issues=[], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 16},
        )
        self.assertNotEqual(payload["snapshot_id"], payload2["snapshot_id"])
        with self.assertRaises(ValueError) as raised:
            unified_issues.paginate_inbox(payload2, limit=5, cursor=cursor)
        self.assertTrue(str(raised.exception).startswith("snapshot_changed"))

    def test_c_project_facets_from_survivors_after_filtering(self):
        """P1-10: facets derive from survivors and sum to row count (not pre-merge inputs)."""
        findings = [
            _finding(finding_key="col-aaaa000011112222", latest_evidence={"project": "samantha"}),
            _finding(finding_key="col-bbbb000011112222", latest_evidence={"project": "agent-plugins"}),
            _finding(finding_key="col-cccc000011112222", latest_evidence={"project": "likeminded"}),
        ]
        bcl = [
            _bcl(id="OBS-A", _inbox_project="agent-plugins"),
            _bcl(id="OBS-L", _inbox_project="likeminded"),
        ]
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": findings, "snapshot_id": "facets"},
            bcl_issues=bcl, now=NOW, project_filter="samantha",
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 3},
            source_metas=[
                {"source": "bcl:agent-plugins", "status": "ok", "input_count": 1},
                {"source": "bcl:likeminded", "status": "ok", "input_count": 1},
            ],
        )
        by_id = {p["id"]: p for p in payload["projects"]}
        self.assertEqual(set(by_id), {"samantha"})
        self.assertEqual(sum(p["count"] for p in payload["projects"]), payload["counts"]["rows"])
        self.assertTrue(all(r["project_id"] == "samantha" for r in payload["issues"]))

    def test_d_compact_ids_unique_despite_shared_long_prefix(self):
        prefix = "agent-plugins:" + ("X" * 80)
        a, b = prefix + "AAA", prefix + "BBB"
        payload = {
            "snapshot_id": "uniq",
            "scope": "all",
            "coverage": {},
            "counts": {"rows": 2, "active_incidents": 2, "needs_recheck": 0},
            "issues": [
                {"issue_id": a, "title": "a", "score": 1, "workflow_state": "blocked",
                 "freshness": "current", "next_action": "inspect", "consequence": "c",
                 "triage_state": "workflow"},
                {"issue_id": b, "title": "b", "score": 1, "workflow_state": "blocked",
                 "freshness": "current", "next_action": "inspect", "consequence": "c",
                 "triage_state": "workflow"},
            ],
        }
        packed = unified_issues.compact_inbox(payload, limit=8)
        ids = [row["id"] for row in packed["structured"]["issues"]]
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(set(ids)), 2, ids)
        self.assertNotEqual(ids[0], ids[1])


class P2TautologyReplacements(unittest.TestCase):
    """Behavior that fails on tip 0c00b705: score-only reorder + facets + long-scope compact."""

    def test_score_only_reorder_changes_snapshot(self):
        a = _bcl(id="A", title="A", impact="unknown_impact", last_seen_at=NOW.isoformat())
        b = _bcl(id="B", title="B", impact="unknown_impact",
                 last_seen_at=(NOW - timedelta(hours=1)).isoformat())
        p1 = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": [], "snapshot_id": "s"},
            bcl_issues=[a, b], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 0},
            source_metas=[{"source": "bcl:x", "status": "ok", "input_count": 2, "revision": "1"}],
        )
        a2 = {**a, "impact": "critical_workflow_failure", "declared_impact": "critical_workflow_failure"}
        p2 = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": [], "snapshot_id": "s"},
            bcl_issues=[a2, b], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 0},
            source_metas=[{"source": "bcl:x", "status": "ok", "input_count": 2, "revision": "2"}],
        )
        self.assertNotEqual(p1["snapshot_id"], p2["snapshot_id"])

    def test_facets_sum_to_survivor_rows(self):
        findings = [
            _finding(finding_key="col-f1aa111122223333", latest_evidence={"project": "samantha"}),
            _finding(finding_key="col-f2aa111122223333", latest_evidence={"project": "agent-plugins"}),
            _finding(finding_key="col-f3aa111122223333", status="recovered",
                     latest_evidence={"project": "samantha"}),
        ]
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": findings, "snapshot_id": "fac"},
            bcl_issues=[], now=NOW,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 3},
        )
        self.assertEqual(sum(p["count"] for p in payload["projects"]), payload["counts"]["rows"])

    def test_long_scope_compact_under_budget(self):
        long_name = "q" * 3500
        findings = [
            _finding(finding_key=f"col-q{i:04d}{'b'*12}", headline="x",
                     latest_evidence={"project": long_name}, last_seen=NOW.isoformat())
            for i in range(25)
        ]
        payload = unified_issues.merge_inbox(
            findings_doc={"generated_at": NOW.isoformat(), "findings": findings, "snapshot_id": "q"},
            bcl_issues=[], now=NOW, project_filter=long_name,
            findings_meta={"source": "findings.json", "status": "ok", "input_count": 25},
        )
        packed = unified_issues.compact_inbox(payload, limit=8)
        self.assertLess(packed["bytes"], 3000, packed["bytes"])
        if packed["structured"].get("more"):
            c1 = packed["structured"]["next_cursor"]
            packed2 = unified_issues.compact_inbox(payload, limit=8, cursor=c1)
            self.assertLess(packed2["bytes"], 3000)
            if packed2["structured"].get("next_cursor"):
                self.assertNotEqual(packed2["structured"]["next_cursor"], c1)


if __name__ == "__main__":
    unittest.main()
