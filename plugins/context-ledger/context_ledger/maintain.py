"""Idempotent corpus maintenance. Dry-run unless --apply matches the plan token.

Fixture means provenance: a fixture: id or created_by. The last actor is not provenance.
Missing scope is reported and never rewritten. Apply is compare-and-swap on the plan.
"""

from __future__ import annotations

import hashlib
from typing import Any

from context_ledger.contracts import LedgerError, canonical_json, parse_json
from context_ledger.store import Store


# Who created the record. The last actor who touched it is not provenance.
FIXTURE_CREATORS = frozenset({"test-agent", "tester"})


def _fixture(rec: dict[str, Any], decision_id: str) -> bool:
    created_by = str(rec.get("created_by") or "")
    refs = [
        item.get("ref") or ""
        for item in (rec.get("body") or {}).get("evidence") or []
        if isinstance(item, dict)
    ]
    if str(decision_id).startswith("fixture:") or created_by.startswith("fixture:") or created_by in FIXTURE_CREATORS:
        return True
    return any(str(ref).startswith("fixture:") for ref in refs)


def _items(store: Store) -> list[dict[str, Any]]:
    conn = store.open()
    rows = conn.execute(
        "select decision_id, projection_json from current_records order by decision_id"
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        rec = parse_json(row["projection_json"])
        if _fixture(rec, row["decision_id"]):
            items.append({
                "id": row["decision_id"],
                "action": "drop_fixture",
                "reason": "provenance fixture:",
                "revision": rec.get("revision"),
            })
            continue
        if not (rec.get("body") or {}).get("scope"):
            items.append({
                "id": row["decision_id"],
                "action": "needs_scope",
                "reason": "no scope; not rewritten",
                "revision": rec.get("revision"),
            })
    items.sort(key=lambda item: (item["action"], item["id"]))
    return items


def _token(items: list[dict[str, Any]]) -> str:
    payload = [{"id": item["id"], "action": item["action"], "revision": item["revision"]} for item in items]
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()[:16]


def _public(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in item.items() if key != "revision"} for item in items]


def maintain(store: Store, *, apply: bool, plan: str | None = None) -> dict[str, Any]:
    planned = _items(store)
    token = _token(planned)
    if not apply:
        return {"dry_run": True, "plan": token, "items": _public(planned)}
    if plan != token:
        raise LedgerError("REVISION_CONFLICT", message="maintain --apply plan does not match the ledger")
    for item in planned:
        current = store.get({"decision_id": item["id"]}, mcp=False)["record"]
        if current["revision"] != item["revision"]:
            raise LedgerError("REVISION_CONFLICT", message="maintain --apply plan does not match the ledger")
    ledger_id = store.binding["ledger_id"]
    applied: list[dict[str, Any]] = []
    for item in planned:
        if item["action"] != "drop_fixture":
            continue
        store.purge(item["id"], int(item["revision"]), ledger_id)
        applied.append({"id": item["id"], "action": "drop_fixture"})
    remaining = _items(store)
    return {"dry_run": False, "plan": _token(remaining), "applied": applied, "items": _public(remaining)}
