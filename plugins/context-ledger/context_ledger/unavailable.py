"""Unavailable bodies for a missing binding and for a ledger that will not open."""

MESSAGE = (
    "ledger unavailable: the bound ledger will not open. "
    "Fail open and continue the task."
)
PERMISSION_MESSAGE = (
    "ledger files must be owner-only (directories 0700, files 0600). "
    "Fail open and continue the task."
)
UNBOUND_MESSAGE = (
    "ledger unbound: no local binding. "
    "Fail open and continue the task."
)


def unavailable_body() -> dict:
    return {
        "state": "unavailable",
        "code": "LEDGER_UNAVAILABLE",
        "retryable": False,
        "escalate": "no_local_reach",
        "message": MESSAGE,
    }


def unbound_body() -> dict:
    """Machine-readable unbound error. No host paths, tokens, or remote URLs."""
    return {
        "ok": False,
        "error": {
            "code": "LEDGER_UNBOUND",
            "retryable": False,
            "message": UNBOUND_MESSAGE,
        },
        "state": "unavailable",
    }


def mcp_unavailable_body(message: str | None = None) -> dict:
    """MCP never forwards store diagnostics; only a sanitized permission error."""
    body = unavailable_body()
    if message and "owner-only mode" in message:
        return {**body, "message": PERMISSION_MESSAGE}
    return body
