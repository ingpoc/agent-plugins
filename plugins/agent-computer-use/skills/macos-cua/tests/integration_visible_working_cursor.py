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

    def _session_hides(self, status, started_ms):
        return [
            event for event in (status.get("events") or [])
            if event.get("event") == "hide" and float(event.get("t_ms") or 0) >= started_ms
        ]

    def test_two_plans_keep_cursor_visible_without_hide(self):
        started = self.client.cursor_status(events=True)
        started_ms = float(started.get("now_uptime_ms") or 0)
        click = [{"method": "click", "params": {"x": 240, "y": 240}}]
        first = self.client.execute_plan("Finder", click)
        self.assertTrue(first.get("ok"), first)
        between = self.client.cursor_status(events=True)
        self.assertIs(between.get("visible"), True, between)
        self.assertEqual(self._session_hides(between, started_ms), [], between)
        # Same point: the tip is already there, so the second plan lands in place.
        second = self.client.execute_plan("Finder", click)
        self.assertTrue(second.get("ok"), second)
        after = self.client.cursor_status(events=True)
        self.assertIs(after.get("visible"), True, after)
        self.assertEqual(self._session_hides(after, started_ms), [], after)
