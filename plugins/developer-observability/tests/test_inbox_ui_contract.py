"""PR 4 Inbox UI contract: routes, state words, band display, F5 lint, public page.

Every check must fail on the pre-redesign UI and pass on this branch tip.
Production path only: build_inbox / build_inbox_evidence / validate_inbox_snapshot.
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend.inbox_public import validate_inbox_snapshot, wire_snapshot  # noqa: E402
from backend.unified_issues import build_inbox, build_inbox_evidence  # noqa: E402
from inbox_prod_helpers import write_findings, write_tracker  # noqa: E402

ALLOWED_STATES = {
    "Active",
    "Needs recheck",
    "Needs decision",
    "Verifying",
    "Resolved",
    "New",
    "Regressed",
}
LEGACY_FORBIDDEN = {
    "Blocked",
    "Untested",
    "In progress",
    "Parked",
    "Failed again",
    "Fixed",
    "Worked on",
    "Inconclusive",
}

FIXTURE = ROOT / "tests" / "fixtures" / "inbox" / "snapshot_public_v1.json"


class LegacyRoutesGone(unittest.TestCase):
    def test_app_js_uses_inbox_not_issues(self):
        text = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"/api/issues")
        self.assertNotRegex(text, r"observability_issues")
        self.assertIn("/api/inbox", text)
        self.assertIn("/api/inbox/evidence", text)
        self.assertIn("observability_inbox", text)

    def test_round_view_js_deleted(self):
        self.assertFalse((ROOT / "ui" / "round-view.js").exists())


class StateWordVocabulary(unittest.TestCase):
    def test_ui_sources_use_redesign_states_only(self):
        sources = [ROOT / "ui" / "app.js", ROOT / "ui" / "template.html"]
        found_allowed: set[str] = set()
        for path in sources:
            text = path.read_text(encoding="utf-8")
            for word in LEGACY_FORBIDDEN:
                self.assertIsNone(
                    re.search(rf"\b{re.escape(word)}\b", text),
                    f"legacy state word {word!r} in {path.name}",
                )
            for word in ALLOWED_STATES:
                if word in text:
                    found_allowed.add(word)
        self.assertEqual(found_allowed, ALLOWED_STATES)


class BandFromSnapshot(unittest.TestCase):
    def test_ui_reads_band_never_recomputes_cutoffs(self):
        text = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
        # Must display snapshot band; must not encode Critical≥25 arithmetic locally.
        self.assertIn("row.band", text)
        self.assertIn("hero.band", text)
        self.assertNotRegex(text, r">=\s*25|Critical\s*>=|score\s*>=\s*25")
        self.assertNotRegex(text, r"band\s*=\s*.*score\s*>=|sevOf\s*\(")

    def test_ui_never_re_ranks_snapshot_order(self):
        text = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertIn("heroFromSnapshot", text)
        self.assertIn("listFromSnapshot", text)
        self.assertNotRegex(text, r"function ranked\s*\(")
        self.assertNotRegex(text, r"function heroOf\s*\(")
        # No score-based sort for priority/inbox ranking.
        self.assertNotRegex(text, r"y\.score\s*-\s*x\.score|x\.score\s*-\s*y\.score")
        self.assertNotRegex(text, r"x\.rank\s*-\s*y\.rank")

    def test_public_page_preserves_fixture_band(self):
        page = json.loads(FIXTURE.read_text(encoding="utf-8"))
        validate_inbox_snapshot(page)
        self.assertEqual(page["band"], "Critical")
        self.assertEqual(page["hero"]["band"], "Critical")
        self.assertEqual(page["hero"]["score"], 84)

    def test_live_build_inbox_full_page_shape(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(
                root,
                "agent-plugins",
                "1",
                findings=[{"id": "pad", "status": "untested"}],
                written="2026-12-10T00:00:00Z",
            )
            findings = write_findings(
                root,
                [
                    {
                        "finding_key": "col-ui-band",
                        "owner_ref": "owner:agent-plugins",
                        "status": "active",
                        "kind": "failure",
                        "impact_category": "release_blocker",
                        "first_seen_at": "2026-12-01T00:00:00Z",
                        "failure_attempt_times_complete": True,
                        "affected_scopes": ["h1", "h2", "h3", "h4"],
                        "event_timeline": [
                            {
                                "outcome": "failure",
                                "at": "2026-12-12T12:00:00Z",
                                "run_id": f"run-{i}",
                                "workflow_id": "wf",
                                "step_id": "s1",
                            }
                            for i in range(7)
                        ],
                    }
                ],
            )
            cfg = root / "config.json"
            cfg.write_text(
                json.dumps({"projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}}})
            )
            page = build_inbox(
                state_dir=root,
                findings_path=findings,
                config_path=cfg,
                format="full",
                limit=20,
            )
            validate_inbox_snapshot(wire_snapshot(page))
            self.assertEqual(page["kind"], "inbox_page")
            self.assertEqual(page["format"], "full")
            self.assertEqual(page["schema_version"], "inbox-snapshot/v1")
            self.assertIn(page["band"], {"Critical", "High", "Medium", "Low"})
            if page["hero"]:
                self.assertEqual(page["hero"]["band"], page["band"])


class PublicFacade(unittest.TestCase):
    def test_evidence_for_live_row(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(
                root,
                "agent-plugins",
                "1",
                findings=[{"id": "pad", "status": "untested"}],
                written="2026-12-10T00:00:00Z",
            )
            findings = write_findings(
                root,
                [
                    {
                        "finding_key": "col-ui-ev",
                        "owner_ref": "owner:agent-plugins",
                        "status": "active",
                        "kind": "failure",
                        "impact_category": "release_blocker",
                        "first_seen_at": "2026-12-01T00:00:00Z",
                        "failure_attempt_times_complete": True,
                        "affected_scopes": ["h1"],
                        "event_timeline": [
                            {
                                "outcome": "failure",
                                "at": "2026-12-12T12:00:00Z",
                                "run_id": "run-1",
                                "workflow_id": "wf",
                                "step_id": "s1",
                            }
                        ],
                    }
                ],
            )
            cfg = root / "config.json"
            cfg.write_text(
                json.dumps({"projects": {"agent-plugins": {"owners": ["owner:agent-plugins"]}}})
            )
            page = build_inbox(
                state_dir=root,
                findings_path=findings,
                config_path=cfg,
                format="full",
                limit=20,
            )
            issue_id = page["hero"]["id"] if page.get("hero") else page["rows"][0]["id"]
            ev = build_inbox_evidence(
                issue_id,
                state_dir=root,
                findings_path=findings,
                config_path=cfg,
            )
            self.assertEqual(ev["kind"], "inbox_evidence")
            # Evidence may return the bare key; lookup must succeed with the snapshot public id.
            self.assertTrue(
                ev["id"] == issue_id or issue_id.endswith(":" + ev["id"]) or ev["id"] in issue_id,
                (ev["id"], issue_id),
            )
            self.assertEqual(ev["snapshot_id"], page["snapshot_id"])
            self.assertIn("events", ev)

    def test_evidence_missing_raises(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tracker(
                root,
                "agent-plugins",
                "1",
                findings=[{"id": "pad", "status": "untested"}],
                written="2026-12-10T00:00:00Z",
            )
            findings = write_findings(root, [])
            with self.assertRaises(ValueError):
                build_inbox_evidence(
                    "no-such-issue",
                    state_dir=root,
                    findings_path=findings,
                )


class BoundaryLintF5(unittest.TestCase):
    def test_lint_rejects_internal_authority_without_entry(self):
        spec = importlib.util.spec_from_file_location(
            "check_inbox_boundaries",
            REPO / "scripts" / "check_inbox_boundaries.py",
        )
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "test_inbox_ui_bypass.py"
            path.write_text(
                "from backend import inbox_authority as authority\n"
                "def test_bad():\n"
                "    authority.select_authoritative([], issue_id='X', project='p')\n",
                encoding="utf-8",
            )
            errors = mod.check_file(path)
            joined = "\n".join(errors)
            self.assertIn("select_authoritative", joined)
            self.assertTrue(
                any("missing production entry" in e or "forbidden call" in e for e in errors),
                errors,
            )

    def test_lint_accepts_pr1_suite(self):
        spec = importlib.util.spec_from_file_location(
            "check_inbox_boundaries",
            REPO / "scripts" / "check_inbox_boundaries.py",
        )
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        errors = mod.check_file(ROOT / "tests" / "test_inbox_rebuild_pr1.py")
        self.assertEqual(errors, [])


class HandoffUrlContract(unittest.TestCase):
    def test_url_writer_keys(self):
        text = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
        for key in ("view=", "issue=", "f=", "p=", "d=", "since=1", "sort=", "bcl=1", "y=", "snapshot="):
            self.assertIn(key, text)
        self.assertNotIn("project=", text.split("function urlOf")[1].split("function syncUrl")[0])
        self.assertNotIn('"pr"', text.split("function urlOf")[1].split("function syncUrl")[0])
        self.assertNotIn("drawer", text.split("function urlOf")[1].split("function syncUrl")[0])


class NoiseAndRailContract(unittest.TestCase):
    def test_ui_hides_placeholder_cause_and_iso(self):
        text = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function causeText", text)
        self.assertIn("function relativeTime", text)
        self.assertIn("function renderRail", text)
        self.assertIn("with-rail", text)
        # No default placeholder glyph row assembly.
        self.assertNotIn("${sig} · ${check} · ×${n} · ${diff}", text)
        self.assertIn("isPlaceholder", text)

    def test_fixture_rail_present_and_distinct_from_hero_strip(self):
        page = json.loads(FIXTURE.read_text(encoding="utf-8"))
        validate_inbox_snapshot(page)
        rail = page["rail"]
        self.assertTrue(rail["bands"] or rail["failing_checks"] or rail["oldest_open"] or rail["coverage_gaps"])
        hero_metrics = {
            ("new", page["counts"]["new"]["value"]),
            ("regressions", page["counts"]["regressions"]["value"]),
            ("needs_decision", page["counts"]["needs_decision"]["value"]),
        }
        # Rail metrics are band/check/oldest/coverage — not hero-strip keys.
        for band in rail["bands"]:
            self.assertNotIn(band["band"].lower(), {"new", "regressions", "needs_decision"})
        self.assertTrue(hero_metrics)  # hero strip still present

    def test_template_no_1200_cap_has_rail(self):
        css = (ROOT / "ui" / "template.html").read_text(encoding="utf-8")
        self.assertNotIn("max-width:1200px", css)
        self.assertIn(".do-rail", css)
        self.assertIn("with-rail", css)


if __name__ == "__main__":
    unittest.main()
