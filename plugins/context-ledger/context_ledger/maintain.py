"""Idempotent corpus maintenance. Dry-run unless apply=True. Never guesses a scope."""

from __future__ import annotations

import re
import uuid
from typing import Any

from context_ledger.contracts import TIME_BOUND_RE, now_ts, parse_json, time_bound
from context_ledger.store import Store

FIXTURE_ACTORS = frozenset({"test-agent", "tester"})
_BY_DATE = re.compile(r"by (\d{4}-\d{2}-\d{2})")


def _items(store: Store) -> list[dict[str, Any]]:
    conn = store.open()
    rows = conn.execute(
        "select decision_id, projection_json from current_records order by decision_id"
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        rec = parse_json(row["projection_json"])
        body = rec.get("body") or {}
        actor = ((rec.get("provenance") or {}).get("actor_id")) or ""
        refs = [item.get("ref") or "" for item in body.get("evidence") or [] if isinstance(item, dict)]
        if actor in FIXTURE_ACTORS or any(ref.startswith("fixture:") for ref in refs):
            reason = "actor " + actor if actor in FIXTURE_ACTORS else "evidence fixture:"
            items.append({
                "id": row["decision_id"],
                "action": "drop_fixture",
                "reason": reason,
                "revision": rec.get("revision"),
            })
            continue
        trace = body.get("trace") or {}
        text = " ".join(str(body.get(key) or "") for key in ("summary", "rationale", "action"))
        if trace and time_bound(text) and not trace.get("expires_at") and not trace.get("replace_when"):
            match = TIME_BOUND_RE.search(text)
            phrase = match.group(0) if match else "time-bound"
            dated = _BY_DATE.search(text)
            item = {
                "id": row["decision_id"],
                "action": "set_lifetime",
                "reason": "time-bound text has no expires_at or replace_when",
                "revision": rec.get("revision"),
            }
            if dated:
                item["expires_at"] = f"{dated.group(1)}T23:59:59.000Z"
            else:
                item["replace_when"] = phrase[:80]
            items.append(item)
            continue
        if not body.get("scope"):
            items.append({
                "id": row["decision_id"],
                "action": "needs_scope",
                "reason": "no scope; not rewritten to fleet",
                "revision": rec.get("revision"),
            })
    items.sort(key=lambda item: (item["action"], item["id"]))
    return items


def _apply_lifetime(store: Store, item: dict[str, Any]) -> None:
    rec = store.get({"decision_id": item["id"]}, mcp=False)["record"]
    body = dict(rec["body"])
    trace = dict(body.get("trace") or {})
    if item.get("expires_at"):
        trace["expires_at"] = item["expires_at"]
    if item.get("replace_when"):
        trace["replace_when"] = item["replace_when"]
    body["trace"] = trace
    store.append_event(
        {
            "request_id": str(uuid.uuid4()),
            "decision_id": item["id"],
            "expected_revision": rec["revision"],
            "occurred_at": now_ts(),
            "event_type": "corrected",
            "payload": {"body": body, "reason": "maintain: " + item["reason"]},
        },
        mcp=False,
    )


def maintain(store: Store, *, apply: bool) -> dict[str, Any]:
    """Same plan on every read. Apply drops fixtures and sets a lifetime; scope is only reported."""
    planned = _items(store)
    if not apply:
        shown = [{k: v for k, v in item.items() if k != "revision"} for item in planned]
        return {"dry_run": True, "items": shown}
    ledger_id = store.binding["ledger_id"]
    applied: list[dict[str, Any]] = []
    for item in planned:
        if item["action"] == "drop_fixture":
            store.purge(item["id"], int(item["revision"]), ledger_id)
            applied.append({"id": item["id"], "action": "drop_fixture"})
        elif item["action"] == "set_lifetime":
            _apply_lifetime(store, item)
            applied.append({"id": item["id"], "action": "set_lifetime"})
    remaining = [{k: v for k, v in item.items() if k != "revision"} for item in _items(store)]
    return {"dry_run": False, "applied": applied, "items": remaining}
