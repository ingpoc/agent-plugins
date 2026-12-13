"""PR 3 acceptance: snapshot + public redaction through production build_inbox.

Every case uses real files on disk and `unified_issues.build_inbox` (or HTTP/MCP
entry points). Mutations edit production source — see scripts/mutate_inbox_pr3.py.
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend import inbox_public as public  # noqa: E402
from backend import inbox_snapshot as snap  # noqa: E402
from backend import unified_issues  # noqa: E402
from inbox_prod_helpers import write_findings, write_tracker  # noqa: E402


def _clock(hour=12) -> datetime:
    return datetime(2026, 12, 13, hour, 0, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _mid_range_corpus(root: Path, n: int = 584) -> Path:
    """Real-sized survivor corpus (~584) with mid-range ages (not near F/A boundaries)."""
    now = _clock()
    # Support age ~12h → freshness current; unresolved age ~10d → A mid-range.
    support = _iso(now - timedelta(hours=12))
    first = _iso(now - timedelta(days=10))
    findings = []
    for i in range(n):
        findings.append({
            "finding_key": f"col-{i:012x}",
            "owner_ref": "owner:agent-plugins",
            "status": f"active SENTINEL_SECRET_PATH_/Users/nobody/token-{i}",
            "kind": "failure",
            "headline": f"SENTINEL_SECRET_PATH_/Users/nobody/token-{i}",
            "what_happened": f"raw observed SENTINEL_{i}",
            "event_timeline": [{
                "outcome": "failure",
                "at": support,
                "run_id": f"run-{i}",
            }],
            "first_seen_at": first,
        })
    # Config maps owner:agent-plugins
    cfg = root / "config.json"
    cfg.write_text(json.dumps({
        "projects": {
            "agent-plugins": {"label": "Agent Plugins", "owners": ["owner:agent-plugins"]},
        }
    }))
    path = write_findings(root, findings)
    write_tracker(root, "agent-plugins", "200", findings=[{
        "id": "ANCHOR-1", "status": "untested", "first_seen": {"at": first},
    }], written=support)
    return path


class MergeReceiptDedupe(unittest.TestCase):
    def test_one_receipt_per_survivor_input_set(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            support = _iso(_clock() - timedelta(hours=12))
            # Same tracker id across multiple PR files → would previously multiply receipts.
            for pr in ("120", "121", "122", "123", "124", "125"):
                write_tracker(root, "agent-plugins", pr, findings=[{
                    "id": "OBS-23",
                    "status": "in_progress",
                    "details": {"Observability issue": "col-aaaaaaaaaaaa"},
                    "first_seen": {"at": support},
                }], written=support)
            write_findings(root, [{
                "finding_key": "col-aaaaaaaaaaaa",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "event_timeline": [{"outcome": "failure", "at": support, "run_id": "r1"}],
            }])
            (root / "config.json").write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            payload = unified_issues.build_inbox(
                state_dir=root, findings_path=root / "findings.json",
                config_path=root / "config.json", now=_clock(),
            )
            rec = payload["_reconciled"]
            keys = [
                (r.survivor_key, r.disposition, frozenset(r.input_keys))
                for r in rec.merge_receipts
            ]
            self.assertEqual(len(keys), len(set(keys)), keys)
            adopted = [r for r in rec.merge_receipts if r.disposition == "adopted_collector" and r.survivor_key == "OBS-23"]
            self.assertEqual(len(adopted), 1, adopted)

    def test_dedup_helper_collapses_duplicate_keys(self):
        """Two identical tracker identities adopting one collector → one receipt."""
        from backend.inbox_ingest import Inventory
        from backend.inbox_reconcile import global_inventory

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            support = _iso(_clock() - timedelta(hours=12))
            write_tracker(root, "agent-plugins", "120", findings=[{
                "id": "OBS-23",
                "status": "in_progress",
                "details": {"Observability issue": "col-aaaaaaaaaaaa"},
                "first_seen": {"at": support},
            }], written=support)
            write_findings(root, [{
                "finding_key": "col-aaaaaaaaaaaa",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "event_timeline": [{"outcome": "failure", "at": support, "run_id": "r1"}],
            }])
            (root / "config.json").write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            from backend import inbox_ingest as ingest

            inv = ingest.load_inventory(
                ingest.SourcePaths(
                    state_dir=root,
                    findings_path=root / "findings.json",
                    config_path=root / "config.json",
                ),
                now=_clock(),
            )
            tracker = next(i for i in inv.issues if i.identity.key == "OBS-23")
            collector = next(
                i for i in inv.issues if i.identity.key == "col-aaaaaaaaaaaa"
            )
            # Duplicate the tracker so adoption would fan out without unique_receipts.
            rec = global_inventory(Inventory(
                issues=[tracker, tracker, collector],
                now=_clock(),
            ))
            keys = [
                (r.survivor_key, r.disposition, frozenset(r.input_keys))
                for r in rec.merge_receipts
            ]
            self.assertEqual(len(keys), len(set(keys)), keys)
            adopted = [
                r for r in rec.merge_receipts
                if r.disposition == "adopted_collector" and r.survivor_key == "OBS-23"
            ]
            self.assertEqual(len(adopted), 1, adopted)
            # Without dedup the duplicated tracker would emit two identical receipts.
            self.assertGreaterEqual(len(rec.merge_receipts), 1)


class MovingClockSnapshot(unittest.TestCase):
    def test_t_and_t_plus_2s_identical_snapshot_and_cursors(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = _mid_range_corpus(root, n=40)
            t0 = _clock()
            t1 = t0 + timedelta(seconds=2)
            a = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json", now=t0, limit=10, format="full",
            )
            b = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json", now=t1, limit=10, format="full",
            )
            self.assertEqual(a["snapshot_id"], b["snapshot_id"])
            # Interchangeable cursors: walk A cursor on B clock and vice versa.
            cur = a.get("next_cursor") or a["paging"]["cursor"]
            self.assertTrue(cur)
            a2 = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json", now=t1, limit=10, format="full", cursor=cur,
            )
            b2 = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json", now=t0, limit=10, format="full", cursor=cur,
            )
            self.assertEqual([r["id"] for r in a2["rows"]], [r["id"] for r in b2["rows"]])
            # Mid-range age: closed wire last_seen + score stable across the 2s step.
            self.assertEqual(a["rows"][0]["last_seen"], b["rows"][0]["last_seen"])
            self.assertEqual(a["rows"][0]["score"], b["rows"][0]["score"])
            self.assertEqual(a["hero"]["score"], b["hero"]["score"])


class CompactContract(unittest.TestCase):
    def test_compact_under_3000_on_real_sized_corpus_full_walk(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = _mid_range_corpus(root, n=584)
            cfg = root / "config.json"
            # Full cursor walk in compact mode; every page < 3000 bytes; every id resolves.
            seen = []
            cursor = None
            pages = 0
            hero_id = None
            while True:
                page = unified_issues.build_inbox(
                    state_dir=root, findings_path=findings, config_path=cfg,
                    now=_clock(), limit=8, format="compact", cursor=cursor,
                )
                self.assertLess(page["bytes"], 3000, page.get("json", "")[:200])
                if page.get("hero") and hero_id is None:
                    hero_id = page["hero"]["id"]
                    seen.append(hero_id)
                    hit = unified_issues.build_inbox_evidence(
                        hero_id, state_dir=root, findings_path=findings,
                        config_path=cfg, now=_clock(),
                    )
                    self.assertEqual(hit["kind"], "inbox_evidence")
                rows = page.get("rows") or []
                more = page.get("more")
                if more is None:
                    more = page.get("paging", {}).get("has_more")
                self.assertTrue(rows or pages == 0 or not more)
                for row in rows:
                    seen.append(row["id"])
                    hit = unified_issues.build_inbox_evidence(
                        row["id"], state_dir=root, findings_path=findings,
                        config_path=cfg, now=_clock(),
                    )
                    self.assertEqual(hit["kind"], "inbox_evidence")
                pages += 1
                if not more:
                    break
                cursor = page.get("next_cursor") or page.get("paging", {}).get("cursor")
                self.assertTrue(cursor)
                self.assertLess(pages, 200)
            inventory = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=_clock(),
            )
            self.assertGreaterEqual(len(seen), 1)
            self.assertEqual(len(seen), len(set(seen)))
            self.assertEqual(len(seen), inventory["counts"]["rows"])

    def test_compact_clips_long_titles_on_wire(self):
        """Clipping is load-bearing: long source titles must not appear full-length."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            long = "Z" * 200
            write_tracker(root, "agent-plugins", "1", findings=[{
                "id": "CLIP-1",
                "status": "blocked",
                "headline": long,
                "event_timeline": [{
                    "outcome": "failure",
                    "at": _iso(_clock() - timedelta(hours=1)),
                    "run_id": "r-clip",
                }],
            }], written=_iso(_clock() - timedelta(hours=2)))
            write_findings(root, [{
                "finding_key": "col-clip",
                "owner_ref": "owner:agent-plugins",
                "status": "active",
                "kind": "failure",
                "headline": long,
                "impact_category": "functional_failure",
                "event_timeline": [{
                    "outcome": "failure",
                    "at": _iso(_clock() - timedelta(hours=1)),
                    "run_id": "r-clip2",
                }],
            }])
            (root / "config.json").write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=root / "findings.json",
                config_path=root / "config.json", now=_clock(),
                limit=5, format="compact",
            )
            body = page.get("structured") or page
            blob = page.get("json") or json.dumps(body)
            self.assertNotIn(long, blob)
            self.assertLess(page["bytes"], 3000)
            hero = body.get("hero") or {}
            if hero.get("title"):
                self.assertLessEqual(len(hero["title"]), 24)
            for row in body.get("rows") or []:
                if row.get("title"):
                    self.assertLessEqual(len(row["title"]), 24)


