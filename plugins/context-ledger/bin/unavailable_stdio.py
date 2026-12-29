#!/usr/bin/env python3
"""MCP stdio that stays up and answers LEDGER_UNBOUND. No ledger, no token, no hang.

An unbound `serve` used to exit. Clients then restarted it (loading) and saw it die
(error). This process speaks initialize and tools/list, and every tools/call returns
LEDGER_UNBOUND immediately. It never creates a data directory or binding.json, and
it never opens a remote bridge.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

_BIN = Path(__file__).resolve().parent
ROOT = _BIN.parent
# bin/context_ledger.py hides the package when this script's directory is first on sys.path.
sys.path = [p for p in sys.path if os.path.abspath(p) != str(_BIN)]
sys.path.insert(0, str(ROOT))

from context_ledger import __version__  # noqa: E402
from context_ledger.contracts import LedgerError  # noqa: E402
from context_ledger.route import claimed_reason, known_reason  # noqa: E402
from context_ledger.unavailable import mcp_unavailable_body, unbound_body  # noqa: E402


def _tool_body() -> dict:
    if os.environ.get("CONTEXT_LEDGER_SERVE_STATE") == "unavailable":
        return mcp_unavailable_body()
    return unbound_body()

TOOLS = ("find", "get", "save", "record", "append_event", "browse")


def _write(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _arguments(message: dict) -> dict:
    params = message.get("params")
    args = params.get("arguments") if isinstance(params, dict) else None
    return args if isinstance(args, dict) else {}


def _caller(message: dict) -> str | None:
    actor = _arguments(message).get("actor")
    return actor if isinstance(actor, str) and actor else None


def _log(tool: str, started: float, path: str, reason: int | None, caller: str | None, state: str) -> None:
    ms = int((time.monotonic() - started) * 1000)
    sys.stderr.write(
        json.dumps(
            {
                "event": "attempt",
                "tool": tool,
                "caller": caller,
                "deadline_ms": 0,
                "ms": ms,
                "state": state,
                "outcome": state,
                "tokens": None,
                "path": path,
                "reason": reason,
                "escalate": None,
                "spawn": 1 if path == "helper" else 0,
                "doc_tokens": 0,
                "eligible": 1 if path == "direct" and tool == "find" else 0,
            },
            sort_keys=True,
        )
        + "\n"
    )
    sys.stderr.flush()


def _unbound(req_id: object, tool: str, started: float, path: str, reason: int | None, caller: str | None) -> None:
    body = _tool_body()
    _log(tool, started, path, reason, caller, "unavailable")
    _write(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(body)}],
                "isError": True,
            },
        }
    )


def _handle(message: dict) -> None:
    method = message.get("method")
    req_id = message.get("id")
    if method == "initialize":
        _write(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "context-ledger", "version": __version__},
                },
            }
        )
        return
    if method == "notifications/initialized" or req_id is None:
        return
    if method == "ping":
        _write({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return
    if method == "tools/list":
        _write(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": [
                        {
                            "name": name,
                            "description": "Unavailable until the ledger has a local binding.",
                            "inputSchema": {"type": "object"},
                        }
                        for name in TOOLS
                    ]
                },
            }
        )
        return
    started = time.monotonic()
    caller = _caller(message)
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    tool = params.get("name") if isinstance(params.get("name"), str) else (method or "unknown")
    try:
        claimed = claimed_reason(_arguments(message))
    except LedgerError:
        _log(tool, started, "direct", None, caller, "error")
        _write(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "reason is no_local_reach, many_records, conflict, or reworded_empty"},
            }
        )
        return
    if claimed not in (None, "no_local_reach"):
        _log(tool, started, "direct", None, caller, "error")
        _write(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "reason does not match this find"},
            }
        )
        return
    path, reason = ("helper", known_reason("no_local_reach")) if claimed == "no_local_reach" else ("direct", None)
    _unbound(req_id, tool, started, path, reason, caller)


def main() -> int:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            sys.stderr.write(json.dumps({"ok": False, "error": {"code": "PARSE_ERROR", "retryable": False}}) + "\n")
            continue
        if isinstance(message, dict):
            _handle(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
