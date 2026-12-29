"""Fixture windows stay small and off the owner's front window."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "fixture_placement.py"
spec = importlib.util.spec_from_file_location("fixture_placement", SCRIPT)
placement = importlib.util.module_from_spec(spec)
spec.loader.exec_module(placement)

MAIN = {"x": 0, "y": 0, "width": 1440, "height": 900, "main": True}
SECOND = {"x": 1440, "y": 0, "width": 1280, "height": 800, "main": False}
FRONT = {"x": 80, "y": 80, "width": 900, "height": 700}


class FixturePlacementTests(unittest.TestCase):
    def test_prefers_a_secondary_display(self):
        frame = placement.fixture_frame([MAIN, SECOND], FRONT)
        self.assertTrue(frame["used_secondary"])
        self.assertGreaterEqual(frame["x"], SECOND["x"])
        self.assertEqual((frame["width"], frame["height"]), placement.FIXTURE_SIZE)
        self.assertFalse(placement.overlaps(frame, FRONT))

    def test_single_display_moves_away_from_the_front_window(self):
        frame = placement.fixture_frame([MAIN], FRONT)
        self.assertFalse(frame["used_secondary"])
        self.assertEqual((frame["width"], frame["height"]), (360, 240))
        self.assertFalse(placement.overlaps(frame, FRONT))
        self.assertGreater(frame["x"], FRONT["x"] + FRONT["width"] - 1)

    def test_open_uses_background_launch(self):
        source = (Path(__file__).parents[1] / "scripts" / "run_benchmarks.py").read_text()
        parity = (Path(__file__).parents[1] / "tests" / "test_live_computer_parity.py").read_text()
        validator = (Path(__file__).parents[1] / "scripts" / "validator_live.py").read_text()
        for text in (source, parity, validator):
            self.assertIn("open_fixture_app", text)
            self.assertIn("close_fixture_app", text)
