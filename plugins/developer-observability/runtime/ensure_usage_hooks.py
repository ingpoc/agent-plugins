"""Install durable harness hooks so usage capture keeps writing without a manual sync.

Root cause for Grok Build stopping after 2026-12-02: rows landed only from one
`grok-usage sync` batch; plugin-bundled SessionEnd/Stop hooks did not keep writing
(new sessions stayed discoverable and `grok usage` still worked). Durable hooks
under ~/.grok/hooks/ are the user's own hooks, which headless `grok -p` trusts,
and use an absolute launcher path so GROK_PLUGIN_ROOT is not required.

This module only merges developer-observability handlers; it never deletes foreign
hooks. Set DEVELOPER_OBSERVABILITY_ENSURE_HOOKS=0 to skip.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

MARKER = "developer-observability"
LAUNCHER_CANDIDATES = (
    Path.home() / ".agents/plugins/developer-observability/bin/developer-observability",
    Path.home() / ".cursor/plugins/local/developer-observability/bin/developer-observability",
)


def _launcher():
    for path in LAUNCHER_CANDIDATES:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    # Fall back to this checkout when tests run from a worktree.
    here = Path(__file__).resolve().parents[1] / "bin" / "developer-observability"
    if here.is_file():
        return here
    return LAUNCHER_CANDIDATES[0]


def _command(subcommand: str) -> str:
    launcher = _launcher()
    return f'"{launcher}" {subcommand}'


def grok_hook_document():
    command = _command("grok-hook")
    entry = {"hooks": [{"type": "command", "command": command, "timeout": 10}]}
    return {
        "hooks": {
            "Stop": [entry],
            "StopCancelled": [entry],
            "StopFailure": [entry],
            "SessionEnd": [entry],
            "SubagentStop": [entry],
        }
    }


def write_grok_hooks(home=None):
    root = Path(home or os.environ.get("HOME") or Path.home())
    hooks_dir = root / ".grok" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = hooks_dir / "developer-observability-usage.json"
    desired = json.dumps(grok_hook_document(), indent=2) + "\n"
    if path.is_file():
        try:
            if path.read_text() == desired:
                return path  # already correct — no rewrite, no mtime change
        except OSError:
            pass
    path.write_text(desired)
    os.chmod(path, 0o600)
    return path


def _is_ours(command: str) -> bool:
    """True for our durable hook commands (grok-hook or codex-hook) with MARKER in path."""
    if not isinstance(command, str) or MARKER not in command:
        return False
    return "grok-hook" in command or "codex-hook" in command


def _ours_only_group(group: dict) -> bool:
    handlers = group.get("hooks")
    if not isinstance(handlers, list) or not handlers:
        return False
    if group.get("matcher"):
        return False
    return all(
        isinstance(h, dict) and _is_ours(h.get("command", ""))
        for h in handlers
    )


def _count_ours_stop(document, command=None) -> int:
    hooks = document.get("hooks") if isinstance(document, dict) else None
    if not isinstance(hooks, dict):
        return 0
    groups = hooks.get("Stop") or []
    n = 0
    for group in groups:
        if not isinstance(group, dict):
            continue
        for h in group.get("hooks") or []:
            if not isinstance(h, dict):
                continue
            cmd = h.get("command", "")
            if not _is_ours(cmd):
                continue
            if command is not None and cmd != command:
                return -1  # ours present but wrong command string
            n += 1
    return n


def _codex_stop_already_correct(document, command) -> bool:
    """Exactly one matching ours Stop handler; duplicates or wrong command → False."""
    return _count_ours_stop(document, command) == 1


def _merge_codex_stop(document, command):
    """Keep foreign Stop groups; collapse ours-only duplicates to a single entry."""
    hooks = document.setdefault("hooks", {})
    groups = hooks.setdefault("Stop", [])
    ours = {"type": "command", "command": command, "timeout": 15}
    cleaned = []
    for group in groups:
        if not isinstance(group, dict):
            cleaned.append(group)
            continue
        handlers = group.get("hooks")
        if not isinstance(handlers, list):
            cleaned.append(group)
            continue
        # Drop exact duplicate groups that hold only our handler(s); one is appended below.
        if _ours_only_group(group):
            continue
        kept = [
            h for h in handlers
            if not (isinstance(h, dict) and _is_ours(h.get("command", "")))
        ]
        entry = dict(group)
        entry["hooks"] = kept
        # Preserve foreign groups (including empty stubs / matcher-only) unchanged aside from
        # stripping any mixed-in ours handlers.
        cleaned.append(entry)
    cleaned.append({"hooks": [ours]})
    hooks["Stop"] = cleaned
    return document


def write_codex_hooks(home=None):
    root = Path(home or os.environ.get("HOME") or Path.home())
    path = root / ".codex" / "hooks.json"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        document = json.loads(path.read_text()) if path.is_file() else {"hooks": {}}
    except (OSError, ValueError):
        document = {"hooks": {}}
    if not isinstance(document, dict):
        document = {"hooks": {}}
    command = _command("codex-hook")
    if path.is_file() and _codex_stop_already_correct(document, command):
        return path  # already correct — no rewrite, no mtime change
    document = _merge_codex_stop(document, command)
    path.write_text(json.dumps(document, indent=2) + "\n")
    os.chmod(path, 0o600)
    return path


SHIM_MARKER = "developer-observability cursor agent shim"


def _shim_script(real_agent: Path, launcher: Path, name: str) -> str:
    # Shell shim: headless -p/--print goes through cursor-shim for official usage; else exec real.
    return f'''#!/bin/sh
# {SHIM_MARKER} ({name})
set -eu
REAL="{real_agent}"
LAUNCHER="{launcher}"
if [ "${{DEVELOPER_OBSERVABILITY_CURSOR_CAPTURE:-}}" = "1" ]; then
  exec "$REAL" "$@"
fi
case " $* " in
  *" -p "*|*" --print "*) ;;
  *) exec "$REAL" "$@" ;;
esac
if [ ! -x "$LAUNCHER" ]; then
  exec "$REAL" "$@"
fi
exec "$LAUNCHER" cursor-shim --real "$REAL" -- "$@"
'''


def _resolve_real_agent(root: Path, bin_path: Path, shim_dir: Path, name: str):
    target_file = shim_dir / f"{name}.target"
    if bin_path.is_file() and not bin_path.is_symlink():
        try:
            text = bin_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            text = ""
        if SHIM_MARKER in text and target_file.is_file():
            saved = Path(target_file.read_text().strip())
            if saved.is_file():
                return saved
        if SHIM_MARKER not in text:
            return None  # foreign binary — leave alone
    if bin_path.is_symlink():
        try:
            return bin_path.resolve()
        except OSError:
            pass
    if target_file.is_file():
        saved = Path(target_file.read_text().strip())
        if saved.is_file():
            return saved
    versions = root / ".local/share/cursor-agent/versions"
    if versions.is_dir():
        for cand in sorted(versions.glob("*/cursor-agent"), reverse=True):
            if cand.is_file() and os.access(cand, os.X_OK):
                return cand
    return None


def write_cursor_agent_shim(home=None):
    """Install PATH shims so headless `agent -p` records official tokens automatically.

    Saves the real binary path under shims/agent.target and replaces ~/.local/bin/agent
    (and cursor-agent) when they currently point at the Cursor CLI. Set
    DEVELOPER_OBSERVABILITY_WRAP_AGENT=0 to skip.
    """
    if os.environ.get("DEVELOPER_OBSERVABILITY_WRAP_AGENT", "1") == "0":
        return {"status": "skipped"}
    root = Path(home or os.environ.get("HOME") or Path.home())
    shim_dir = root / ".local/share/developer-observability/shims"
    shim_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    bin_dir = root / ".local/bin"
    bin_dir.mkdir(parents=True, exist_ok=True, mode=0o755)
    launcher = _launcher()
    installed = {}
    for name in ("agent", "cursor-agent"):
        wrapper = bin_dir / name
        real = _resolve_real_agent(root, wrapper, shim_dir, name)
        if real is None:
            installed[name] = "left_untouched_or_missing"
            continue
        target_file = shim_dir / f"{name}.target"
        target_file.write_text(str(real) + "\n")
        os.chmod(target_file, 0o600)
        body = _shim_script(real, launcher, name)
        (shim_dir / name).write_text(body)
        os.chmod(shim_dir / name, 0o755)
        if wrapper.is_symlink() or wrapper.exists():
            wrapper.unlink()
        wrapper.write_text(body)
        os.chmod(wrapper, 0o755)
        installed[name] = str(real)
    return {"status": "ok", "shims": installed, "dir": str(shim_dir)}


def ensure(home=None, plugin_root=None):
    del plugin_root  # Cursor hooks stay portable in hooks/cursor-hooks.json.
    if os.environ.get("DEVELOPER_OBSERVABILITY_ENSURE_HOOKS", "1") == "0":
        return {"status": "skipped"}
    return {
        "status": "ok",
        "grok": str(write_grok_hooks(home)),
        "codex": str(write_codex_hooks(home)),
        "cursor_agent_shim": write_cursor_agent_shim(home),
        "launcher": str(_launcher()),
    }


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="developer-observability ensure-hooks")
    parser.add_argument("--home", default=None)
    parser.add_argument("--plugin-root", default=None)
    args = parser.parse_args(argv)
    print(json.dumps(ensure(home=args.home, plugin_root=args.plugin_root), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
