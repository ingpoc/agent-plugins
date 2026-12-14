"""Launch-agent mode must not block on, or erase, foreground-only evidence."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"runtime"))
from collector.cli import collect, configured_specs
from collector.sources import known_sources


class CollectorBackground(unittest.TestCase):
    def test_background_never_discovers_worktrees(self):
        with tempfile.TemporaryDirectory() as d, patch("collector.sources.covered_project_dirs",
                                                       side_effect=AssertionError("protected traversal")):
            self.assertEqual(known_sources(d, include_project_dirs=False), [])
            self.assertEqual(configured_specs({"collector":{"sources":[{"type":"project_dir","path":"/protected"}]}},
                                              include_known=False,background=True),[])

    def test_background_keeps_foreground_only_rows(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,{"BCL_STATE_DIR":d}):
            out=Path(d)
            prior={"finding_key":"manual-1","kind":"failure","status":"active","failed_attempt_count":1,
                   "latest_evidence":{"project":"audit"}}
            (out/"findings.json").write_text(json.dumps({"findings":[prior]}))
            collect([],out,deferred_projects={"audit"})
            result=json.loads((out/"findings.json").read_text())
            self.assertEqual(result["findings"],[{**prior,"manual_refresh_required":True,"rank":1}])
            self.assertEqual(result["coverage_details"]["audit:project checkout (manual scan)"]["status"],"deferred")
            self.assertEqual(result["coverage_details"]["developer-observability:storage (manual scan)"]["status"],"deferred")
