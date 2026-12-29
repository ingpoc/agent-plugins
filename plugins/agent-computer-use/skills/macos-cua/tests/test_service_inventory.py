"""Doctor and status list every CUAService and warn on a stale stray."""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).parents[1] / "scripts"
SCRIPT = SCRIPTS / "macos-cua.py"


def _load():
    spec = importlib.util.spec_from_file_location("macos_cua_inventory", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


macos_cua = _load()
DOCTOR = sys.modules["_macos_cua_runtime_doctor"]

PS = """
  101 02:00:00 /Applications/Agent Computer Use.app/Contents/MacOS/CUAService
  202 00:45:00 /tmp/rollout/CUAService --socket-path /tmp/staged.sock
  303 00:05:00 /tmp/rollout/CUAService --socket-path /tmp/fresh.sock
  404 01:00:00 /Applications/Agent Computer Use.app/Contents/MacOS/CUAService status --json
"""


class ServiceInventoryTests(unittest.TestCase):
    def test_lists_every_running_service(self):
        rows = DOCTOR.list_cuaservice_processes(ps_output=PS)
        self.assertEqual([row["pid"] for row in rows], [101, 202, 303])
        self.assertEqual(rows[0]["path"], "/Applications/Agent Computer Use.app/Contents/MacOS/CUAService")
        self.assertEqual(rows[1]["socket"], "/tmp/staged.sock")
        self.assertEqual(rows[0]["uptime_s"], 2 * 3600)
        self.assertEqual(rows[1]["uptime_s"], 45 * 60)

    def test_warns_stray_service_only_after_thirty_minutes(self):
        report = DOCTOR.service_inventory(ps_output=PS)
        self.assertEqual(report["warning"], "stray_service")
        self.assertEqual([row["pid"] for row in report["stray_service"]], [202])
        fresh = DOCTOR.service_inventory(ps_output="  303 00:05:00 /tmp/rollout/CUAService --socket-path /tmp/fresh.sock\n")
        self.assertNotIn("warning", fresh)

    def test_doctor_includes_the_service_inventory(self):
        from unittest import mock
        with mock.patch.object(macos_cua, "cuaservice_health", return_value={"ok": True}), \
             mock.patch.object(macos_cua, "cuaservice_tcc_status", return_value={
                 "accessibility": True, "screen_recording": True}), \
             mock.patch.object(DOCTOR, "retire_legacy_operator", return_value={
                 "ok": True, "already_retired": True, "unloaded": False, "trashed": []}), \
             mock.patch.object(macos_cua, "list_cuaservice_processes", return_value=DOCTOR.list_cuaservice_processes(ps_output=PS)):
            report = macos_cua.doctor()
        self.assertEqual(report["checks"]["services"]["warning"], "stray_service")
        self.assertEqual(len(report["checks"]["services"]["services"]), 3)
        self.assertTrue(report["ok"], report)
