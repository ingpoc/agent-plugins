#!/usr/bin/env python3
"""Scan MCP serve output for host-path leaks. Exit 1 on any leak or early serve death.

Scratch tempfile only. Does not open the live ledger.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOOT = ROOT / "bin" / "context_ledger.py"
LAUNCHER = ROOT / "bin" / "context-ledger-mcp"
FIND = (
    '{"jsonrpc":"2.0","id":1,"method":"initialize","params":'
    '{"protocolVersion":"2024-11-05","capabilities":{},'
    '"clientInfo":{"name":"mcp-scan","version":"0"}}}\n'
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
    env.pop("CONTEXT_LEDGER_SERVE_STATE", None)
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


def _lock_sha() -> str:
    return hashlib.sha256((ROOT / "requirements.lock").read_bytes()).hexdigest()


def _prepare(data: Path) -> None:
    data.mkdir()
    os.chmod(data, 0o700)
    setup = _boot(data, "setup")
    if setup.returncode != 0:
        raise SystemExit(f"setup failed: {setup.stderr}")
    init = _boot(data, "init", ["--scope", "example-project", "--actor", "example-agent"])
    if init.returncode != 0:
        raise SystemExit(f"init failed: {init.stderr}")


def _corrupt(data: Path) -> None:
    binding = data / "binding.json"
    binding.write_text("not-json\n", encoding="utf-8")
    os.chmod(binding, 0o600)


def _mismatch(data: Path) -> None:
    ready = data / "runtime" / _lock_sha() / ".ready"
    ready.write_text("0" * 64 + "\n", encoding="utf-8")


def _unusable(data: Path) -> None:
    py = data / "runtime" / _lock_sha() / "bin" / "python"
    py.unlink()
    py.write_bytes(b"")
    os.chmod(py, 0o755)


def _needles(data: Path) -> list[str]:
    sha = _lock_sha()
    runtime = data / "runtime" / sha
    return [
        str(data),
        str(data / "binding.json"),
        str(data / "ledger"),
        str(runtime),
        str(runtime / "bin" / "python"),
        "binding.json",
        "ledger.sqlite3",
        str(ROOT),
    ]


def _check(label: str, proc: subprocess.CompletedProcess[str], data: Path) -> list[str]:
    failures: list[str] = []
    blob = proc.stdout + proc.stderr
    if proc.returncode != 0:
        failures.append(f"{label}: serve exit {proc.returncode}")
    for needle in _needles(data):
        if needle in blob:
            failures.append(f"{label}: leaked {needle}")
    if "LEDGER_UNAVAILABLE" not in proc.stdout:
        failures.append(f"{label}: missing LEDGER_UNAVAILABLE")
    if "remediation" in proc.stderr or '"runtime"' in proc.stderr:
        failures.append(f"{label}: owner diagnostics on serve stderr")
    try:
        lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        find = next(item for item in lines if item.get("id") == 2)
        body = json.loads(find["result"]["content"][0]["text"])
    except (StopIteration, KeyError, json.JSONDecodeError, TypeError) as exc:
        failures.append(f"{label}: find response unreadable ({exc})")
        return failures
    if body.get("code") != "LEDGER_UNAVAILABLE":
        failures.append(f"{label}: find code {body.get('code')!r}")
    return failures


def scan() -> int:
    cases = (("corrupt", _corrupt), ("mismatch", _mismatch), ("unusable", _unusable))
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        for name, mutate in cases:
            data = home / name
            _prepare(data)
            mutate(data)
            for kind, argv in (
                ("mcp", [str(LAUNCHER), "--data", str(data), "serve"]),
                ("boot", [sys.executable, str(BOOT), "--data", str(data), "serve"]),
            ):
                failures.extend(_check(f"{kind}-{name}", _serve(argv, home), data))
    if failures:
        sys.stderr.write("\n".join(failures) + "\n")
        return 1
    sys.stdout.write("mcp_scan ok\n")
    return 0


if __name__ == "__main__":
    sys.exit(scan())
