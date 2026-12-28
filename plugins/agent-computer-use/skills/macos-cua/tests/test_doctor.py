"""Doctor permission preflight is independent of any app window."""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).parents[1] / "scripts"
SCRIPT = SCRIPTS / "macos-cua.py"


def _load():
    spec = importlib.util.spec_from_file_location("macos_cua_doctor", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


macos_cua = _load()
DOCTOR_MOD = sys.modules["_macos_cua_runtime_doctor"]
RETIRED = {
    "ok": True,
    "already_retired": True,
    "unloaded": False,
    "trashed": [],
}


class DoctorPermissionPreflightTests(unittest.TestCase):
    def _cli(self, *, health=True, tcc=None, finder_error="No on-screen window matches 'Finder'"):
        tcc = {"accessibility": True, "screen_recording": True} if tcc is None else tcc
        resolve = mock.Mock(return_value=(None, None, None, finder_error))
        snapshot = mock.Mock(return_value={"ax_trusted": True, "screen_capture": True})
        stdout = io.StringIO()
        with mock.patch.object(macos_cua, "cuaservice_health", return_value={"ok": health}), \
             mock.patch.object(macos_cua, "cuaservice_tcc_status", return_value=tcc), \
             mock.patch.object(macos_cua, "resolve_app", resolve), \
             mock.patch.object(macos_cua, "cua_snapshot", snapshot), \
             mock.patch.object(DOCTOR_MOD, "retire_legacy_operator", return_value=RETIRED), \
             mock.patch.object(sys, "argv", ["macos-cua.py", "doctor"]), \
             redirect_stdout(stdout):
            try:
                macos_cua.main()
                code = 0
            except SystemExit as exc:
                code = exc.code
        payload = json.loads(stdout.getvalue())
        return code, payload, resolve, snapshot

    def test_cli_doctor_ok_when_permissions_healthy_and_finder_has_no_window(self):
        code, report, resolve, snapshot = self._cli()
        self.assertEqual(code, 0, report)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["failed"], [])
        permissions = report["checks"]["permissions"]
        self.assertTrue(permissions["ok"], permissions)
        self.assertIs(permissions["accessibility"], True)
        self.assertIs(permissions["screen_recording"], True)
        self.assertNotIn("error", permissions)
        self.assertNotIn("PERMISSION_MISSING", json.dumps(report))
        self.assertNotIn("No on-screen window", json.dumps(report))
        resolve.assert_not_called()
        snapshot.assert_not_called()

    def test_cli_doctor_fails_explicitly_when_permissions_denied(self):
        for tcc, missing in (
            ({"accessibility": False, "screen_recording": True}, "accessibility"),
            ({"accessibility": True, "screen_recording": False}, "screen_recording"),
            ({"accessibility": False, "screen_recording": False}, "accessibility"),
        ):
            code, report, resolve, snapshot = self._cli(tcc=tcc)
            self.assertEqual(code, 1, report)
            self.assertFalse(report["ok"], report)
            self.assertEqual(report["failed"], ["permissions"])
            error = report["checks"]["permissions"]["error"]
            self.assertTrue(error.startswith("PERMISSION_MISSING:"), error)
            self.assertIn(missing, error)
            self.assertNotIn("No on-screen window", error)
            resolve.assert_not_called()
            snapshot.assert_not_called()

    def test_cli_doctor_fails_when_tcc_status_cannot_be_read(self):
        code, report, _, _ = self._cli(tcc={"error": "CUAService binary missing: /missing"})
        self.assertEqual(code, 1, report)
        self.assertEqual(report["failed"], ["permissions"])
        self.assertIn("CUAService binary missing", report["checks"]["permissions"]["error"])

    def test_doctor_source_does_not_probe_finder_for_permissions(self):
        source = (SCRIPTS / "runtime_doctor.py").read_text()
        self.assertNotIn('resolve_app("Finder"', source)
        self.assertNotIn("cua_snapshot", source)
        self.assertIn("status", source)
        self.assertIn("--json", source)

    def _stub_status_binary(self, permissions):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        binary = Path(tmp.name) / "CUAService"
        payload = json.dumps({"permissions": permissions, "ok": False, "running": True})
        binary.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "if sys.argv[1:] != ['status', '--json']:\n"
            "    raise SystemExit(2)\n"
            f"print({payload!r})\n"
        )
        binary.chmod(0o755)
        return binary

    def test_cli_doctor_reads_real_status_json_without_finder(self):
        service_dir = str(SCRIPTS.parent / "service")
        if service_dir not in sys.path:
            sys.path.insert(0, service_dir)
        import cua_client

        granted = self._stub_status_binary(
            {"accessibility": True, "screen_recording": True, "microphone": "denied"}
        )
        denied = self._stub_status_binary(
            {"accessibility": False, "screen_recording": True, "microphone": "granted"}
        )
        resolve = mock.Mock(return_value=(None, None, None, "No on-screen window matches 'Finder'"))

        def run_cli(binary):
            stdout = io.StringIO()
            with mock.patch.object(cua_client, "SERVICE_BIN", binary), \
                 mock.patch.object(macos_cua, "cuaservice_health", return_value={"ok": True}), \
                 mock.patch.object(macos_cua, "resolve_app", resolve), \
                 mock.patch.object(DOCTOR_MOD, "retire_legacy_operator", return_value=RETIRED), \
                 mock.patch.object(sys, "argv", ["macos-cua.py", "doctor"]), \
                 redirect_stdout(stdout):
                try:
                    macos_cua.main()
                    code = 0
                except SystemExit as exc:
                    code = exc.code
            return code, json.loads(stdout.getvalue())

        code, report = run_cli(granted)
        self.assertEqual(code, 0, report)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["checks"]["permissions"]["accessibility"], True)
        self.assertEqual(report["checks"]["permissions"]["screen_recording"], True)
        resolve.assert_not_called()

        code, report = run_cli(denied)
        self.assertEqual(code, 1, report)
        self.assertEqual(report["failed"], ["permissions"])
        self.assertEqual(report["checks"]["permissions"]["error"], "PERMISSION_MISSING:accessibility")
        resolve.assert_not_called()


if __name__ == "__main__":
    unittest.main()
