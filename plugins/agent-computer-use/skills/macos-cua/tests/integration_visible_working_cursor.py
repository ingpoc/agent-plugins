#!/usr/bin/env python3
"""Live CUAService cases for the persistent overlay agent cursor (macOS only).

Not a test_*.py file, so unit discovery never collects it. scripts/check.py
lists it as an integration suite: without AGENT_PLUGINS_INTEGRATION=1 it
prints "integration: skipped ..., needs <INTEGRATION_REQUIRES>"; with it set,
a missing service is a failure, never a skip.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

INTEGRATION_REQUIRES = "macOS CUAService on ~/.cache/macos-cua/cua-service.sock"

SERVICE = Path(__file__).resolve().parents[1] / "service"
sys.path.insert(0, str(SERVICE))
from cua_client import CUAClient  # noqa: E402


class VisibleWorkingCursorIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sys.platform != "darwin":
            raise AssertionError(
                f"integration suite needs {INTEGRATION_REQUIRES}; host is {sys.platform}"
            )
        sock_path = Path("~/.cache/macos-cua/cua-service.sock").expanduser()
        if not sock_path.exists():
            raise AssertionError(f"CUAService not running: no socket at {sock_path}")
        cls.client = CUAClient(str(sock_path))
        cls.client.connect(timeout=2.0)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "client"):
            try:
                cls.client.hide_agent_cursor()
            finally:
                cls.client.close()

    def test_two_plans_keep_cursor_visible_without_hide(self):
        click = [{"method": "click", "params": {"x": 240, "y": 240}}]
        first = self.client.execute_plan("Finder", click)
        self.assertTrue(first.get("ok"), first)
        between = self.client.cursor_status(events=True)
        self.assertIs(between.get("visible"), True, between)
        hides_between = [
            event for event in (between.get("events") or [])
            if event.get("event") == "hide"
        ]
        self.assertEqual(hides_between, [], between)
        # Same point: the tip is already there, so the second plan lands in place.
        second = self.client.execute_plan("Finder", click)
        self.assertTrue(second.get("ok"), second)
        after = self.client.cursor_status(events=True)
        self.assertIs(after.get("visible"), True, after)
        hides_after = [
            event for event in (after.get("events") or [])
            if event.get("event") == "hide"
        ]
        self.assertEqual(hides_after, [], after)
