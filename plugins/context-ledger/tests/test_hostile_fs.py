"""Hostile filesystem states through the production CLI and MCP entry points."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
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
    '"clientInfo":{"name":"hostile-fs","version":"0"}}}\n'
    '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
    '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":'
    '{"name":"find","arguments":{"query":"scan","scope":"example-project"}}}\n'
)
CASES = (
    "invalid_bytes",
    "circular_symlink",
    "dangling_symlink",
    "permission_denied",
    "dir_file_swap",
    "empty",
    "truncated_json",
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


def _run(argv: list[str], home: Path, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        input=stdin,
        cwd=str(ROOT),
        env=_env(home),
        capture_output=True,
        text=True,
        timeout=40,
    )


class HostileFsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()
        os.chmod(self.data, 0o700)
        setup = _run([sys.executable, str(BOOT), "--data", str(self.data), "setup"], self.home)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        init = _run(
            [sys.executable, str(BOOT), "--data", str(self.data), "init", "--scope", "example-project", "--actor", "example-agent"],
            self.home,
        )
        self.assertEqual(init.returncode, 0, init.stderr)
        self.sha = hashlib.sha256((ROOT / "requirements.lock").read_bytes()).hexdigest()
        self.snapshot = Path(self.tmp.name) / "snapshot"
        shutil.copytree(self.data, self.snapshot, symlinks=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _unlock(self, root: Path) -> None:
        if not root.exists():
            return
        for dirpath, dirnames, filenames in os.walk(root):
            os.chmod(dirpath, 0o700)
            for name in dirnames + filenames:
                child = Path(dirpath) / name
                if not child.is_symlink():
                    try:
                        os.chmod(child, 0o700 if child.is_dir() else 0o600)
                    except OSError:
                        pass

    def _restore(self) -> None:
        if self.data.exists():
            self._unlock(self.data)
            shutil.rmtree(self.data)
        shutil.copytree(self.snapshot, self.data, symlinks=True)

    def _target(self, name: str) -> Path:
        if name == "binding.json":
            return self.data / "binding.json"
        if name == "runtime.ready":
            return self.data / "runtime" / self.sha / ".ready"
        if name == "ledger_dir":
            return self.data / "ledger"
        if name == "ledger.sqlite3":
            return self.data / "ledger" / "ledger.sqlite3"
        if name == "ledger-location.json":
            return self.data / "ledger-location.json"
        if name == "bak":
            bak = self.data / "binding.json.bak"
            shutil.copy2(self.data / "binding.json", bak)
            os.chmod(bak, 0o600)
            return bak
        raise AssertionError(name)

    def _apply(self, path: Path, case: str) -> None:
        if path.is_dir() and not path.is_symlink():
            if case == "circular_symlink":
                shutil.rmtree(path)
                path.symlink_to(path.name)
                return
            if case == "dangling_symlink":
                shutil.rmtree(path)
                path.symlink_to("missing-ledger-dir")
                return
            if case == "permission_denied":
                os.chmod(path, 0)
                return
            if case == "dir_file_swap":
                shutil.rmtree(path)
                path.write_text("not-a-dir\n", encoding="utf-8")
                return
            if case in {"invalid_bytes", "empty", "truncated_json"}:
                shutil.rmtree(path)
                payload = {"invalid_bytes": b"\xff", "empty": b"", "truncated_json": b'{"ledger_dir":'}[case]
                path.write_bytes(payload)
                return
        if case == "permission_denied":
            os.chmod(path, 0)
            return
        if path.exists() or path.is_symlink():
            path.unlink()
        if case == "circular_symlink":
            path.symlink_to(path.name)
        elif case == "dangling_symlink":
            path.symlink_to("missing-target")
        elif case == "dir_file_swap":
            path.mkdir()
        elif case == "invalid_bytes":
            path.write_bytes(b"\xff")
        elif case == "empty":
            path.write_bytes(b"")
        elif case == "truncated_json":
            path.write_bytes(b'{"schema_version":')
        if path.exists() and not path.is_symlink() and path.is_file() and case != "permission_denied":
            os.chmod(path, 0o600)

    def _assert_cli(self, proc: subprocess.CompletedProcess[str]) -> None:
        blob = proc.stdout + proc.stderr
        self.assertNotIn("Traceback", blob)
        self.assertNotIn("UnicodeDecodeError", blob)
        self.assertNotIn("Symlink loop", blob)
        self.assertNotIn('File "', blob)
        if proc.returncode == 0:
            return
        self.assertEqual(proc.returncode, 2, proc.stderr)
        payload = json.loads(proc.stderr.strip().splitlines()[-1])
        self.assertEqual(payload["ok"], False)
        self.assertIn("code", payload["error"])

    def _assert_mcp(self) -> None:
        for argv in (
            [str(LAUNCHER), "--data", str(self.data), "serve"],
            [sys.executable, str(BOOT), "--data", str(self.data), "serve"],
        ):
            proc = _run(argv, self.home, FIND)
            blob = proc.stdout + proc.stderr
            self.assertNotIn("Traceback", blob)
            self.assertNotIn(str(self.data), blob)
            self.assertNotIn("remediation", proc.stderr)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_hostile_states(self) -> None:
        names = ("binding.json", "runtime.ready", "ledger_dir", "ledger.sqlite3", "ledger-location.json", "bak")
        for name in names:
            for case in CASES:
                with self.subTest(target=name, case=case):
                    self._restore()
                    self._apply(self._target(name), case)
                    for command, extra in (
                        ("doctor", []),
                        ("init", ["--scope", "example-project", "--actor", "example-agent"]),
                        ("setup", []),
                    ):
                        proc = _run(
                            [sys.executable, str(BOOT), "--data", str(self.data), command, *extra],
                            self.home,
                        )
                        self._assert_cli(proc)
                    self._assert_mcp()
                    if self.data.exists():
                        os.chmod(self.data, 0o700)

    def test_hostile_lock(self) -> None:
        for case in CASES:
            with self.subTest(target="lock", case=case):
                plugin = Path(self.tmp.name) / f"plugin-{case}"
                shutil.copytree(ROOT, plugin, ignore=shutil.ignore_patterns("__pycache__", "tests"))
                lock = plugin / "requirements.lock"
                self._apply_external(lock, case)
                for command in ("doctor", "setup"):
                    proc = _run(
                        [sys.executable, str(plugin / "bin" / "context_ledger.py"), "--data", str(self.data), command],
                        self.home,
                    )
                    self._assert_cli(proc)
                serve = _run(
                    [str(plugin / "bin" / "context-ledger-mcp"), "--data", str(self.data), "serve"],
                    self.home,
                    FIND,
                )
                blob = serve.stdout + serve.stderr
                self.assertNotIn("Traceback", blob)
                self.assertNotIn(str(self.data), blob)

    def _apply_external(self, path: Path, case: str) -> None:
        if path.exists() or path.is_symlink():
            path.unlink()
        if case == "circular_symlink":
            path.symlink_to(path.name)
        elif case == "dangling_symlink":
            path.symlink_to("missing-lock")
        elif case == "dir_file_swap":
            path.mkdir()
        elif case == "permission_denied":
            path.write_bytes(b"lock\n")
            os.chmod(path, 0)
        elif case == "invalid_bytes":
            path.write_bytes(b"\xff")
        elif case == "empty":
            path.write_bytes(b"")
        else:
            path.write_bytes(b"not-the-lock")


if __name__ == "__main__":
    unittest.main()
