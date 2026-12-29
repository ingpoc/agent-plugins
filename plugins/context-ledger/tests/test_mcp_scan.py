"""MCP serve path-leak regressions. The scanner is tests/mcp_scan.py."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAN = Path(__file__).resolve().parent / "mcp_scan.py"


class McpScanTests(unittest.TestCase):
    def test_serve_hides_paths_on_corrupt_binding_mismatch_and_unusable_runtime(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCAN)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("mcp_scan ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
