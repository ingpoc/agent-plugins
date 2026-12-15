"""Unreadable and non-regular artifacts must not strand a production snapshot."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))

from collector import cli, sources  # noqa: E402


class CollectorSourceIsolationTests(unittest.TestCase):
    def test_missing_log_and_fifo_do_not_block_healthy_project_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "01-dangling.log").symlink_to(project / "missing-target")
            os.mkfifo(project / "02-blocking.log")
            os.mkfifo(project / "03-blocking.xml")
            (project / "04-healthy.log").write_text(
                "[2026-12-14T00:00:00Z] phase=observability status=error: local check failed\n"
            )
            with patch.object(cli.bcl_events, "iter_events", return_value=iter(())):
                out = root / "snapshot"
                result = cli.collect([{"type": "project_dir", "path": project}], out, now=1797206460)
            document = json.loads((out / "findings.json").read_text())
            coverage = document["coverage_details"]
            self.assertGreaterEqual(result["events"], 1)
            self.assertEqual(coverage["project:01-dangling.log"]["status"], "missing")
            self.assertEqual(coverage["project:02-blocking.log"]["status"], "io_error")
            self.assertEqual(coverage["project:03-blocking.xml"]["status"], "io_error")
            self.assertEqual(coverage["project:04-healthy.log"]["status"], "collected")
            self.assertTrue(coverage["project:04-healthy.log"]["last_event_at"])

    def test_explicit_source_rotation_is_classified_as_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app.log"
            path.write_text("content is irrelevant")
            stats = {}
            with patch.dict(sources.ADAPTERS, {"textlog": self._vanishes}):
                events = list(sources.iter_spec({
                    "type": "textlog", "path": path, "project": "sample",
                }, stats))
            self.assertEqual(events, [])
            self.assertTrue(stats["sample:app.log"]["missing"])
            self.assertEqual(stats["sample:app.log"]["io_errors"], 1)

    @staticmethod
    def _vanishes(*args):
        raise FileNotFoundError("rotated immediately after metadata read")
