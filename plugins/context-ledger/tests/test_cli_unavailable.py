"""Owner CLI UNAVAILABLE reasons, init/help errors, and find scope match.

Scratch tempfile data only. HOME is redirected away from any live ledger.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOOT = ROOT / "bin" / "context_ledger.py"
sys.path.insert(0, str(ROOT))

from context_ledger.contracts import canonical_json  # noqa: E402
from context_ledger.store import Store, init_ledger, load_binding  # noqa: E402
from context_ledger.contracts import LedgerError  # noqa: E402
from context_ledger.__main__ import dispatch  # noqa: E402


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


class UnavailableCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()
        os.chmod(self.data, 0o700)
        self.env = {"HOME": str(self.home)}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_help_names_setup_init_and_doctor(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(BOOT), "--help"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            env={**os.environ, **self.env},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("setup", proc.stderr)
        self.assertIn("init --scope SCOPE --actor ACTOR", proc.stderr)
        self.assertIn("doctor", proc.stderr)

    def test_init_and_doctor_without_runtime_name_the_failing_check(self) -> None:
        for command, extra in (("doctor", None), ("init", ["--scope", "example-project", "--actor", "example-agent"])):
            proc = _boot(self.data, command, extra, env=self.env)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            err = _payload(proc)["error"]
            self.assertEqual(err["code"], "UNAVAILABLE")
            self.assertIs(err["retryable"], False)
            self.assertEqual(err["reason"], "runtime_not_ready")
            self.assertEqual(err["check"], "runtime.ready")
            self.assertIn("setup", err["remediation"])
            self.assertIn("path", err["runtime"])
            self.assertIn("python_version", err["runtime"])
            self.assertEqual(err["python"]["version"].count("."), 2)
            blob = json.dumps(err)
            self.assertNotIn("TOKEN", blob)
            self.assertNotIn("CONTEXT_LEDGER_MCP", blob)

    def test_bad_runtime_ready_mismatch_is_named(self) -> None:
        import hashlib

        sha = hashlib.sha256((ROOT / "requirements.lock").read_bytes()).hexdigest()
        runtime = self.data / "runtime" / sha
        runtime.mkdir(parents=True)
        (runtime / ".ready").write_text("0" * 64 + "\n", encoding="utf-8")
        bindir = runtime / ("Scripts" if os.name == "nt" else "bin")
        bindir.mkdir()
        py = bindir / ("python.exe" if os.name == "nt" else "python")
        py.write_text("", encoding="utf-8")
        os.chmod(py, 0o755)
        proc = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        err = _payload(proc)["error"]
        self.assertEqual(err["reason"], "runtime_lock_mismatch")
        self.assertEqual(err["check"], "runtime.lock_sha")
        self.assertTrue(err["runtime"]["ready"])
        self.assertIn("setup", err["remediation"])

    def test_unwritable_data_dir_is_structured(self) -> None:
        parent = Path(self.tmp.name) / "ro"
        parent.mkdir()
        os.chmod(parent, 0o555)
        target = parent / "data"
        try:
            proc = _boot(target, "doctor", env=self.env)
        finally:
            os.chmod(parent, 0o755)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        err = _payload(proc)["error"]
        self.assertEqual(err["code"], "UNAVAILABLE")
        self.assertEqual(err["reason"], "data_unwritable")
        self.assertEqual(err["check"], "data.writable")
        self.assertIn("writable", err["remediation"])

    def test_data_path_that_is_a_file_is_structured(self) -> None:
        target = Path(self.tmp.name) / "not-a-dir"
        target.write_text("x", encoding="utf-8")
        proc = _boot(target, "init", ["--scope", "example-project", "--actor", "example-agent"], env=self.env)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        err = _payload(proc)["error"]
        self.assertEqual(err["reason"], "data_not_directory")
        self.assertEqual(err["check"], "data.directory")

    def test_relative_data_is_invalid_argument_with_message(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(BOOT), "--data", "relative-ledger", "doctor"],
            cwd=str(ROOT),
            env={**os.environ, **self.env, "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        err = _payload(proc)["error"]
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        self.assertIn("absolute", err["message"])

    def test_missing_binding_names_init_remediation(self) -> None:
        with self.assertRaises(LedgerError) as ctx:
            load_binding(self.data)
        self.assertEqual(ctx.exception.code, "UNAVAILABLE")
        self.assertIs(ctx.exception.retryable, False)
        self.assertEqual(ctx.exception.details["reason"], "binding_missing")
        self.assertEqual(ctx.exception.details["check"], "binding.present")
        self.assertIn("init --scope", ctx.exception.details["remediation"])
        self.assertIn("python_version", ctx.exception.details["runtime"])

    def test_init_missing_scope_names_the_flag(self) -> None:
        from io import StringIO
        from unittest.mock import patch

        buf = StringIO()
        with patch("context_ledger.__main__.sys.stderr", buf):
            code = dispatch(self.data, "init", ["--actor", "example-agent"])
        self.assertEqual(code, 2)
        err = json.loads(buf.getvalue())["error"]
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        self.assertIn("--scope", err["message"])

    def _setup_init(self) -> None:
        setup = _boot(self.data, "setup", env=self.env)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        init = _boot(self.data, "init", ["--scope", "example-project", "--actor", "example-agent"], env=self.env)
        self.assertEqual(init.returncode, 0, init.stderr)

    def test_bound_doctor_symlink_names_the_open_check(self) -> None:
        self._setup_init()
        binding = self.data / "binding.json"
        binding.rename(self.data / "binding.real")
        binding.symlink_to("binding.real")
        proc = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        err = _payload(proc)["error"]
        self.assertEqual(err["code"], "UNAVAILABLE")
        self.assertIn("reason", err)
        self.assertEqual(err["check"], "ledger.open")
        self.assertIn("runtime", err)
        self.assertIn("remediation", err)
        self.assertIn("symlink", err.get("message", ""))

    def test_init_scope_flag_without_value_names_the_flag(self) -> None:
        setup = _boot(self.data, "setup", env=self.env)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        proc = _boot(self.data, "init", ["--scope"], env=self.env)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        err = _payload(proc)["error"]
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        self.assertIn("--scope", err["message"])

    def test_unusable_runtime_python_is_named(self) -> None:
        setup = _boot(self.data, "setup", env=self.env)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        import hashlib

        sha = hashlib.sha256((ROOT / "requirements.lock").read_bytes()).hexdigest()
        py = self.data / "runtime" / sha / "bin" / "python"
        py.unlink()
        py.write_bytes(b"")
        os.chmod(py, 0o755)
        proc = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        err = _payload(proc)["error"]
        self.assertEqual(err["reason"], "runtime_unusable")
        self.assertEqual(err["check"], "runtime.python")
        self.assertIn("setup", err["remediation"])

    def test_unreadable_ready_setup_repair_rebuilds(self) -> None:
        setup = _boot(self.data, "setup", env=self.env)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        import hashlib

        sha = hashlib.sha256((ROOT / "requirements.lock").read_bytes()).hexdigest()
        ready = self.data / "runtime" / sha / ".ready"
        os.chmod(ready, 0)
        doctor = _boot(self.data, "doctor", env=self.env)
        self.assertEqual(doctor.returncode, 2, doctor.stderr)
        err = _payload(doctor)["error"]
        self.assertEqual(err["reason"], "runtime_unreadable")
        self.assertIn("setup --repair", err["remediation"])
        repair = _boot(self.data, "setup", ["--repair"], env=self.env)
        self.assertEqual(repair.returncode, 0, repair.stderr)


class FindScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir(mode=0o700)
        init_ledger(self.data, None, "scope-test", "tester")
        self.store = Store(self.data, actor_channel="agent")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _save(self, summary: str, scope: str, entities: list[str]) -> str:
        return self.store.record(
            {
                "request_id": str(uuid.uuid4()),
                "occurred_at": None,
                "body": {
                    "kind": "decision",
                    "summary": summary,
                    "situation": summary,
                    "action": summary,
                    "rationale": "because the scoped rule holds",
                    "constraints": [],
                    "applicability": "a lasting rule",
                    "entities": entities,
                    "evidence": [],
                    "sensitivity": "model_safe",
                    "approval": {"state": "none", "authority_ref": None},
                    "scope": scope,
                },
                "outcome": {"status": "pending", "note": "", "evidence": []},
            },
            mcp=True,
        )["decision_id"]

    def test_find_hits_name_matched_scope_and_why(self) -> None:
        fleet = self._save("Comet lease rule for any agent", "fleet", ["comet"])
        project = self._save("Alpha deploy uses a blue green switch", "project:alpha", ["alpha"])
        caller = {"project": "alpha", "tools": []}
        fleet_hit = self.store.find(
            {"query": "comet lease rule for any agent", "entities": [], "caller_scope": caller},
            mcp=True,
        )["matches"][0]
        self.assertEqual(fleet_hit["decision_id"], fleet)
        self.assertEqual(fleet_hit["scope"], "fleet")
        self.assertIn("fleet", fleet_hit["scope_why"])
        project_hit = self.store.find(
            {"query": "alpha deploy uses a blue green switch", "entities": [], "caller_scope": caller},
            mcp=True,
        )["matches"][0]
        self.assertEqual(project_hit["decision_id"], project)
        self.assertEqual(project_hit["scope"], "project:alpha")
        self.assertIn("project:alpha", project_hit["scope_why"])
        bare = self.store.find(
            {"query": "comet lease rule for any agent", "entities": []},
            mcp=True,
        )["matches"][0]
        self.assertEqual(bare["scope"], "fleet")
        self.assertIn("no caller_scope", bare["scope_why"])
        packed = self.store.find(
            {"query": "comet lease rule for any agent", "entities": [], "caller_scope": caller},
            mcp=True,
        )
        self.assertLessEqual(len(canonical_json(packed).encode("utf-8")), 1200)


if __name__ == "__main__":
    unittest.main()
