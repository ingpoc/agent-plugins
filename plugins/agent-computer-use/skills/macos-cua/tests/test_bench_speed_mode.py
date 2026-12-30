#!/usr/bin/env python3
"""Bench safety: own one cache file and never close windows it did not open."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[3]
BENCH = PLUGIN / "scripts" / "bench_speed_mode.py"


def _load():
    spec = importlib.util.spec_from_file_location("bench_speed_mode", BENCH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bench = _load()


class BenchSafetyTests(unittest.TestCase):
    def test_source_never_closes_every_textedit_window(self):
        source = BENCH.read_text(encoding="utf-8")
        self.assertNotIn("close every window", source)
        self.assertNotIn('Path("/tmp', source)
        self.assertNotIn("tempfile", source)
        self.assertIn("agent-plugins-rollout", source)
        self.assertIn("close_bench_windows", source)

    def test_cache_dir_is_rollout_cache_not_icloud_or_tmp(self):
        folder = bench.bench_cache_dir()
        text = str(folder)
        self.assertIn("Library/Caches/agent-plugins-rollout", text)
        self.assertNotIn("/tmp", text)
        self.assertNotIn("Mobile Documents", text)
        self.assertNotIn("iCloud", text)

    def test_close_script_targets_only_the_owned_path(self):
        owned = Path("/Users/example/Library/Caches/agent-plugins-rollout/acu-speed-probe-abc.txt")
        other = "/Users/example/Documents/Untitled.txt"
        script = (
            'tell application "TextEdit"\n'
            "  set targetPath to POSIX file " + bench.json_quote(str(owned)) + "\n"
            "  repeat with doc in (documents as list)\n"
            "    try\n"
            "      if (path of doc as string) is (POSIX path of targetPath) then\n"
            "        close doc saving no\n"
            "      end if\n"
            "    end try\n"
            "  end repeat\n"
            "end tell"
        )
        self.assertIn(str(owned), script)
        self.assertNotIn(other, script)
        self.assertNotIn("close every window", script)
        source = BENCH.read_text(encoding="utf-8")
        self.assertIn("if (path of doc as string) is (POSIX path of targetPath)", source)
        self.assertIn("close doc saving no", source)


if __name__ == "__main__":
    unittest.main()
