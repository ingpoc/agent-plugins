"""Owner-file failures must be bounded, actionable and leave other objects intact."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
INIT = ("init", "--scope", "example", "--actor", "agent")


class OwnerFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.binding = self.data / "binding.json"
        self.location = self.data / "ledger-location.json"
        self.db = self.data / "ledger" / "ledger.sqlite3"

    def cli(self, *args, status=2):
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "context_ledger", "--data", str(self.data), *args],
                cwd=ROOT, env={**os.environ, "HOME": str(self.data), "PYTHONPATH": str(ROOT)},
                capture_output=True, text=True, timeout=5,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"{args} blocked reading owner state")
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.returncode, status, proc.stderr)
        return json.loads(proc.stderr)["error" if status else "data"]

    def test_private_publication(self):
        for path in (self.binding, self.location):
            target = self.data / (path.name + ".sentinel")
            target.write_bytes(b"keep")
            path.with_suffix(".json.tmp").symlink_to(target)
        self.cli(*INIT, status=0)
        for path in (self.binding, self.location):
            with self.subTest(path=path.name):
                self.assertFalse(path.is_symlink())
                self.assertEqual((self.data / (path.name + ".sentinel")).read_bytes(), b"keep")

    def test_recorded_identity(self):
        self.cli(*INIT, status=0)
        self.binding.unlink()
        record = json.loads(self.location.read_text())
        for key in record:
            with self.subTest(key=key):
                self.location.write_text(json.dumps({**record, key: "invalid field"}))
                error = self.cli("doctor")
                self.assertEqual(error["reason"], "location_unreadable")
                self.assertNotIn("invalid field", error["remediation"])

    def test_offline_ledger(self):
        self.cli(*INIT, status=0)
        self.binding.unlink()
        saved = self.location.read_bytes()
        self.db.parent.rename(self.data / "offline")
        self.assertEqual(self.cli(*INIT)["code"], "UNAVAILABLE")
        self.assertFalse(self.db.exists())
        self.assertEqual(self.location.read_bytes(), saved)

    def test_dangling_binding(self):
        self.binding.symlink_to(self.data / "missing")
        self.assertEqual(self.cli(*INIT)["code"], "UNAVAILABLE")
        self.assertTrue(self.binding.is_symlink())
        self.assertFalse(self.db.exists())

    def test_dangling_database(self):
        self.db.parent.mkdir(mode=0o700)
        self.db.symlink_to(self.data / "missing")
        self.assertEqual(self.cli(*INIT)["code"], "UNAVAILABLE")
        self.assertFalse((self.data / "missing").exists())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX FIFO")
    def test_fifo(self):
        for path in (self.binding, self.location):
            with self.subTest(path=path.name):
                os.mkfifo(path)
                try:
                    self.assertEqual(self.cli("doctor")["code"], "UNAVAILABLE")
                finally:
                    path.unlink()

    def test_foreign_database_unchanged(self):
        self.cli(*INIT, status=0)
        self.db.write_bytes(b"")
        for kind in ("empty", "other"):
            with self.subTest(kind=kind):
                if kind == "other":
                    db = sqlite3.connect(self.db)
                    db.execute("create table other(x)")
                    db.close()
                original = self.db.read_bytes()
                error = self.cli("doctor")
                self.assertEqual(self.db.read_bytes(), original)
                self.assertEqual(error["code"], "CORRUPT_LEDGER")

    def test_mismatched_ledger_unchanged(self):
        binding = self.cli(*INIT, status=0)
        binding["ledger_id"] = "01234567-1234-4234-8234-0123456789ab"
        self.binding.write_text(json.dumps(binding))
        original = self.db.read_bytes()
        self.assertEqual(self.cli("doctor")["code"], "UNAVAILABLE")
        self.assertEqual(self.db.read_bytes(), original)

    def test_repair_preserves_link_target(self):
        self.cli(*INIT, status=0)
        target = self.data / "original"
        self.binding.rename(target)
        self.binding.symlink_to(target)
        repair = self.cli("doctor")["remediation"]
        self.assertNotIn(" mv ", repair)
        self.assertIn(" cp ", repair)

    def test_invalid_bytes(self):
        self.binding.write_bytes(b"\xff")
        self.assertEqual(self.cli("doctor")["reason"], "binding_corrupt")

    def test_loops(self):
        self.cli(*INIT, status=0)
        for path in (self.db, self.db.parent):
            with self.subTest(path=path.name):
                path.rename(path.with_suffix(".old"))
                path.symlink_to(path.name)
                self.assertEqual(self.cli("doctor")["code"], "UNAVAILABLE")

    def test_runtime_marker(self):
        runtime = self.data / "runtime" / hashlib.sha256((ROOT / "requirements.lock").read_bytes()).hexdigest()
        (runtime / "bin").mkdir(parents=True)
        (runtime / "bin/python").symlink_to(sys.executable)
        (runtime / ".ready").write_bytes(b"\xff")
        proc = subprocess.run(
            [sys.executable, "bin/context_ledger.py", "--data", str(self.data), "doctor"],
            cwd=ROOT, capture_output=True, text=True, env={**os.environ, "HOME": str(self.data)},
        )
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(json.loads(proc.stderr)["error"]["reason"], "runtime_unreadable")

    def test_missing_backup_preserves_dangling_link(self):
        self.binding.symlink_to("absent")
        repair = self.cli("doctor")["remediation"]
        result = subprocess.run(["sh", "-c", repair], cwd=ROOT, capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.binding.is_symlink())

    def test_incomplete_runtime_needs_repair(self):
        runtime = self.data / "runtime" / hashlib.sha256((ROOT / "requirements.lock").read_bytes()).hexdigest()
        runtime.mkdir(parents=True)
        proc = subprocess.run(
            [sys.executable, "bin/context_ledger.py", "--data", str(self.data), "doctor"],
            cwd=ROOT, capture_output=True, text=True, env={**os.environ, "HOME": str(self.data)},
        )
        self.assertIn("setup --repair", json.loads(proc.stderr)["error"]["remediation"])

    def test_data_link_does_not_chmod_target(self):
        target = self.data / "other"
        target.mkdir()
        target.chmod(0o755)
        link = self.data / "link"
        link.symlink_to(target)
        proc = subprocess.run(
            [sys.executable, "bin/context_ledger.py", "--data", str(link), "doctor"],
            cwd=ROOT, capture_output=True, text=True, env={**os.environ, "HOME": str(self.data)},
        )
        self.assertEqual(target.stat().st_mode & 0o777, 0o755)
        self.assertEqual(json.loads(proc.stderr)["error"]["reason"], "data_symlink")

    def test_runtime_parent_symlink(self):
        other = self.data / "other"
        other.mkdir()
        (self.data / "runtime").symlink_to(other)
        proc = subprocess.run(
            [sys.executable, "bin/context_ledger.py", "--data", str(self.data), "doctor"],
            cwd=ROOT, capture_output=True, text=True, env={**os.environ, "HOME": str(self.data)},
        )
        self.assertEqual(json.loads(proc.stderr)["error"]["reason"], "filesystem_unreadable")
        self.assertEqual(list(other.iterdir()), [])

    def test_attempt_log(self):
        from context_ledger.attempts import AttemptLog

        path = self.data / "attempts.jsonl"
        log = AttemptLog(path)
        for raw in (b"\xff", b"[]", b"null"):
            with self.subTest(raw=raw):
                path.write_bytes(raw)
                try:
                    result = log.has_direct("one", "two")
                except (UnicodeError, AttributeError) as exc:
                    self.fail(str(exc))
                self.assertFalse(result)
        path.unlink()
        path.symlink_to(self.binding)
        log.write({}, echo=False)
        self.assertFalse(self.binding.exists())

    def test_cursor_manifest(self):
        from context_ledger.cursor_dest import inspect_dest

        for path in (self.data / "mcp.json", self.data / ".cursor-plugin/plugin.json"):
            with self.subTest(path=path):
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"\xff")
                try:
                    problem = inspect_dest(self.data)
                except UnicodeError as exc:
                    self.fail(str(exc))
                self.assertEqual(problem["issues"], ["unreadable"])

    def test_diagnostic_boundary(self):
        from unittest.mock import patch
        from contextlib import redirect_stderr
        from io import StringIO
        from context_ledger.__main__ import dispatch

        for kind in (OSError, RuntimeError, ValueError, UnicodeError):
            with self.subTest(kind=kind), patch(
                "context_ledger.__main__._doctor_unavailable", side_effect=kind()
            ), redirect_stderr(StringIO()) as output:
                try:
                    result = dispatch(self.data, "doctor", [])
                except kind:
                    self.fail("diagnostic escaped the owner CLI")
                self.assertEqual(result, 2)
                self.assertEqual(json.loads(output.getvalue())["error"]["code"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
