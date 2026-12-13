"""Escalate is computed from the find the server just ran. A caller cannot name the path."""

from __future__ import annotations

from pathlib import Path

from context_ledger.contracts import LedgerError

# The number is the log's reason. Checks run in this order.
REASONS = (
    ("no_local_reach", 1),
    ("many_records", 2),
    ("conflict", 3),
    ("reworded_empty", 4),
)
_BY_NAME = dict(REASONS)
MANY_N = 3


def known_reason(name: object) -> int:
    if not isinstance(name, str) or name not in _BY_NAME:
        raise LedgerError(
            "INVALID_ARGUMENT",
            message="reason is no_local_reach, many_records, conflict, or reworded_empty",
        )
    return _BY_NAME[name]


def claimed_reason(arguments: object) -> str | None:
    """A reason the caller sent. Unknown names and the retired exception field are errors."""
    if not isinstance(arguments, dict):
        return None
    if arguments.get("exception") not in (None, ""):
        raise LedgerError(
            "INVALID_ARGUMENT",
            message="exception is not a path; the server returns escalate",
        )
    raw = arguments.get("reason")
    if raw in (None, ""):
        return None
    known_reason(raw)
    return raw


def escalate_for(
    *,
    reachable: bool,
    hits: int,
    conflicts: int,
    empty: bool,
    query: str,
    prior_query: str | None,
) -> str | None:
    if not reachable:
        return "no_local_reach"
    if conflicts:
        return "conflict"
    if hits > MANY_N:
        return "many_records"
    # The same query again is not a reword.
    if empty and prior_query is not None and prior_query != query:
        return "reworded_empty"
    return None


def helper_doc_tokens() -> int:
    """Bytes/4 of the helper reference. The server measures the file. The caller does not."""
    path = Path(__file__).resolve().parent.parent / "skills/context-ledger/references/lookup-subagent.md"
    return len(path.read_bytes()) // 4
