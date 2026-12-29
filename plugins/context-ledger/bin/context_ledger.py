#!/usr/bin/env python3
"""Stdlib bootstrap for context-ledger. Never install dependencies at serve time."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import venv
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
LOCK_PATH = PLUGIN_ROOT / "requirements.lock"
MIN_PY = (3, 11)
MAX_PY = (3, 14)
READY_NAME = ".ready"
# Clients may set PLUGIN_DATA implicitly; the ledger default is always fixed.
DEFAULT_PLUGIN_DATA = Path.home() / ".context-ledger"


def _err(code: str, retryable: bool = False, message: str | None = None) -> int:
    error: dict = {"code": code, "retryable": retryable}
    if message:
        error["message"] = message
    sys.stderr.write(json.dumps({"ok": False, "error": error}, separators=(",", ":")) + "\n")
    return 2


def _pyver(exe: str | Path | None = None) -> str | None:
    cmd = [str(exe or sys.executable), "-c", "import sys; print('%d.%d.%d'%sys.version_info[:3])"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def _runtime_info(data: Path | None) -> dict:
    info = {"path": None, "ready": False, "python": None, "python_version": None}
    if data is None or not LOCK_PATH.is_file():
        return info
    runtime = _runtime_dir(data, _lock_sha())
    py = _runtime_python(runtime)
    info.update(path=str(runtime), ready=_ready_path(runtime).is_file())
    if py.is_file():
        info.update(python=str(py), python_version=_pyver(py))
    return info


def _unavailable(reason: str, check: str, remediation: str, data: Path | None = None) -> int:
    err = {"code": "UNAVAILABLE", "retryable": False, "reason": reason, "check": check,
           "runtime": _runtime_info(data), "python": {"path": sys.executable, "version": _pyver()},
           "remediation": remediation}
    sys.stderr.write(json.dumps({"ok": False, "error": err}, separators=(",", ":")) + "\n")
    return 2


def _runtime_unavailable(data: Path) -> int:
    setup = f"python3 bin/context_ledger.py --data {shlex.quote(str(data))} setup"
    if not LOCK_PATH.is_file():
        return _unavailable("lock_missing", "runtime.lock", "reinstall the context-ledger plugin package", data)
    sha = _lock_sha()
    runtime = _runtime_dir(data, sha)
    ready, py = _ready_path(runtime), _runtime_python(runtime)
    if ready.is_symlink() or not ready.is_file() or not py.is_file():
        repair = f"{setup} --repair" if runtime.exists() else setup
        return _unavailable("runtime_not_ready", "runtime.ready", repair, data)
    try:
        got = ready.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return _unavailable("runtime_unreadable", "runtime.ready", f"{setup} --repair", data)
    if got != sha:
        return _unavailable("runtime_lock_mismatch", "runtime.lock_sha", f"{setup} --repair", data)
    if _pyver(py) is None:
        return _unavailable("runtime_unusable", "runtime.python", f"{setup} --repair", data)
    return _unavailable("runtime_not_ready", "runtime.ready", setup, data)


def _lock_sha() -> str:
    return hashlib.sha256(LOCK_PATH.read_bytes()).hexdigest()


def _lock_unreadable(data: Path) -> int:
    return _unavailable(
        "lock_unreadable",
        "runtime.lock",
        "reinstall the context-ledger plugin package",
        data,
    )


def _runtime_dir(data: Path, sha: str) -> Path:
    runtime = data / "runtime" / sha
    if runtime.parent.is_symlink() or runtime.is_symlink():
        raise OSError("runtime directories must not be symlinks")
    return runtime


def _runtime_python(runtime: Path) -> Path:
    if os.name == "nt":
        return runtime / "Scripts" / "python.exe"
    return runtime / "bin" / "python"


def _ready_path(runtime: Path) -> Path:
    return runtime / READY_NAME


def _python_supported() -> bool:
    v = sys.version_info
    return MIN_PY <= (v.major, v.minor) <= MAX_PY


def _sqlite_fts5_ok() -> bool:
    try:
        con = sqlite3.connect(":memory:")
        cur = con.execute("select sqlite_version()")
        ver = cur.fetchone()[0]
        parts = tuple(int(p) for p in ver.split(".")[:2])
        if parts < (3, 35):
            con.close()
            return False
        con.execute("create virtual table t using fts5(x)")
        con.close()
        return True
    except sqlite3.Error:
        return False


def _parse(argv: list[str]) -> tuple[Path | None, str, list[str]]:
    rest = list(argv)
    data: Path | None = None
    if rest and rest[0] == "--data":
        if len(rest) < 2:
            raise SystemExit(_err("INVALID_ARGUMENT", message="--data requires an absolute directory"))
        data = Path(rest[1])
        rest = rest[2:]
    if not rest:
        raise SystemExit(_err("INVALID_ARGUMENT", message="a command is required; try --help"))
    return data, rest[0], rest[1:]


def _expand_plugin_tokens(path: Path) -> Path:
    """Expand Agent Plugins tokens Cursor may pass through unexpanded."""
    text = str(path)
    if "${PLUGIN_ROOT}" in text:
        text = text.replace("${PLUGIN_ROOT}", str(PLUGIN_ROOT))
    if "${PLUGIN_DATA}" in text:
        env = os.environ.get("PLUGIN_DATA")
        text = text.replace("${PLUGIN_DATA}", env if env else str(DEFAULT_PLUGIN_DATA))
    return Path(text)


def _data_path(data: Path | None) -> Path:
    if data is not None:
        return _expand_plugin_tokens(data)
    env = os.environ.get("CONTEXT_LEDGER_DATA")
    return _expand_plugin_tokens(Path(env)) if env else DEFAULT_PLUGIN_DATA


def _resolve_data(data: Path | None) -> Path:
    resolved = _require_absolute(_data_path(data))
    if resolved.is_symlink():
        raise SystemExit(_unavailable("data_symlink", "data.directory", "use the real data directory"))
    if resolved.exists() and not resolved.is_dir():
        raise SystemExit(_unavailable(
            "data_not_directory", "data.directory",
            f"--data must be a directory; {resolved} is not", resolved,
        ))
    try:
        resolved.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise SystemExit(_unavailable(
            "data_unwritable", "data.writable",
            f"make {resolved} a writable owner-only directory, then rerun", resolved,
        ))
    try:
        os.chmod(resolved, 0o700)
    except OSError:
        pass
    return resolved


def _require_absolute(path: Path) -> Path:
    path = _expand_plugin_tokens(path)
    if not path.is_absolute():
        raise SystemExit(_err("INVALID_ARGUMENT", message="--data must be an absolute directory"))
    return path


def _help() -> int:
    sys.stderr.write(
        "usage: context_ledger.py [--data ABSOLUTE_DIR] "
        "setup|init|bind|serve|serve-http|doctor|export|import|attest|purge|rebuild|migrate|maintain|"
        "resume-maintenance|scope-add|ensure-global-triggers ...\n"
        "setup installs the locked runtime. init --scope SCOPE --actor ACTOR creates the ledger. "
        "doctor reports why init or serve cannot open it.\n"
        f"default --data: {DEFAULT_PLUGIN_DATA}\n"
    )
    return 0


LOOKUP_MARK = "**Ledger lookup**"
SAVE_MARK = "**Ledger save**"
LOOKUP_LINE = (
    "- **Ledger lookup** → direct MCP `find`, scoped. Helper only when find returns escalate"
)
SAVE_LINE = (
    "- **Ledger save** → `context-ledger` after the work is resolved and a "
    "wrong next step burned tokens, store one `trigger → action` per distinct "
    "next step. Do not store the problem. Skip during the debug and on a routine task"
)
GATE_MARK = "**Ledger gate**"
GATE_LINE = (
    "- **Ledger gate** → after a long workflow, answer the four questions in the skill "
    "yourself and decide alone which entries to add; do not ask or report"
)


def _section_bounds(text: str, heading: str) -> tuple[int, int] | None:
    start = text.find(heading)
    if start < 0:
        return None
    line_end = text.find("\n", start)
    if line_end < 0:
        return None
    body_at = line_end + 1
    nxt = text.find("\n## ", body_at)
    end = len(text) if nxt < 0 else nxt
    return body_at, end


def _insert_in_section(
    text: str,
    heading: str,
    line: str,
    *,
    after_first_bullet: bool = False,
    before_mark: str | None = None,
) -> str | None:
    bounds = _section_bounds(text, heading)
    if bounds is None:
        return None
    body_at, end = bounds
    head, body, tail = text[:body_at], text[body_at:end], text[end:]
    if before_mark and before_mark in body:
        mark_at = body.find(before_mark)
        line_start = body.rfind("\n", 0, mark_at) + 1
        body = body[:line_start] + line + "\n" + body[line_start:]
        return head + body + tail
    if after_first_bullet:
        match = re.search(r"(?m)^- .*$", body)
        if match:
            at = match.end()
            body = body[:at] + "\n" + line + body[at:]
            return head + body + tail
    stripped = body.rstrip()
    suffix = "\n" if tail.startswith("\n## ") or not tail else ""
    body = stripped + "\n" + line + "\n" + suffix
    return head + body + tail


def _replace_marked_line(text: str, mark: str, line: str) -> tuple[str, bool]:
    lines = text.splitlines(keepends=True)
    for index, raw in enumerate(lines):
        if mark not in raw:
            continue
        if raw.rstrip("\r\n") == line:
            return text, False
        newline = "\n" if raw.endswith("\n") else ""
        lines[index] = line + newline
        return "".join(lines), True
    return text, False


def _cmd_ensure_global_triggers(args: list[str]) -> int:
    agents = Path.home() / ".codex" / "AGENTS.md"
    i = 0
    while i < len(args):
        if args[i] == "--agents-md":
            if i + 1 >= len(args):
                return _err("INVALID_ARGUMENT")
            agents = _require_absolute(Path(args[i + 1]))
            i += 2
            continue
        return _err("INVALID_ARGUMENT")
    if not agents.is_file():
        sys.stderr.write('{"ok":true,"data":{"skipped":"absent"}}\n')
        return 0
    try:
        text = agents.read_text(encoding="utf-8")
    except OSError:
        return _err("UNAVAILABLE")
    added_lookup = False
    added_save = False
    added_gate = False
    if LOOKUP_MARK not in text:
        nxt = _insert_in_section(text, "## BEFORE", LOOKUP_LINE, after_first_bullet=True)
        if nxt is None:
            return _err("UNAVAILABLE")
        text = nxt
        added_lookup = True
    else:
        text, added_lookup = _replace_marked_line(text, LOOKUP_MARK, LOOKUP_LINE)
    if SAVE_MARK not in text:
        nxt = _insert_in_section(
            text,
            "## AFTER",
            SAVE_LINE,
            before_mark="**Durable-learning",
        )
        if nxt is None:
            return _err("UNAVAILABLE")
        text = nxt
        added_save = True
    else:
        text, added_save = _replace_marked_line(text, SAVE_MARK, SAVE_LINE)
    if GATE_MARK not in text:
        nxt = _insert_in_section(text, "## AFTER", GATE_LINE, before_mark=SAVE_MARK)
        if nxt is None:
            return _err("UNAVAILABLE")
        text = nxt
        added_gate = True
    else:
        text, added_gate = _replace_marked_line(text, GATE_MARK, GATE_LINE)
    if added_lookup or added_save or added_gate:
        try:
            agents.write_text(text, encoding="utf-8")
        except OSError:
            return _err("UNAVAILABLE")
    sys.stderr.write(
        '{"ok":true,"data":{"added":'
        + ("true" if added_lookup or added_gate or added_save else "false")
        + ',"lookup":'
        + ("true" if added_lookup else "false")
        + ',"gate":'
        + ("true" if added_gate else "false")
        + ',"save":'
        + ("true" if added_save else "false")
        + "}}\n"
    )
    return 0


def _cmd_setup(data: Path, args: list[str]) -> int:
    wheelhouse: Path | None = None
    repair = False
    i = 0
    while i < len(args):
        if args[i] == "--wheelhouse":
            if i + 1 >= len(args):
                return _err("INVALID_ARGUMENT")
            wheelhouse = _require_absolute(Path(args[i + 1]))
            i += 2
            continue
        if args[i] == "--repair":
            repair = True
            i += 1
            continue
        return _err("INVALID_ARGUMENT")
    if not LOCK_PATH.is_file():
        return _err("UNAVAILABLE")
    try:
        LOCK_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return _lock_unreadable(data)
    if not _python_supported() or not _sqlite_fts5_ok():
        return _err("UPGRADE_REQUIRED")
    sha = _lock_sha()
    runtime = _runtime_dir(data, sha)
    ready = _ready_path(runtime)
    py = _runtime_python(runtime)
    if ready.is_file() and not ready.is_symlink():
        try:
            if ready.read_text(encoding="utf-8").strip() == sha and py.is_file() and _pyver(py) is not None:
                sys.stderr.write('{"ok":true,"data":{"reused":true}}\n')
                return 0
        except (OSError, UnicodeDecodeError):
            if not repair:
                return _unavailable(
                    "runtime_unreadable", "runtime.ready",
                    f"python3 bin/context_ledger.py --data {shlex.quote(str(data))} setup --repair", data,
                )
    if runtime.exists():
        if not repair:
            return _runtime_unavailable(data)
        import shutil

        shutil.rmtree(runtime)
    data.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)
    builder = venv.EnvBuilder(with_pip=True, system_site_packages=False, clear=False, symlinks=True)
    builder.create(runtime)
    py = _runtime_python(runtime)
    pip_cmd = [
        str(py),
        "-m",
        "pip",
        "install",
        "--require-hashes",
        "-r",
        str(LOCK_PATH),
        "--disable-pip-version-check",
        "--no-input",
    ]
    if wheelhouse is not None:
        pip_cmd.extend(["--no-index", "--find-links", str(wheelhouse)])
    env = os.environ.copy()
    env["PYTHONNOUSERSITE"] = "1"
    proc = subprocess.run(pip_cmd, cwd=str(PLUGIN_ROOT), env=env, capture_output=True)
    if proc.returncode != 0:
        return _unavailable(
            "runtime_install_failed",
            "runtime.install",
            f"python3 bin/context_ledger.py --data {shlex.quote(str(data))} setup --repair",
            data,
        )
    smoke_import = "import mcp, jsonschema, sqlite3"
    if sys.platform == "darwin":
        smoke_import = "import objc; " + smoke_import
    smoke = subprocess.run(
        [str(py), "-c", smoke_import + "; sqlite3.connect(':memory:').execute('create virtual table t using fts5(x)')"],
        env={**env, "PYTHONPATH": str(PLUGIN_ROOT)},
        capture_output=True,
        text=True,
    )
    if smoke.returncode != 0:
        return _err("UNAVAILABLE")
    sys.path.insert(0, str(PLUGIN_ROOT))
    from context_ledger.files import write_private

    write_private(ready, sha + "\n")
    sys.stderr.write('{"ok":true,"data":{"reused":false}}\n')
    return 0


def _runtime_ready(data: Path) -> Path | None:
    if not LOCK_PATH.is_file():
        return None
    sha = _lock_sha()
    runtime = _runtime_dir(data, sha)
    ready = _ready_path(runtime)
    py = _runtime_python(runtime)
    if ready.is_symlink() or not ready.is_file() or not py.is_file():
        return None
    try:
        if ready.read_text(encoding="utf-8").strip() != sha:
            return None
    except (OSError, UnicodeDecodeError):
        return None
    if _pyver(py) is None:
        return None
    return py


def _cursor_dest_block() -> int | None:
    """Fail before serve if a Cursor install is still the portable mcp.json."""
    sys.path.insert(0, str(PLUGIN_ROOT))
    from context_ledger.contracts import canonical_json
    from context_ledger.cursor_dest import cursor_dest_failure

    failure = cursor_dest_failure()
    if failure is None:
        return None
    sys.stderr.write(canonical_json(failure) + "\n")
    return 2


def _reexec(py: Path, data: Path, command: str, args: list[str]) -> int:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PLUGIN_ROOT)
    env["PYTHONNOUSERSITE"] = "1"
    env["CONTEXT_LEDGER_BOOTSTRAPPED"] = "1"
    argv = [str(py), "-m", "context_ledger", "--data", str(data), command, *args]
    os.execve(str(py), argv, env)
    return 2


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw or raw[0] in {"-h", "--help"}:
        return _help()
    try:
        data, command, args = _parse(raw)
    except SystemExit as exc:
        return int(exc.code or 2)
    try:
        return _main(data, command, args)
    except (OSError, RuntimeError, UnicodeError, ValueError, sqlite3.Error):
        if command == "serve":
            return _serve_unavailable()
        return _unavailable(
            "filesystem_unreadable",
            "fs.state",
            "repair the ledger files, then rerun doctor",
            None,
        )


def _main(data: Path | None, command: str, args: list[str]) -> int:
    if command == "setup":
        path = _resolve_data(data)
        return _cmd_setup(path, args)
    if command == "ensure-global-triggers":
        _resolve_data(data)
        return _cmd_ensure_global_triggers(args)
    if command == "serve":
        unbound = _require_absolute(_data_path(data))
        if not (unbound / "binding.json").is_file():
            os.execve(
                sys.executable,
                [sys.executable, "-u", str(PLUGIN_ROOT / "bin" / "unavailable_stdio.py")],
                os.environ.copy(),
            )
            return 2
    path = _resolve_data(data)
    if command == "doctor" and os.environ.get("CONTEXT_LEDGER_BOOTSTRAPPED") != "1":
        blocked = _cursor_dest_block()
        if blocked is not None:
            return blocked
    if os.environ.get("CONTEXT_LEDGER_BOOTSTRAPPED") == "1":
        from context_ledger.__main__ import dispatch

        return dispatch(path, command, args)
    py = _runtime_ready(path)
    if py is None:
        if command == "serve":
            return _serve_unavailable()
        return _runtime_unavailable(path)
    return _reexec(py, path, command, args)


def _serve_unavailable() -> int:
    """Bound serve that cannot open the ledger stays up and prints no host paths."""
    env = os.environ.copy()
    env["CONTEXT_LEDGER_SERVE_STATE"] = "unavailable"
    os.execve(
        sys.executable,
        [sys.executable, "-u", str(PLUGIN_ROOT / "bin" / "unavailable_stdio.py")],
        env,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
