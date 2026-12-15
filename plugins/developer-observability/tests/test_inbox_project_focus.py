"""Project scope and actionable evidence on the same paths used by HTTP and MCP."""
from datetime import datetime, timezone
import json
import sys
import unittest

from inbox_prod_helpers import ROOT, production_state

sys.path.insert(0, str(ROOT / "runtime"))
from backend.unified_issues import build_inbox, build_inbox_evidence

NOW = datetime(2026, 12, 15, 4, 10, tzinfo=timezone.utc)
OLD = "2026-12-13T04:00:00Z"
FRESH = "2026-12-15T04:04:00Z"
READ = "2026-12-15T04:09:00Z"


def finding(project, key, at):
    return {
        "finding_key": key, "owner_ref": f"owner:{project}", "status": "active",
        "kind": "failure", "impact_category": "functional_failure",
        "headline": key, "first_seen_at": at,
        "event_timeline": [{"outcome": "failure", "at": at, "run_id": "run-1"}],
    }


class ProjectFocusTests(unittest.TestCase):
    def test_scope_excludes_unrelated_metrics_and_preserves_old_evidence(self):
        # Equal age across job sources doesn't make one project's event another's.
        sources = {
            "likeminded:api.jsonl": {"last_event_at": OLD, "read": True,
                                      "read_in_collect": True, "collector_heartbeat_at": READ},
            "another:ci": {"last_event_at": FRESH, "read": True,
                            "read_in_collect": True, "collector_heartbeat_at": READ},
            "bcl_events": {"last_event_at": FRESH, "read": True},
        }
        findings = [finding("likeminded", "col-old-alpha", OLD),
                    finding("likeminded", "col-old-beta", OLD),
                    finding("another", "col-current", FRESH)]
        # A tracker in one project may mention another project's collector key.
        # That must not move the other project's evidence or alter its counts.
        trackers = [{"project": "likeminded", "name": "linked", "written": OLD,
                     "findings": [{"id": "TRACK-LINK", "status": "verified_fixed",
                                   "details": {"finding_key": "col-current"}}]}]
        with production_state(findings, trackers, {"coverage_details": sources}) as (root, path):
            config = root / "projects.json"
            config.write_text(json.dumps({"projects": {
                p: {"owners": [f"owner:{p}"]} for p in ("likeminded", "another", "not-watched")
            }}))
            params = dict(state_dir=root, findings_path=path, config_path=config, now=NOW, limit=1)
            for fmt in ("full", "compact"):
                with self.subTest(fmt=fmt):
                    own = build_inbox(project="likeminded", format=fmt, **params)
                    self.assertIsNone(own["hero"])
                    self.assertEqual(own["rows"][0]["rank"], 1)
                    self.assertEqual(own["counts"]["new"]["value"], 0)
                    if fmt == "full":
                        self.assertIn("another", own["projects"], "deep-linked selector needs project names")
                    self.assertEqual(own["timeline"][-1]["count"], 0)
                    self.assertEqual([s["source"] for s in own["coverage"]["sources"]], ["likeminded:api.jsonl"])
                    source = own["coverage"]["sources"][0]
                    self.assertEqual(source["status"], "stale")
                    self.assertEqual(source["last_event_at"], "2026-12-13T04:00:00.000000Z")
                    self.assertEqual(source["checked_at"], "2026-12-15T04:09:00.000000Z")
                    more = build_inbox(project="likeminded", format=fmt, cursor=own["paging"]["cursor"], **params)
                    self.assertEqual(more["rows"][0]["rank"], 2)
                    self.assertNotEqual(more["rows"][0]["id"], own["rows"][0]["id"])
                    other = build_inbox(project="another", format=fmt, **params)
                    self.assertEqual(other["hero"]["id"], "another:col-current")
                    self.assertEqual(other["counts"]["new"]["value"], 1)
                    self.assertEqual(other["timeline"][-1]["count"], 1)
                    self.assertEqual([s["source"] for s in other["coverage"]["sources"]], ["another:ci"])
                    empty = build_inbox(project="not-watched", format=fmt, **params)
                    self.assertEqual(empty["coverage"]["sources"], [])
                    self.assertIsNone(empty["hero"])
                    ev = build_inbox_evidence(project="likeminded", issue_id=own["rows"][0]["id"],
                                              snapshot_id=own["snapshot_id"], **params)
                    self.assertIn("No failing check is named", ev["next_step"])