class SecretSentinelPrivacy(unittest.TestCase):
    def test_no_secret_sentinel_on_http_and_mcp(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = _mid_range_corpus(root, n=12)
            sentinel = "SENTINEL_SECRET_PATH_"
            # MCP tool path
            import server as mcp_server
            # Point paths via env for backend defaults used inside tool
            import os
            env_keys = ("BCL_STATE_DIR", "DEVOBS_FINDINGS_JSON", "OBSERVABILITY_CONFIG")
            previous = {k: os.environ.get(k) for k in env_keys}
            os.environ["BCL_STATE_DIR"] = str(root)
            os.environ["DEVOBS_FINDINGS_JSON"] = str(findings)
            os.environ["OBSERVABILITY_CONFIG"] = str(root / "config.json")
            try:
                result = mcp_server.observability_inbox(limit=8, format="compact")
                structured = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None) or {}
                blob = json.dumps(structured) + "".join(
                    getattr(c, "text", "") for c in (result.content or [])
                )
                self.assertNotIn(sentinel, blob)
                # Legacy inspect must not leak either
                inv = unified_issues.build_inbox(
                    state_dir=root, findings_path=findings,
                    config_path=root / "config.json", now=_clock(),
                )
                issue_id = inv["rows"][0]["id"]
                ev = mcp_server.observability_inspect_issue(
                    "agent-plugins", issue_id, inbox=True, limit=5,
                )
                ev_structured = getattr(ev, "structured_content", None) or getattr(ev, "structuredContent", None) or {}
                ev_blob = json.dumps(ev_structured)
                self.assertNotIn(sentinel, ev_blob)
                self.assertNotIn("/Users/nobody", ev_blob)
                # HTTP /api/inbox
                from viewer import serve
                httpd, url = serve("pr3-inbox-test", port=None, state_dir=root / "viewer-state")
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                try:
                    host, port = httpd.server_address
                    conn = HTTPConnection(host, port, timeout=5)
                    conn.request("GET", f"/api/inbox?format=compact&limit=8&project=agent-plugins")
                    resp = conn.getresponse()
                    body = resp.read().decode("utf-8")
                    self.assertEqual(resp.status, 200, body[:300])
                    self.assertNotIn(sentinel, body)
                    self.assertLess(len(body.encode("utf-8")), 3000)
                    # Legacy issues route still exists and must not leak via error text
                    conn.request("GET", "/api/issues?project=agent-plugins&limit=5")
                    resp2 = conn.getresponse()
                    body2 = resp2.read().decode("utf-8")
                    self.assertNotIn(sentinel, body2)
                finally:
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value


