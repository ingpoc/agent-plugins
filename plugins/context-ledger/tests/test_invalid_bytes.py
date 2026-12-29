"""Invalid bytes on owner files must not traceback. Scratch data only."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOOT = ROOT / "bin" / "context_ledger.py"
LAUNCHER = ROOT / "bin" / "context-ledger-mcp"
FIND = (
    '{"jsonrpc":"2.0","id":1,"method":"initialize","params":'
    '{"protocolVersion":"2024-11-05","capabilities":{},'
    '"clientInfo":{"name":"invalid-bytes","version":"0"}}}\n'
    '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
    '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":'
    '{"name":"find","arguments":{"query":"scan","scope":"example-project"}}}\n'
)


def _env(home: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONNOUSERSITE"] = "1"
    env["CONTEXT_LEDGER_PYTHON"] = sys.executable
    env.pop("CONTEXT_LEDGER_DATA", None)
    env.pop("PLUGIN_DATA", None)
    return env


def _boot(data: Path, command: str, extra: list[str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BOOT), "--data", str(data), command, *(extra or [])],
        cwd=str(ROOT),
        env=_env(data.parent),
        capture_output=True,
        text=True,
    )


def _serve(argv: list[str], home: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        input=FIND,
        cwd=str(ROOT),
        env=_env(home),
        capture_output=True,
        text=True,
        timeout=30,
    )


class InvalidBytesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()
        os.chmod(self.data, 0o700)
        setup = _boot(self.data, "setup")
        self.assertEqual(setup.returncode, 0, setup.stderr)
        init = _boot(self.data, "init", ["--scope", "example-project", "--actor", "example-agent"])
        self.assertEqual(init.returncode, 0, init.stderr)
        self.sha = hashlib.sha256((ROOT / "requirements.lock").read_bytes()).hexdigest()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _assert_owner(self, proc: subprocess.CompletedProcess[str], reason: str, check: str) -> dict:
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("UnicodeDecodeError", proc.stderr)
        err = json.loads(proc.stderr.strip().splitlines()[-1])["error"]
        self.assertEqual(err["code"], "UNAVAILABLE")
        self.assertEqual(err["reason"], reason)
        self.assertEqual(err["check"], check)
        self.assertIn("remediation", err)
        return err

    def _assert_serve_sanitized(self, data: Path) -> None:
        for argv in (
            [str(LAUNCHER), "--data", str(data), "serve"],
            [sys.executable, str(BOOT), "--data", str(data), "serve"],
        ):
            proc = _serve(argv, self.home)
            blob = proc.stdout + proc.stderr
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("Traceback", blob)
            self.assertNotIn(str(data), blob)
            self.assertIn("LEDGER_UNAVAILABLE", proc.stdout)
            self.assertNotIn("remediation", proc.stderr)

    def test_invalid_bytes_binding_json(self) -> None:
        path = self.data / "binding.json"
        path.write_bytes(b"\xff")
        os.chmod(path, 0o600)
        self._assert_owner(_boot(self.data, "doctor"), "binding_corrupt", "binding.parse")
        self._assert_serve_sanitized(self.data)

    def test_invalid_bytes_runtime_ready(self) -> None:
        ready = self.data / "runtime" / self.sha / ".ready"
        ready.write_bytes(b"\xff")
        self._assert_owner(_boot(self.data, "doctor"), "runtime_unreadable", "runtime.ready")
        setup = _boot(self.data, "setup")
        self._assert_owner(setup, "runtime_unreadable", "runtime.ready")
        self._assert_serve_sanitized(self.data)

    def test_invalid_bytes_ledger_location(self) -> None:
        (self.data / "binding.json").unlink()
        path = self.data / "ledger-location.json"
        path.write_bytes(b"\xff")
        os.chmod(path, 0o600)
        self._assert_owner(_boot(self.data, "doctor"), "location_unreadable", "location.parse")
        init = _boot(self.data, "init", ["--scope", "example-project", "--actor", "example-agent"])
        self._assert_owner(init, "location_unreadable", "location.parse")
        self.assertTrue((self.data / "ledger" / "ledger.sqlite3").is_file())
        self.assertFalse((self.data / "binding.json").exists())


if __name__ == "__main__":
    unittest.main()
