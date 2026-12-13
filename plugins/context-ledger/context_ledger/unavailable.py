"""One unavailable body for a missing binding and for a ledger that will not open."""

MESSAGE = (
    "ledger unavailable: no local binding and no remote token. "
    "Mini: bin/context_ledger.py init. "
    "Box Grok Bot and Cursor cloud: set CONTEXT_LEDGER_MCP_TOKEN "
    "(CONTEXT_LEDGER_MCP_CLIENT_TOKEN when it is not a placeholder). "
    "Or add the macOS Keychain item service context-ledger.mcp account bearer_token. "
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