class LegacyInspectArgs(unittest.TestCase):
    def test_no_identifier_spelling_dispatch(self):
        """col-/sto-/colon/id- ids alone must not switch inspect to inbox mode."""
        import server as mcp_server
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = _mid_range_corpus(root, n=3)
            import os
            env_keys = ("BCL_STATE_DIR", "DEVOBS_FINDINGS_JSON", "OBSERVABILITY_CONFIG")
            previous = {k: os.environ.get(k) for k in env_keys}
            os.environ["BCL_STATE_DIR"] = str(root)
            os.environ["DEVOBS_FINDINGS_JSON"] = str(findings)
            os.environ["OBSERVABILITY_CONFIG"] = str(root / "config.json")
            try:
                page = unified_issues.build_inbox(
                    state_dir=root, findings_path=findings,
                    config_path=root / "config.json", now=_clock(),
                    limit=5, format="full",
                )
                opaque = page["hero"]["id"]
                self.assertTrue(opaque.startswith("id-"), opaque)
                # inbox=False must stay on the legacy invoke path even for id-/col- tokens.
                for token in (opaque, "col-000000000000", "sto-deadbeef", "proj:key"):
                    result = mcp_server.observability_inspect_issue(
                        "agent-plugins", token, inbox=False, limit=5,
                    )
                    structured = (
                        getattr(result, "structured_content", None)
                        or getattr(result, "structuredContent", None)
                        or {}
                    )
                    self.assertNotEqual(
                        structured.get("kind"), "inbox_evidence", token,
                    )
                    self.assertNotIn("snapshot_id", structured)
                # Control: inbox=True with the opaque id does use inbox evidence.
                ok = mcp_server.observability_inspect_issue(
                    "agent-plugins", opaque, inbox=True, limit=5,
                )
                ok_structured = (
                    getattr(ok, "structured_content", None)
                    or getattr(ok, "structuredContent", None)
                    or {}
                )
                self.assertEqual(ok_structured.get("kind"), "inbox_evidence")
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value


