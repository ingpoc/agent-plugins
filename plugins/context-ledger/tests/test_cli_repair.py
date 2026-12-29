"""Printed remediations must repair the scratch ledger so doctor returns ok.

Scratch tempfile data only. HOME is redirected away from any live ledger.
"""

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


def _boot(data: Path, command: str, extra: list[str] | None = None, *, env: dict | None = None):
    e = os.environ.copy()
    if env:
        e.update(env)
    e["PYTHONPATH"] = str(ROOT)
    e["PYTHONNOUSERSITE"] = "1"
    e.pop("CONTEXT_LEDGER_DATA", None)
    e.pop("PLUGIN_DATA", None)
    return subprocess.run(
        [sys.executable, str(BOOT), "--data", str(data), command, *(extra or [])],
        cwd=str(ROOT),
        env=e,
        capture_output=True,
        text=True,
    )


def _payload(proc: subprocess.CompletedProcess) -> dict:
    line = proc.stderr.strip().splitlines()[-1]
    return json.loads(line)


def _run_printed(command: str, *, env: dict) -> subprocess.CompletedProcess:
    e = os.environ.copy()
    e.update(env)
    e["PYTHONPATH"] = str(ROOT)
    e["PYTHONNOUSERSITE"] = "1"
    e.pop("CONTEXT_LEDGER_DATA", None)
    e.pop("PLUGIN_DATA", None)
    return subprocess.run(
        command,
        shell=True,
        cwd=str(ROOT),
        env=e,
        capture_output=True,
        text=True,
    )


class RepairCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()
        os.chmod(self.data, 0o700)
        self.env = {"HOME": str(self.home)}
        self.sha = hashlib.sha256((ROOT / "requirements.lock").read_bytes()).hexdigest()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _setup_init(self) -> None:
        setup = _boot(self.data, "setup", env=self.env)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        init = _boot(self.data, "init", ["--scope", "example-project", "--actor", "example-agent"], env=self.env)
        self.assertEqual(init.returncode, 0, init.stderr)

    def _doctor_ok(self) -> None:
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertTrue(_payload(doctor)["ok"])

    def test_unusable_runtime_setup_repair_rebuilds_and_doctor_ok(self) -> None:
        self._setup_init()
        py = self.data / "runtime" / self.sha / "bin" / "python"
        py.unlink()
        py.write_bytes(b"")
        os.chmod(py, 0o755)
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["reason"], "runtime_unusable")
        self.assertIn("setup --repair", err["remediation"])
        plain = _boot(self.data, "setup", env=self.env)
        self.assertNotEqual(_payload(plain).get("data", {}).get("reused"), True, plain.stderr)
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self.assertNotIn("Traceback", repair.stderr)
        self._doctor_ok()

    def test_lock_mismatch_setup_repair_rebuilds_and_doctor_ok(self) -> None:
        self._setup_init()
        ready = self.data / "runtime" / self.sha / ".ready"
        ready.write_text("0" * 64 + "\n", encoding="utf-8")
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["reason"], "runtime_lock_mismatch")
        self.assertIn("setup --repair", err["remediation"])
        plain = _boot(self.data, "setup", env=self.env)
        self.assertEqual(plain.returncode, 2, plain.stderr)
        self.assertNotIn("Traceback", plain.stderr)
        plain_err = _payload(plain)["error"]
        self.assertEqual(plain_err["code"], "UNAVAILABLE")
        self.assertIn("reason", plain_err)
        self.assertIn("setup --repair", plain_err["remediation"])
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self.assertNotEqual(_payload(repair)["error"]["code"] if _payload(repair).get("ok") is False else "", "INVALID_TRANSITION")
        self._doctor_ok()

    def test_binding_mode_printed_chmod_makes_doctor_ok(self) -> None:
        self._setup_init()
        binding = self.data / "binding.json"
        os.chmod(binding, 0o644)
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["check"], "ledger.open")
        self.assertIn("chmod 600", err["remediation"])
        self.assertIn("&&", err["remediation"])
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self._doctor_ok()

    def test_symlink_binding_printed_repair_makes_doctor_ok(self) -> None:
        self._setup_init()
        binding = self.data / "binding.json"
        binding.rename(self.data / "binding.real")
        binding.symlink_to("binding.real")
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertIn("symlink", err.get("message", ""))
        self.assertIn("rm ", err["remediation"])
        self.assertIn("chmod 600", err["remediation"])
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self.assertFalse(binding.is_symlink())
        self.assertEqual(binding.read_bytes(), (self.data / "binding.real").read_bytes())
        self._doctor_ok()

    def test_corrupt_binding_is_structured_and_restore_makes_doctor_ok(self) -> None:
        self._setup_init()
        binding = self.data / "binding.json"
        saved = binding.read_text(encoding="utf-8")
        binding.write_text("not-json\n", encoding="utf-8")
        os.chmod(binding, 0o600)
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        self.assertNotIn("Traceback", doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["code"], "UNAVAILABLE")
        self.assertEqual(err["reason"], "binding_corrupt")
        self.assertEqual(err["check"], "binding.parse")
        self.assertIn("runtime", err)
        self.assertIn("cp ", err["remediation"])
        self.assertIn(str(binding) + ".bak", err["remediation"])
        Path(str(binding) + ".bak").write_text(saved, encoding="utf-8")
        os.chmod(str(binding) + ".bak", 0o600)
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self._doctor_ok()

    def test_missing_binding_printed_init_makes_doctor_ok(self) -> None:
        setup = _boot(self.data, "setup", env=self.env)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["reason"], "binding_missing")
        self.assertIn("example-project", err["remediation"])
        self.assertNotIn(" SCOPE ", f" {err['remediation']} ")
        init = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(init.returncode, 0, init.stderr)
        self._doctor_ok()

    def test_missing_ledger_dir_is_structured_and_restore_makes_doctor_ok(self) -> None:
        self._setup_init()
        ledger = self.data / "ledger"
        shutil.copytree(ledger, Path(str(ledger) + ".bak"))
        shutil.rmtree(ledger)
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        self.assertNotIn("Traceback", doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["code"], "UNAVAILABLE")
        self.assertIn("reason", err)
        self.assertIn("check", err)
        self.assertIn("runtime", err)
        self.assertIn("cp -a ", err["remediation"])
        self.assertIn(str(ledger) + ".bak", err["remediation"])
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self._doctor_ok()

    def test_missing_sqlite_printed_repair_is_restore_not_doctor_rerun(self) -> None:
        self._setup_init()
        db = self.data / "ledger" / "ledger.sqlite3"
        shutil.copy2(db, Path(str(db) + ".bak"))
        db.unlink()
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["check"], "ledger.open")
        self.assertIn("cp ", err["remediation"])
        self.assertIn(str(db) + ".bak", err["remediation"])
        self.assertFalse(err["remediation"].endswith(" doctor") and "cp " not in err["remediation"])
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self._doctor_ok()

    def test_missing_binding_after_init_printed_restore_makes_doctor_ok(self) -> None:
        self._setup_init()
        binding = self.data / "binding.json"
        shutil.copy2(binding, Path(str(binding) + ".bak"))
        binding.unlink()
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["reason"], "binding_missing")
        self.assertIn(" bind ", f" {err['remediation']} ")
        self.assertNotIn(" init ", f" {err['remediation']} ")
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self._doctor_ok()

    def test_space_in_data_path_printed_chmod_makes_doctor_ok(self) -> None:
        self.data = Path(self.tmp.name) / "space dir"
        self.data.mkdir()
        os.chmod(self.data, 0o700)
        self._setup_init()
        binding = self.data / "binding.json"
        os.chmod(binding, 0o644)
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self._doctor_ok()

    def test_dangling_symlink_printed_restore_makes_doctor_ok(self) -> None:
        self._setup_init()
        binding = self.data / "binding.json"
        shutil.copy2(binding, Path(str(binding) + ".bak"))
        binding.unlink()
        binding.symlink_to("missing-target")
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertIn("symlink", err.get("message", ""))
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self._doctor_ok()

    def test_unreadable_binding_printed_chmod_makes_doctor_ok(self) -> None:
        self._setup_init()
        binding = self.data / "binding.json"
        os.chmod(binding, 0)
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["reason"], "binding_unreadable")
        self.assertIn("chmod 600", err["remediation"])
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self._doctor_ok()

    def test_missing_binding_after_custom_ledger_dir_binds_that_ledger(self) -> None:
        setup = _boot(self.data, "setup", env=self.env)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        custom = Path(self.tmp.name) / "custom-ledger"
        init = _boot(
            self.data,
            "init",
            ["--ledger-dir", str(custom), "--scope", "example-project", "--actor", "example-agent"],
            env=self.env,
        )
        self.assertEqual(init.returncode, 0, init.stderr)
        (self.data / "binding.json").unlink()
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["reason"], "binding_missing")
        self.assertIn(str(custom.resolve()), err["remediation"])
        self.assertNotIn(" init ", f" {err['remediation']} ")
        again = _boot(
            self.data,
            "init",
            ["--scope", "example-project", "--actor", "example-agent"],
            env=self.env,
        )
        self.assertEqual(again.returncode, 2, again.stderr)
        self.assertFalse((self.data / "ledger" / "ledger.sqlite3").exists())
        self.assertTrue((custom / "ledger.sqlite3").is_file())
        repair = _run_printed(err["remediation"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)
        self._doctor_ok()
        bound = json.loads((self.data / "binding.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(bound["ledger_dir"]).resolve(), custom.resolve())


if __name__ == "__main__":
    unittest.main()
