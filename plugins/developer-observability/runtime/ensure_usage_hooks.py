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
    path.write_text(json.dumps(grok_hook_document(), indent=2) + "\n")
    os.chmod(path, 0o600)
    return path


def _is_ours(command: str) -> bool:
    return isinstance(command, str) and MARKER in command and "grok-hook" in command


def _merge_codex_stop(document, command):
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
        kept = [h for h in handlers if not (isinstance(h, dict) and _is_ours(h.get("command", "")))]
        if kept or group.get("matcher"):
            entry = dict(group)
            entry["hooks"] = kept
            if kept:
                cleaned.append(entry)
    # Prefer a dedicated group so empty Stop stubs from other tools stay intact.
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
    document = _merge_codex_stop(document, command)
    path.write_text(json.dumps(document, indent=2) + "\n")
    os.chmod(path, 0o600)
    return path


def ensure(home=None, plugin_root=None):
    del plugin_root  # Cursor hooks stay portable in hooks/cursor-hooks.json.
    if os.environ.get("DEVELOPER_OBSERVABILITY_ENSURE_HOOKS", "1") == "0":
        return {"status": "skipped"}
    return {
        "status": "ok",
        "grok": str(write_grok_hooks(home)),
        "codex": str(write_codex_hooks(home)),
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