class RedactionAllowlist(unittest.TestCase):
    def test_public_rows_use_finding_text_redact(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = _mid_range_corpus(root, n=5)
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json", now=_clock(), limit=5, format="full",
            )
            blob = json.dumps(page["rows"])
            self.assertNotIn("/Users/nobody", blob)
            self.assertNotIn("SENTINEL_SECRET_PATH_", blob)


class ScopeDigestInCursor(unittest.TestCase):
    def test_cursor_carries_scope_digest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = _mid_range_corpus(root, n=30)
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json", now=_clock(), limit=5, format="full",
            )
            cur = page.get("next_cursor") or page["paging"]["cursor"]
            # Wrong digest → snapshot_changed
            bad = snap.encode_cursor(
                snapshot_id=page["snapshot_id"],
                scope_digest_value="deadbeef",
                offset=5,
            )
            with self.assertRaises(ValueError) as ctx:
                unified_issues.build_inbox(
                    state_dir=root, findings_path=findings,
                    config_path=root / "config.json", now=_clock(),
                    limit=5, format="full", cursor=bad,
                )
            self.assertIn("snapshot_changed", str(ctx.exception))
            # Matching cursor advances
            nxt = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json", now=_clock(),
                limit=5, format="full", cursor=cur,
            )
            self.assertNotEqual([r["id"] for r in page["rows"]], [r["id"] for r in nxt["rows"]])


def _live_shaped_corpus(root: Path, n: int = 584) -> Path:
    """Real-sized corpus shaped like Mini: mostly stale/unknown F, sparse functional I.

    Cutoffs Critical≥25 / High≥20 / Medium≥15 discriminate on this mix
    (Critical≈1%, High≈2%, Medium≈12%, rest Low). Fixture pins band counts.
    """
    now = _clock()
    stale = _iso(now - timedelta(hours=30))  # F=stale 0.55
    delayed = _iso(now - timedelta(hours=8))  # F=delayed 0.8
    first = _iso(now - timedelta(days=10))
    findings = []
    for i in range(n):
        # ~1% high-recurrence functional stale → Critical band
        # ~2% moderate → High; ~12% → Medium; rest Low / unknown F
        if i < 7:
            impact = "functional_failure"
            timeline = [
                {"outcome": "failure", "at": stale, "run_id": f"run-{i}-{k}"}
                for k in range(8)  # R → 1.0
            ]
            status = "active"
        elif i < 17:
            impact = "functional_failure"
            timeline = [
                {"outcome": "failure", "at": stale, "run_id": f"run-{i}-{k}"}
                for k in range(3)
            ]
            status = "active"
        elif i < 85:
            impact = "functional_failure"
            timeline = [{"outcome": "failure", "at": stale, "run_id": f"run-{i}"}]
            status = "active"
        elif i < 345:
            impact = "unknown_impact"
            timeline = [{"outcome": "failure", "at": stale, "run_id": f"run-{i}"}]
            status = "active"
        else:
            impact = "unknown_impact"
            timeline = []  # no dated support → F unknown
            status = "active"
        findings.append({
            "finding_key": f"col-{i:012x}",
            "owner_ref": "owner:agent-plugins",
            "status": status,
            "kind": "failure",
            "impact_category": impact,
            "headline": f"issue-{i}",
            "event_timeline": timeline,
            "first_seen_at": first,
            **({"last_seen": delayed} if i == 100 else {}),
        })
    cfg = root / "config.json"
    cfg.write_text(json.dumps({
        "projects": {"agent-plugins": {"label": "Agent Plugins", "owners": ["owner:agent-plugins"]}},
    }))
    path = write_findings(root, findings)
    write_tracker(root, "agent-plugins", "200", findings=[{
        "id": "ANCHOR-1", "status": "untested", "first_seen": {"at": first},
    }], written=stale)
    return path


