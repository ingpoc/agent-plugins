#!/usr/bin/env python3
"""MCP stdio that stays up and answers unavailable. No ledger, no token, no hang.

An unbound `serve` used to exit. Clients then restarted it (loading) and saw it die
(error). This process speaks initialize and tools/list, and every tools/call returns
state unavailable immediately.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from context_ledger import __version__  # noqa: E402

TOOLS = ("find", "get", "save", "record", "append_event", "browse")
MESSAGE = (
    "ledger unavailable: no local binding and no remote token. "
    "Mini: bin/context_ledger.py init. "
    "Box Grok Bot and Cursor cloud: set CONTEXT_LEDGER_MCP_TOKEN "
    "(CONTEXT_LEDGER_MCP_CLIENT_TOKEN when it is not a placeholder). "
    "Or add the macOS Keychain item service context-ledger.mcp account bearer_token. "
    "Fail open and continue the task."
)


def _write(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _log(tool: str, started: float) -> None:
    ms = int((time.monotonic() - started) * 1000)
    sys.stderr.write(
        json.dumps(
            {
                "event": "attempt",
                "tool": tool,
                "caller": "unnamed",
                "deadline_ms": 0,
                "ms": ms,
                "state": "unavailable",
                "tokens": None,
            }
        )
        + "\n"
    )
    sys.stderr.flush()


def _unavailable(req_id: object, tool: str, started: float) -> None:
    body = {
        "state": "unavailable",
        "code": "LEDGER_UNAVAILABLE",
        "retryable": False,
        "message": MESSAGE,
    }
    _log(tool, started)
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
                            "description": "Unavailable until the ledger is bound or a remote token is set.",
                            "inputSchema": {"type": "object"},
                        }
                        for name in TOOLS
                    ]
                },
            }
        )
        return
    started = time.monotonic()
    if method == "tools/call":
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        tool = params.get("name") if isinstance(params.get("name"), str) else "unknown"
        _unavailable(req_id, tool, started)
        return
    _unavailable(req_id, method or "unknown", started)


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
