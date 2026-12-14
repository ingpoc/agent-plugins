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
