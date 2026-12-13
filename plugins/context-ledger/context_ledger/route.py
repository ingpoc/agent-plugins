"""Direct find is the default. A helper call names one exception."""

from __future__ import annotations

from context_ledger.contracts import LedgerError

# Lowest number wins when more than one is set. The log stores the number.
EXCEPTIONS = (
    ("mac_worker_only", 1),
    ("many_records", 2),
    ("conflict", 3),
    ("reworded_empty", 4),
    ("repeated_capture", 5),
)
_BY_NAME = dict(EXCEPTIONS)


def choose_path(exception: str | None) -> tuple[str, int | None]:
    """('direct', None) or ('helper', 1..5). Unknown names are rejected."""
    if exception is None or exception == "":
        return "direct", None
    if not isinstance(exception, str) or exception not in _BY_NAME:
        raise LedgerError(
            "INVALID_ARGUMENT",
            message="exception is mac_worker_only, many_records, conflict, reworded_empty, or repeated_capture",
        )
    return "helper", _BY_NAME[exception]
