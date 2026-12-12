"""launchctl must never run from a sandboxed HOME (CI leak regression)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))

import ensure_codex_otel  # noqa: E402
import launchctl_guard  # noqa: E402
import schedule  # noqa: E402


class LaunchctlGuardTests(unittest.TestCase):
    def test_temp_home_refuses_launchctl(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertFalse(launchctl_guard.may_touch_launchctl(home))
            with mock.patch.dict(os.environ, {"HOME": str(home)}, clear=False):
                os.environ.pop("DEVOBS_FORCE_LAUNCHCTL", None)
                self.assertFalse(launchctl_guard.may_touch_launchctl())

    def test_skip_env_refuses(self):
        with mock.patch.dict(os.environ, {"DEVOBS_SKIP_LAUNCHCTL": "1"}, clear=False):
            self.assertFalse(launchctl_guard.may_touch_launchctl(launchctl_guard.real_user_home()))

    def test_schedule_install_never_calls_launchctl_in_temp_home(self):
        calls = []

        def fake_run(cmd, *args, **kwargs):
            calls.append(list(cmd))

            class R:
                returncode = 0

            return R()

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch("schedule.subprocess.run", side_effect=fake_run), \
                 mock.patch("schedule.shutil.which", return_value="/bin/launchctl"), \
                 mock.patch.dict(os.environ, {"HOME": str(home), "DEVOBS_SKIP_LAUNCHCTL": "0"}, clear=False):
                os.environ.pop("DEVOBS_FORCE_LAUNCHCTL", None)
                path = schedule.install(plugin_root=ROOT, home=home, load=True)
            self.assertTrue(path.is_file())
            self.assertFalse(any(c and c[0] == "launchctl" for c in calls), calls)

    def test_patched_launchctl_never_sees_argv_from_install_paths(self):
        """Behavior gate: patch subprocess.run / which; assert no launchctl argv."""
        seen = []

        def track_run(cmd, *args, **kwargs):
            seen.append(list(cmd) if isinstance(cmd, (list, tuple)) else [cmd])

            class R:
                returncode = 0

            return R()

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch("schedule.subprocess.run", side_effect=track_run), \
                 mock.patch("schedule.shutil.which", return_value="/bin/launchctl"), \
                 mock.patch.dict(os.environ, {
                     "HOME": str(home),
                     "DEVOBS_SKIP_LAUNCHCTL": "0",
                     "DEVELOPER_OBSERVABILITY_START_OTEL": "0",
                 }, clear=False):
                os.environ.pop("DEVOBS_FORCE_LAUNCHCTL", None)
                schedule.install(plugin_root=ROOT, home=home, load=True)
                ensure_codex_otel.ensure(home=home, port=17922, start_receiver=False)
            launchctl_calls = [c for c in seen if c and c[0] == "launchctl"]
            self.assertEqual(launchctl_calls, [], launchctl_calls)
            self.assertFalse(
                (home / "Library/LaunchAgents/com.ingpoc.developer-observability.otel.plist").exists()
            )


if __name__ == "__main__":
    unittest.main()
