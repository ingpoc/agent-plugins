"""Exercise the collector, canonical Inbox and evidence endpoints together."""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from inbox_prod_helpers import ROOT
import sys
sys.path.insert(0, str(ROOT / "runtime"))

from backend.observability_api import ObservabilityAPI
from backend.unified_issues import build_inbox, build_inbox_evidence
from collector.cli import collect
from collector.close_lessons import close


class CollectorInboxLifecycleTests(unittest.TestCase):
    def test_fail_close_pass_and_regress(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report, config, out = root / "junit.xml", root / "config.json", root / "out"
            config.write_text(json.dumps({"projects": {"audit": {"owners": ["owner:audit"]}}}))
            paths = dict(state_dir=root, findings_path=out / "findings.json", config_path=config)
            base = int(time.time()) - 10
            options = dict(now=datetime.fromtimestamp(base + 9, timezone.utc), **paths)

            def record(run, seconds, tag):
                report.write_text(f'<testsuite run_id="{run}"><testcase classname="Export" '
                                  f'name="test_empty">{tag}</testcase></testsuite>')
                os.utime(report, (base + seconds, base + seconds))
                collect([{"type": "junit", "path": str(report), "project": "audit"}],
                        out, now=base + seconds + 1)
                return build_inbox(format="compact", **options)

            fail = '<failure message="Synthetic export check failed"/>'
            with patch.dict(os.environ, {"BCL_STATE_DIR": str(root)}):
                first = record("run-one", 1, fail)
                issue = first["hero"]["id"]
                args = dict(issue_id=issue, project="audit", **options)
                self.assertEqual(first["hero"]["state"], "Active")
                self.assertEqual(build_inbox_evidence(snapshot_id=first["snapshot_id"], **args)["events"][0]["outcome"],
                                 "failed")
                with self.assertRaisesRegex(ValueError, "snapshot_changed"):
                    build_inbox_evidence(snapshot_id="inbox-stale", **args)

                close(out, issue.split(":", 1)[1], "Synthetic closure without acceptance evidence")
                closed = build_inbox(format="compact", **options)
                self.assertEqual(closed["hero"]["state"], "Needs recheck")

                skipped = record("run-two", 2, '<skipped/>')
                self.assertIsNotNone(skipped["hero"])
                self.assertFalse(any(e["outcome"] == "passed" for e in build_inbox_evidence(**args)["events"]))

                passed = record("run-three", 3, "")
                self.assertIsNone(passed["hero"])
                recovery = build_inbox_evidence(snapshot_id=passed["snapshot_id"], **args)
                self.assertEqual(recovery["state"], "Recovered")
                self.assertIn("verified recovery", recovery["verification"])
                self.assertIn("test run", recovery["summary"])
                self.assertEqual({ev["outcome"] for ev in recovery["events"]}, {"failed", "passed"})
                history = build_inbox(format="compact", view="recovered", **options)
                self.assertEqual(history["hero"]["id"], issue)
                self.assertEqual(history["snapshot_id"], passed["snapshot_id"])
                self.assertTrue(history["coverage"]["last_collection_at"])

                replay = record("run-one", 4, fail)
                self.assertIsNone(replay["hero"], "a replayed report is not a new failure")

                regressed = record("run-four", 5, fail)
                self.assertEqual(regressed["hero"]["id"], issue)
                self.assertEqual(regressed["hero"]["flag"], "Regressed")
                self.assertEqual(regressed["hero"]["state"], "Active")
                self.assertIsNone(build_inbox(format="compact", view="recovered", **options)["hero"])

    def test_dependency_check_recovers_only_after_an_independent_pass_for_the_same_checkout_and_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, other, config, out = (root / name for name in ("api-tests.jsonl", "elsewhere/api-tests.jsonl", "config.json", "out"))
            other.parent.mkdir()
            config.write_text(json.dumps({"projects": {"likeminded": {"owners": ["owner:likeminded"]}}}))
            start = int(time.time()) - 60
            opts = dict(now=datetime.fromtimestamp(start + 30, timezone.utc), state_dir=root,
                        findings_path=out / "findings.json", config_path=config, project="likeminded")
            specs = [{"type": "jsonl", "path": str(path), "project": "likeminded"} for path in [source, other]]

            def record(second, run, status="ok", scope="1" * 64, path=source):
                row = {"event": "dependency_check", "step": "api_test_dependencies", "session_id": run,
                       "ts": datetime.fromtimestamp(start + second, timezone.utc).isoformat(),
                       "status": status, "check_scope": scope}
                if status == "failed":
                    row.update(error_type="node_dependency_missing", message="Missing Node dependency: google-auth-library")
                with path.open("a") as stream:
                    stream.write(json.dumps(row) + "\n")

            def inbox(view="open"):
                collect(specs, out, now=start + 30, prune_expired=False)
                return build_inbox(format="compact", view=view, **opts)

            with patch.dict(os.environ, {"BCL_STATE_DIR": str(root)}):
                record(1, "earlier-pass")
                record(2, "first-failure", "failed")
                record(3, "wrong-checkout", scope="2" * 64)
                record(4, "wrong-source", path=other)
                record(5, "first-failure")
                record(6, "missing-scope", scope="")
                open_issue = inbox()["hero"]
                self.assertEqual(open_issue["state"], "Active")
                self.assertEqual(open_issue["title"], "API test dependencies")
                record(7, "correct-rerun")
                self.assertIsNone(inbox()["hero"])
                self.assertEqual(inbox("recovered")["hero"]["id"], open_issue["id"])
                detail = build_inbox_evidence(issue_id=open_issue["id"], **opts)
                self.assertEqual(detail["state"], "Recovered")
                self.assertEqual({e["outcome"] for e in detail["events"]}, {"failed", "passed"})
                self.assertNotIn("1" * 64, json.dumps(detail))
                record(8, "later-failure", "failed")
                reopened = inbox()["hero"]
                self.assertEqual(reopened["id"], open_issue["id"])
                self.assertEqual(reopened["state"], "Active")
                self.assertEqual(reopened["flag"], "Regressed")
                source.unlink()
                record(9, None, "failed")
                record(10, "unrelated-pass")
                self.assertEqual(inbox()["hero"]["state"], "Active")

    def test_on_demand_source_is_idle_only_when_read_and_old_rows_do_not_headline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, tests, missing, continuous, config, out = [root / name for name in (
                "api.jsonl", "api-tests.jsonl", "missing.jsonl", "continuous.jsonl", "config.json", "out")]
            config.write_text(json.dumps({"projects": {"likeminded": {"owners": ["owner:likeminded"]}}}))
            now = int(time.time())
            opts = dict(now=datetime.fromtimestamp(now, timezone.utc), state_dir=root,
                        findings_path=out / "findings.json", config_path=config, project="likeminded")
            base = {"event": "dependency_check", "step": "api_test_dependencies",
                    "error_type": "node_dependency_missing", "status": "failed",
                    "message": "Missing Node dependency: google-auth-library", "session_id": "preflight"}

            def write(path, offset, payload):
                row = {**payload, "ts": datetime.fromtimestamp(now - offset, timezone.utc).isoformat()}
                path.write_text(json.dumps(row) + "\n")

            specs = [{"type": "jsonl", "path": str(path), "project": "likeminded", "on_demand": idle}
                     for path, idle in [(old, True), (tests, True), (missing, True), (continuous, False)]]
            write(old, 20 * 86400, base)
            write(continuous, 2 * 86400, {"event": "heartbeat", "status": "ok"})
            write(tests, 30, {"event": "routine_test", "status": "ok"})
            with patch.dict(os.environ, {"BCL_STATE_DIR": str(root)}):
                collect(specs, out, now=now, prune_expired=False)
                inbox = build_inbox(format="full", limit=10, **opts)
                coverage = {r["source"].partition(":")[2]: r for r in inbox["coverage"]["sources"]}
                self.assertEqual(coverage["api.jsonl"]["status"], "healthy_idle")
                self.assertTrue(coverage["api.jsonl"]["checked_at"])
                self.assertEqual(coverage["missing.jsonl"]["status"], "missing")
                self.assertEqual(coverage["continuous.jsonl"]["status"], "stale")
                self.assertEqual(coverage["api-tests.jsonl"]["status"], "collected")
                self.assertIsNone(inbox["hero"], "fresh tests do not make an old API finding current")
                self.assertIn("API test dependencies", [r["title"] for r in inbox["rows"]])
                write(tests, 1, {**base, "check_scope": "1" * 64})
                collect(specs, out, now=now, prune_expired=False)
                for mode in ("full", "compact"):
                    page = build_inbox(format=mode, limit=10, **opts)
                    card = page["hero"]
                    self.assertIn("google-auth-library", card["cause"])
                    self.assertIn("npm run test:api:observed", card["next_action"])
                    self.assertEqual(card["primary_action"], "Inspect")

                    if mode == "compact":
                        self.assertIn("google-auth-library", page["text"])
                        self.assertIn("npm run test:api:observed", page["text"])
                api = ObservabilityAPI(out, {"likeminded": {"owners": ["owner:likeminded"]}}, None)
                result = api.diagnose("likeminded", include_coverage=True)
                self.assertIn("missing.jsonl", result["coverage"])
                self.assertNotIn("api.jsonl", result["coverage"])
                self.assertEqual(result["coverage_details"]["likeminded:api.jsonl"]["status"], "healthy_idle")
                collect(specs[:2], out, now=now, prune_expired=False)
                result = api.diagnose("likeminded", include_coverage=True)
                self.assertEqual(result["coverage"], "ok 2/2 sources")
                self.assertEqual(result["coverage_gaps"], [])