class ScoreBandCalibration(unittest.TestCase):
    """Assert band discrimination through production build_inbox only (not helpers)."""

    def test_golden_score_is_critical_through_build_inbox(self):
        """Golden 79 lands Critical under Critical≥25 / High≥20 / Medium≥15."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(
                root, "agent-plugins", "1",
                findings=[{"id": "pad", "status": "untested"}],
                written=_iso(_clock()),
            )
            timeline = [{
                "outcome": "pass",
                "at": _iso(_clock() - timedelta(days=20)),
                "run_id": "pass-1",
                "workflow_id": "wf",
                "step_id": "s1",
            }]
            for i in range(7):
                timeline.append({
                    "outcome": "failure",
                    "at": _iso(_clock() - timedelta(hours=1, minutes=i)),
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
                "first_seen_at": _iso(_clock() - timedelta(days=10)),
                "failure_attempt_times_complete": True,
                "affected_scopes": ["h1", "h2", "h3", "h4"],
                "event_timeline": timeline,
            }])
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}},
            }))
            payload = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg, now=_clock(),
            )
            row = next(r for r in payload["rows"] if r["id"] == "col-golden79")
            self.assertEqual(row["score"], 79, row)
            self.assertEqual(row["band"], "Critical", row)

    def test_real_sized_corpus_band_counts_and_score_identity(self):
        """Band counts + snapshot/public identity via build_inbox (production entry)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = _live_shaped_corpus(root, n=584)
            payload = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json", now=_clock(),
            )
            rows = payload["rows"]
            # 584 collectors + 1 anchor tracker finding
            self.assertEqual(len(rows), 585)
            from collections import Counter
            bands = Counter(r["band"] for r in rows)
            # Discrimination across Critical≥25 / High≥20 / Medium≥15 / Low.
            self.assertGreaterEqual(len([b for b, n in bands.items() if n > 0]), 3, bands)
            self.assertGreater(bands.get("Critical", 0), 0, bands)
            self.assertGreater(bands.get("Low", 0), 0, bands)
            # Pinned counts for this deterministic fixture.
            self.assertEqual(bands.get("Critical"), 7, bands)
            self.assertEqual(bands.get("High"), 10, bands)
            self.assertEqual(bands.get("Medium"), 68, bands)
            self.assertEqual(bands.get("Low"), 500, bands)
            # Snapshot path: format=full pages carry the same band/score as inventory.
            # Public wire uses scoped opaque ids; inventory audit rows keep bare keys.
            from backend.inbox_public import scoped_public_id, validate_inbox_snapshot, wire_snapshot
            by_scoped = {
                scoped_public_id(r, limit=48): inv_row
                for r, inv_row in zip(payload["_ranked"], rows)
            }
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=findings,
                config_path=root / "config.json", now=_clock(),
                limit=50, format="full",
            )
            self.assertEqual(page["snapshot_id"], payload["snapshot_id"])
            validate_inbox_snapshot(wire_snapshot(page))
            for item in page["rows"]:
                src = by_scoped[item["id"]]
                self.assertEqual(item["band"], src["band"], item)
                self.assertEqual(item["score"], src["score"], item)
            if page.get("hero"):
                src = by_scoped[page["hero"]["id"]]
                self.assertEqual(page["hero"]["band"], src["band"])
                self.assertEqual(page["hero"]["score"], src["score"])
                self.assertEqual(page["band"], page["hero"]["band"])


class ContractSchemaRealCorpus(unittest.TestCase):
    def test_real_sized_full_and_compact_validate_against_3a(self):
        from backend.inbox_public import validate_inbox_snapshot, wire_snapshot
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = _live_shaped_corpus(root, n=584)
            cfg = root / "config.json"
            page = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg,
                now=_clock(), limit=40, format="full",
            )
            snap = validate_inbox_snapshot(wire_snapshot(page))
            self.assertEqual(snap.schema_version, "inbox-snapshot/v1")
            self.assertEqual(snap.kind, "inbox_page")
            self.assertEqual(snap.format, "full")
            compact = unified_issues.build_inbox(
                state_dir=root, findings_path=findings, config_path=cfg,
                now=_clock(), limit=8, format="compact",
            )
            self.assertLess(compact["bytes"], 3000)
            csnap = validate_inbox_snapshot(wire_snapshot(compact))
            self.assertEqual(csnap.format, "compact")


if __name__ == "__main__":
    unittest.main()
