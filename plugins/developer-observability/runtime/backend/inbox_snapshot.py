"""Stable Inbox snapshots and scope-bound cursors (PR 3).

Snapshot identity is SHA-256 over canonical length-safe JSON of discrete ranking
inputs. Excludes `now`, request timestamps, elapsed ages, raw score floats,
formatted warnings and generation-time display text.
"""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Iterable

from .inbox_ranking import CadencePolicy, RankedIssue, RANKING_VERSION, freshness_F
from .inbox_reconcile import ReconciledInventory

SCHEMA_VERSION = "unified-issue/v2"
AUTHORITY_VERSION = "inbox-authority-v1"
SNAPSHOT_VERSION = "inbox-snapshot-v1"


def _canonical(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def _sha(parts: Iterable[Any]) -> str:
    h = hashlib.sha256()
    for part in parts:
        if isinstance(part, (bytes, bytearray)):
            h.update(part)
        else:
            h.update(_canonical(part).encode("utf-8"))
            h.update(b"\0")
    return h.hexdigest()


def scope_digest(filter_and_sort: dict | str | None) -> str:
    """SHA-256 of the canonical filter+sort definition (page size excluded)."""
    if filter_and_sort is None:
        payload: Any = {"project": None, "sort": "inbox-default"}
    elif isinstance(filter_and_sort, str):
        payload = {"project": filter_and_sort or None, "sort": "inbox-default"}
    else:
        payload = dict(filter_and_sort)
        payload.pop("limit", None)
        payload.pop("cursor", None)
        payload.pop("offset", None)
    return _sha([payload])


def _freshness_label(row: RankedIssue, now: datetime, cadence: CadencePolicy) -> str:
    _, label = freshness_F(row.latest_support_at, now, cadence)
    return label


def _execution_membership(row: RankedIssue, now: datetime) -> list[str]:
    """Distinct known failed run_ids in the effective 30-day window (ordered)."""
    from .inbox_domain import Known, Outcome

    start = now.timestamp() - 30 * 86400
    ids: set[str] = set()
    for ev in row.issue.evidence.events:
        if ev.outcome != Outcome.FAILED:
            continue
        if not isinstance(ev.run_id, Known):
            continue
        if not isinstance(ev.observed_at, Known):
            continue
        at = ev.observed_at.value
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if start <= at.timestamp() <= now.timestamp():
            ids.add(str(ev.run_id.value))
    return sorted(ids)


def _failure_day_membership(row: RankedIssue, now: datetime) -> list[str]:
    """UTC ISO dates of FAILED evidence inside the rolling 7-day window (ordered)."""
    from .inbox_domain import Known, Outcome

    day0 = now.astimezone(timezone.utc).date()
    window = {day0.fromordinal(day0.toordinal() - (6 - i)).isoformat() for i in range(7)}
    days: set[str] = set()
    for ev in row.issue.evidence.events:
        if ev.outcome != Outcome.FAILED:
            continue
        if not isinstance(ev.observed_at, Known):
            continue
        at = ev.observed_at.value
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        day = at.astimezone(timezone.utc).date().isoformat()
        if day in window:
            days.add(day)
    return sorted(days)


def _public_flag_label(row: RankedIssue, now: datetime) -> str | None:
    """Discrete New/Regressed flag hashed into snapshot identity."""
    from .inbox_domain import Known
    from .inbox_ranking import _is_regression

    if _is_regression(row.issue):
        return "Regressed"
    first = row.issue.evidence.first_seen
    if isinstance(first, Known):
        age = (now - first.value).total_seconds()
        if 0 <= age <= 48 * 3600:
            return "New"
    return None


def snapshot_material(
    ranked: list[RankedIssue],
    reconciled: ReconciledInventory,
    *,
    now: datetime,
    cadence: CadencePolicy | None = None,
    project: str | None = None,
) -> dict:
    """Discrete material hashed into snapshot_id. No ages-as-floats, no `now`."""
    cadence = cadence or CadencePolicy()
    survivors = []
    for row in ranked:
        issue = row.issue
        support = None
        if row.latest_support_at is not None:
            support = row.latest_support_at.astimezone(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
        # Clock day + per-survivor failure-day membership and public flags are hashed
        # so moving a failure between days (even an intermediate one) changes snapshot_id.
        timeline_day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
        survivors.append({
            "id": issue.identity.key,
            "project": str(issue.identity.project),
            "family": issue.identity.family,
            "score": int(row.score),
            "band": row.band,
            "triage": row.triage,
            "freshness": _freshness_label(row, now, cadence),
            "confirmed_current_critical": bool(row.confirmed_current_critical),
            "needs_recheck": bool(row.needs_recheck),
            "latest_support_at": support,
            "executions_30d": _execution_membership(row, now),
            "failure_days": _failure_day_membership(row, now),
            "flag": _public_flag_label(row, now),
            "workflow_state": issue.workflow_state,
            "timeline_day": timeline_day,
        })
    coverage = [
        {
            "source": c.source,
            "status": c.status.value if hasattr(c.status, "value") else str(c.status),
        }
        for c in reconciled.coverage
    ]
    merges = [
        {
            "survivor": r.survivor_key,
            "disposition": r.disposition,
            "inputs": sorted(r.input_keys),
        }
        for r in reconciled.merge_receipts
    ]
    dispositions = [
        {
            "id": r.identity_key,
            "disposition": r.disposition,
            "triage": r.triage,
        }
        for r in reconciled.disposition_receipts
    ]
    return {
        "snapshot_version": SNAPSHOT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "ranking_version": RANKING_VERSION,
        "authority_version": AUTHORITY_VERSION,
        "cadence": {
            "delayed_s": int(cadence.delayed_after.total_seconds()),
            "stale_s": int(cadence.stale_after.total_seconds()),
        },
        "scope_project": project,
        "coverage": sorted(coverage, key=lambda r: r["source"]),
        "coverage_complete": bool(reconciled.coverage_complete),
        "survivors": survivors,  # already ranked order
        "merge_receipts": sorted(merges, key=lambda r: (r["survivor"], r["disposition"], ",".join(r["inputs"]))),
        "dispositions": sorted(dispositions, key=lambda r: (r["id"], r["disposition"])),
    }


def compute_snapshot_id(material: dict) -> str:
    return "inbox-" + _sha([material])[:32]


def encode_cursor(*, snapshot_id: str, scope_digest_value: str, offset: int) -> str:
    """base64url(canonical_json([snapshot_id, scope_digest, offset]))."""
    payload = [str(snapshot_id), str(scope_digest_value), int(offset)]
    raw = _canonical(payload).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(
    cursor: str | None,
    *,
    snapshot_id: str,
    scope_digest_value: str,
) -> int:
    """Validate exact tuple; raise invalid_cursor or snapshot_changed."""
    if cursor in (None, ""):
        return 0
    if not isinstance(cursor, str) or len(cursor) > 2048:
        raise ValueError("invalid_cursor: malformed inbox cursor")
    pad = "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(cursor + pad)
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("invalid_cursor: malformed inbox cursor") from exc
    if not isinstance(payload, list) or len(payload) != 3:
        raise ValueError("invalid_cursor: malformed inbox cursor")
    snap, digest, offset = payload
    if snap != snapshot_id or digest != scope_digest_value:
        raise ValueError("snapshot_changed: inbox snapshot or scope changed; restart from the first page")
    try:
        off = int(offset)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_cursor: malformed inbox cursor") from exc
    if off < 0:
        raise ValueError("invalid_cursor: malformed inbox cursor")
    return off
