"""One unavailable body for a missing binding and for a ledger that will not open."""

MESSAGE = (
    "ledger unavailable: no local binding and no remote token. "
    "Mini: bin/context_ledger.py init. "
    "Box Grok Bot and Cursor cloud: set CONTEXT_LEDGER_MCP_TOKEN "
    "(CONTEXT_LEDGER_MCP_CLIENT_TOKEN when it is not a placeholder). "
    "Or add the macOS Keychain item service context-ledger.mcp account bearer_token. "
    "Fail open and continue the task."
)
PERMISSION_MESSAGE = (
    "ledger files must be owner-only (directories 0700, files 0600). "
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


def mcp_unavailable_body(message: str | None = None) -> dict:
    """MCP never forwards store diagnostics; only a sanitized permission error."""
    body = unavailable_body()
    if message and "owner-only mode" in message:
        return {**body, "message": PERMISSION_MESSAGE}
    return body
