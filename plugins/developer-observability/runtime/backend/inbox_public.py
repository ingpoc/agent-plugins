"""Public Inbox snapshot wire: DTOs, validator (PR 3a), and emitter (PR 3).

`validate_inbox_snapshot` owns the closed `inbox-snapshot/v1` contract. PR 3's
`build_snapshot_page` emits that shape for HTTP/MCP; PR 4's UI reads it.

Illegal states are rejected at parse: unknown fields, wrong types, bad band/state
words, and BCL fields when the snapshot has no BCL layer. All free text on the
wire passes through `finding_text.redact` via `_clip_text`.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Iterable, Literal, Mapping

from .finding_text import redact
from .inbox_ranking import (
    RANKING_VERSION,
    CadencePolicy,
    RankedIssue,
    band_for_score,
)
from .inbox_reconcile import ReconciledInventory
from . import inbox_snapshot as snap

SCHEMA_VERSION = "inbox-snapshot/v1"
SCHEMA_KIND = "inbox_page"
SCHEMA_FORMATS = frozenset({"full", "compact"})

INBOX_STATES = frozenset({
    "Active",
    "Needs recheck",
    "Needs decision",
    "Verifying",
    "Resolved",
})
INBOX_FLAGS = frozenset({"New", "Regressed"})
INBOX_BANDS = frozenset({"Critical", "High", "Medium", "Low"})

_TIMELINE_DAYS = 7
_MAX_ID_LEN = 128
_MAX_TEXT_LEN = 240
_MAX_ROWS = 500
_MAX_PROJECTS = 64
_MAX_CHIPS = 8
_MAX_CHIP_LEN = 48

_SCHEMA_JSON = Path(__file__).with_name("inbox_snapshot.schema.json")


class InboxPublicError(ValueError):
    """Public Inbox snapshot failed the wire contract."""


def inbox_snapshot_schema_path() -> Path:
    """Path to the JSON Schema file (readable by backend and UI tests)."""
    return _SCHEMA_JSON


def load_inbox_snapshot_schema() -> dict[str, Any]:
    return json.loads(_SCHEMA_JSON.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class CauseLine:
    signature: str
    check: str
    count: int
    diff: str


@dataclass(frozen=True)
class CountDelta:
    value: int
    delta: int


@dataclass(frozen=True)
class InboxCounts:
    new: CountDelta
    regressions: CountDelta
    needs_decision: CountDelta


@dataclass(frozen=True)
class BclLayer:
    """Optional BCL presentation layer. Absent entirely when bcl_available is false."""
    round: str
    phase: str
    pr: int | None
    chips: tuple[str, ...]
    source: str | None


@dataclass(frozen=True)
class InboxHero:
    id: str
    title: str
    cause: str
    impact: str
    last_seen: str | None
    primary_action: str
    score: int
    band: str
    state: str
    flag: str | None
    project: str
    next_action: str
    cause_parts: CauseLine
    bcl: BclLayer | None


@dataclass(frozen=True)
class InboxRow:
    id: str
    rank: int
    title: str
    project: str
    score: int
    band: str
    state: str
    flag: str | None
    last_seen: str | None
    next_action: str
    cause_parts: CauseLine
    bcl: BclLayer | None


@dataclass(frozen=True)
class DayCount:
    day: str
    count: int


@dataclass(frozen=True)
class CoverageSource:
    source: str
    status: str
    last_event_at: str | None = None
    checked_at: str | None = None


@dataclass(frozen=True)
class CoverageStaleness:
    stale: bool
    sources: tuple[CoverageSource, ...]
    last_collection_at: str | None = None
    snapshot: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class InboxPaging:
    cursor: str | None
    next_offset: int
    limit: int
    has_more: bool
    returned: int


@dataclass(frozen=True)
class InboxSnapshot:
    """Closed public Inbox page envelope shared by HTTP, MCP and UI."""
    schema_version: str
    kind: Literal["inbox_page"]
    format: Literal["full", "compact"]
    snapshot_id: str
    scope_digest: str
    ranking_version: str
    band: str  # page-level band of the hero / top issue; UI never recomputes
    hero: InboxHero | None
    counts: InboxCounts
    rows: tuple[InboxRow, ...]
    timeline: tuple[DayCount, ...]
    coverage: CoverageStaleness
    paging: InboxPaging
    projects: tuple[str, ...]
    bcl_available: bool


def validate_inbox_snapshot(raw: Any) -> InboxSnapshot:
    """Parse and validate a public Inbox snapshot dict. Rejects unknown fields."""
    obj = _object(raw, "snapshot")
    _exact_keys(
        obj,
        {
            "schema_version",
            "kind",
            "format",
            "snapshot_id",
            "scope_digest",
            "ranking_version",
            "band",
            "hero",
            "counts",
            "rows",
            "timeline",
            "coverage",
            "paging",
            "projects",
            "bcl_available",
        },
        "snapshot",
    )
    schema_version = _str(obj["schema_version"], "schema_version", max_len=64)
    if schema_version != SCHEMA_VERSION:
        raise InboxPublicError("invalid_schema_version")
    kind = _str(obj["kind"], "kind", max_len=32)
    if kind != SCHEMA_KIND:
        raise InboxPublicError("invalid_kind")
    fmt = _str(obj["format"], "format", max_len=16)
    if fmt not in SCHEMA_FORMATS:
        raise InboxPublicError("invalid_format")
    ranking_version = _str(obj["ranking_version"], "ranking_version", max_len=64)
    if ranking_version != RANKING_VERSION:
        raise InboxPublicError("invalid_ranking_version")
    bcl_available = _bool(obj["bcl_available"], "bcl_available")
    hero_raw = obj["hero"]
    hero = None if hero_raw is None else _hero(hero_raw, bcl_available=bcl_available)
    rows = _rows(obj["rows"], bcl_available=bcl_available)
    band = _band(obj["band"], "band")
    if hero is not None and band != hero.band:
        raise InboxPublicError("band_mismatch_hero")
    return InboxSnapshot(
        schema_version=schema_version,
        kind="inbox_page",
        format="full" if fmt == "full" else "compact",
        snapshot_id=_id(obj["snapshot_id"], "snapshot_id"),
        scope_digest=_digest(obj["scope_digest"], "scope_digest"),
        ranking_version=ranking_version,
        band=band,
        hero=hero,
        counts=_counts(obj["counts"]),
        rows=rows,
        timeline=_timeline(obj["timeline"]),
        coverage=_coverage(obj["coverage"]),
        paging=_paging(obj["paging"], returned=len(rows)),
        projects=_projects(obj["projects"]),
        bcl_available=bcl_available,
    )


def snapshot_state_words() -> frozenset[str]:
    return INBOX_STATES


def snapshot_flag_words() -> frozenset[str]:
    return INBOX_FLAGS


# --- parsers -----------------------------------------------------------------


def _hero(raw: Any, *, bcl_available: bool) -> InboxHero:
    obj = _object(raw, "hero")
    _exact_keys(
        obj,
        {
            "id",
            "title",
            "cause",
            "impact",
            "last_seen",
            "primary_action",
            "score",
            "band",
            "state",
            "flag",
            "project",
            "next_action",
            "cause_parts",
            "bcl",
        },
        "hero",
    )
    return InboxHero(
        id=_id(obj["id"], "hero.id"),
        title=_text(obj["title"], "hero.title"),
        cause=_text(obj["cause"], "hero.cause"),
        impact=_text(obj["impact"], "hero.impact"),
        last_seen=_timestamp(obj["last_seen"], "hero.last_seen") if obj["last_seen"] is not None else None,
        primary_action=_text(obj["primary_action"], "hero.primary_action"),
        score=_score(obj["score"], "hero.score"),
        band=_band(obj["band"], "hero.band"),
        state=_state(obj["state"], "hero.state"),
        flag=_flag(obj["flag"], "hero.flag"),
        project=_project(obj["project"], "hero.project"),
        next_action=_text(obj["next_action"], "hero.next_action"),
        cause_parts=_cause_parts(obj["cause_parts"], "hero.cause_parts"),
        bcl=_bcl(obj["bcl"], "hero.bcl", bcl_available=bcl_available),
    )


def _rows(raw: Any, *, bcl_available: bool) -> tuple[InboxRow, ...]:
    if not isinstance(raw, list):
        raise InboxPublicError("invalid_rows")
    if len(raw) > _MAX_ROWS:
        raise InboxPublicError("rows_overflow")
    rows: list[InboxRow] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        row = _row(item, index=index, bcl_available=bcl_available)
        if row.id in seen:
            raise InboxPublicError("duplicate_row_id")
        seen.add(row.id)
        rows.append(row)
    return tuple(rows)


def _row(raw: Any, *, index: int, bcl_available: bool) -> InboxRow:
    obj = _object(raw, f"rows[{index}]")
    _exact_keys(
        obj,
        {
            "id",
            "rank",
            "title",
            "project",
            "score",
            "band",
            "state",
            "flag",
            "last_seen",
            "next_action",
            "cause_parts",
            "bcl",
        },
        f"rows[{index}]",
    )
    # Rank is global list position (hero is 1; page rows continue). Independent of page size.
    rank = _int(obj["rank"], f"rows[{index}].rank", minimum=1, maximum=1_000_000)
    return InboxRow(
        id=_id(obj["id"], f"rows[{index}].id"),
        rank=rank,
        title=_text(obj["title"], f"rows[{index}].title"),
        project=_project(obj["project"], f"rows[{index}].project"),
        score=_score(obj["score"], f"rows[{index}].score"),
        band=_band(obj["band"], f"rows[{index}].band"),
        state=_state(obj["state"], f"rows[{index}].state"),
        flag=_flag(obj["flag"], f"rows[{index}].flag"),
        last_seen=_timestamp(obj["last_seen"], f"rows[{index}].last_seen") if obj["last_seen"] is not None else None,
        next_action=_text(obj["next_action"], f"rows[{index}].next_action"),
        cause_parts=_cause_parts(obj["cause_parts"], f"rows[{index}].cause_parts"),
        bcl=_bcl(obj["bcl"], f"rows[{index}].bcl", bcl_available=bcl_available),
    )


def _cause_parts(raw: Any, label: str) -> CauseLine:
    obj = _object(raw, label)
    _exact_keys(obj, {"signature", "check", "count", "diff"}, label)
    count = _int(obj["count"], f"{label}.count", minimum=0, maximum=10_000)
    return CauseLine(
        signature=_cause_token(obj["signature"], f"{label}.signature"),
        check=_cause_token(obj["check"], f"{label}.check"),
        count=count,
        diff=_cause_token(obj["diff"], f"{label}.diff"),
    )


def _counts(raw: Any) -> InboxCounts:
    obj = _object(raw, "counts")
    _exact_keys(obj, {"new", "regressions", "needs_decision"}, "counts")
    return InboxCounts(
        new=_count_delta(obj["new"], "counts.new"),
        regressions=_count_delta(obj["regressions"], "counts.regressions"),
        needs_decision=_count_delta(obj["needs_decision"], "counts.needs_decision"),
    )


def _count_delta(raw: Any, label: str) -> CountDelta:
    obj = _object(raw, label)
    _exact_keys(obj, {"value", "delta"}, label)
    return CountDelta(
        value=_int(obj["value"], f"{label}.value", minimum=0, maximum=1_000_000),
        delta=_int(obj["delta"], f"{label}.delta", minimum=-1_000_000, maximum=1_000_000),
    )


def _bcl(raw: Any, label: str, *, bcl_available: bool) -> BclLayer | None:
    if raw is None:
        return None
    if not bcl_available:
        raise InboxPublicError("bcl_fields_when_absent")
    obj = _object(raw, label)
    _exact_keys(obj, {"round", "phase", "pr", "chips", "source"}, label)
    chips_raw = obj["chips"]
    if not isinstance(chips_raw, list):
        raise InboxPublicError("invalid_bcl_chips")
    if len(chips_raw) > _MAX_CHIPS:
        raise InboxPublicError("bcl_chips_overflow")
    chips = tuple(_text(item, f"{label}.chips", max_len=_MAX_CHIP_LEN) for item in chips_raw)
    pr = obj["pr"]
    if pr is not None:
        pr = _int(pr, f"{label}.pr", minimum=1, maximum=2_000_000)
    source = obj["source"]
    if source is not None:
        source = _text(source, f"{label}.source", max_len=64)
    return BclLayer(
        round=_text(obj["round"], f"{label}.round", max_len=32),
        phase=_text(obj["phase"], f"{label}.phase", max_len=32),
        pr=pr,
        chips=chips,
        source=source,
    )


def _timeline(raw: Any) -> tuple[DayCount, ...]:
    if not isinstance(raw, list) or len(raw) != _TIMELINE_DAYS:
        raise InboxPublicError("invalid_timeline")
    days: list[DayCount] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        obj = _object(item, f"timeline[{index}]")
        _exact_keys(obj, {"day", "count"}, f"timeline[{index}]")
        day = _day(obj["day"], f"timeline[{index}].day")
        if day in seen:
            raise InboxPublicError("duplicate_timeline_day")
        seen.add(day)
        days.append(
            DayCount(
                day=day,
                count=_int(obj["count"], f"timeline[{index}].count", minimum=0, maximum=1_000_000),
            )
        )
    return tuple(days)


def _coverage(raw: Any) -> CoverageStaleness:
    obj = _object(raw, "coverage")
    fields = {"stale", "sources"} | ({"last_collection_at"} if "last_collection_at" in obj else set()) \
        | ({"snapshot"} if "snapshot" in obj else set()) | ({"reason"} if "reason" in obj else set())
    _exact_keys(obj, fields, "coverage")
    last_collection = (_timestamp(obj["last_collection_at"], "coverage.last_collection_at")
                       if "last_collection_at" in obj else None)
    sources_raw = obj["sources"]
    if not isinstance(sources_raw, list):
        raise InboxPublicError("invalid_coverage_sources")
    sources: list[CoverageSource] = []
    for index, item in enumerate(sources_raw):
        src = _object(item, f"coverage.sources[{index}]")
        _exact_keys(src, {"source", "status"} | ({"last_event_at", "checked_at"} & src.keys()),
                    f"coverage.sources[{index}]")
        sources.append(
            CoverageSource(
                source=_text(src["source"], f"coverage.sources[{index}].source", max_len=64),
                status=_text(src["status"], f"coverage.sources[{index}].status", max_len=32),
                last_event_at=_timestamp(src["last_event_at"], "source.last_event_at") if "last_event_at" in src else None,
                checked_at=_timestamp(src["checked_at"], "source.checked_at") if "checked_at" in src else None,
            )
        )
    return CoverageStaleness(stale=_bool(obj["stale"], "coverage.stale"), sources=tuple(sources),
                             last_collection_at=last_collection,
                             snapshot=_text(obj["snapshot"], "coverage.snapshot", max_len=32) if "snapshot" in obj else None,
                             reason=_text(obj["reason"], "coverage.reason", max_len=40) if "reason" in obj else None)


def _paging(raw: Any, *, returned: int) -> InboxPaging:
    obj = _object(raw, "paging")
    _exact_keys(obj, {"cursor", "next_offset", "limit", "has_more", "returned"}, "paging")
    cursor = obj["cursor"]
    if cursor is not None:
        cursor = _str(cursor, "paging.cursor", max_len=512)
        if not cursor:
            raise InboxPublicError("invalid_cursor")
    got = _int(obj["returned"], "paging.returned", minimum=0, maximum=_MAX_ROWS)
    if got != returned:
        raise InboxPublicError("paging_returned_mismatch")
    return InboxPaging(
        cursor=cursor,
        next_offset=_int(obj["next_offset"], "paging.next_offset", minimum=0, maximum=1_000_000),
        limit=_int(obj["limit"], "paging.limit", minimum=1, maximum=100),
        has_more=_bool(obj["has_more"], "paging.has_more"),
        returned=got,
    )


def _projects(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise InboxPublicError("invalid_projects")
    if len(raw) > _MAX_PROJECTS:
        raise InboxPublicError("projects_overflow")
    return tuple(_project(item, f"projects[{i}]") for i, item in enumerate(raw))


# --- primitives --------------------------------------------------------------


def _object(raw: Any, label: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InboxPublicError(f"invalid_{label}")
    return raw


def _exact_keys(obj: Mapping[str, Any], allowed: set[str], label: str) -> None:
    keys = set(obj)
    if keys != allowed:
        extra = keys - allowed
        missing = allowed - keys
        if extra:
            raise InboxPublicError(f"unknown_field:{label}:{sorted(extra)[0]}")
        raise InboxPublicError(f"missing_field:{label}:{sorted(missing)[0]}")


def _str(raw: Any, label: str, *, max_len: int) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > max_len:
        raise InboxPublicError(f"invalid_{label}")
    if "\n" in raw or "\r" in raw:
        raise InboxPublicError(f"invalid_{label}")
    return raw


def _text(raw: Any, label: str, *, max_len: int = _MAX_TEXT_LEN) -> str:
    if not isinstance(raw, str) or len(raw) > max_len:
        raise InboxPublicError(f"invalid_{label}")
    if "\n" in raw or "\r" in raw:
        raise InboxPublicError(f"invalid_{label}")
    # Empty allowed for optional display tokens that use "-" in cause parts only.
    return raw


def _cause_token(raw: Any, label: str) -> str:
    """Cause part: real token or '-' when missing (UI addendum §9)."""
    if not isinstance(raw, str) or not raw or len(raw) > _MAX_TEXT_LEN:
        raise InboxPublicError(f"invalid_{label}")
    if "\n" in raw or "\r" in raw:
        raise InboxPublicError(f"invalid_{label}")
    return raw


def _bool(raw: Any, label: str) -> bool:
    if not isinstance(raw, bool):
        raise InboxPublicError(f"invalid_{label}")
    return raw


def _int(raw: Any, label: str, *, minimum: int, maximum: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise InboxPublicError(f"invalid_{label}")
    if raw < minimum or raw > maximum:
        raise InboxPublicError(f"invalid_{label}")
    return raw


def _score(raw: Any, label: str) -> int:
    return _int(raw, label, minimum=0, maximum=100)


def _band(raw: Any, label: str) -> str:
    value = _str(raw, label, max_len=16)
    if value not in INBOX_BANDS:
        raise InboxPublicError("invalid_band")
    return value


def _state(raw: Any, label: str) -> str:
    value = _str(raw, label, max_len=32)
    if value not in INBOX_STATES:
        raise InboxPublicError("invalid_state")
    return value


def _flag(raw: Any, label: str) -> str | None:
    if raw is None:
        return None
    value = _str(raw, label, max_len=16)
    if value not in INBOX_FLAGS:
        raise InboxPublicError("invalid_flag")
    return value


def _id(raw: Any, label: str) -> str:
    return _str(raw, label, max_len=_MAX_ID_LEN)


def _project(raw: Any, label: str) -> str:
    return _str(raw, label, max_len=64)


def _digest(raw: Any, label: str) -> str:
    value = _str(raw, label, max_len=128)
    # Opaque hex digest; accept sha256 hex or prefixed form.
    body = value[7:] if value.startswith("sha256:") else value
    if len(body) != 64 or any(c not in "0123456789abcdef" for c in body):
        raise InboxPublicError(f"invalid_{label}")
    return value


def _timestamp(raw: Any, label: str) -> str:
    value = _str(raw, label, max_len=40)
    if not value.endswith("Z") or "T" not in value:
        raise InboxPublicError(f"invalid_{label}")
    return value


def _day(raw: Any, label: str) -> str:
    value = _str(raw, label, max_len=10)
    if len(value) != 10 or value[4] != "-" or value[7] != "-":
        raise InboxPublicError(f"invalid_{label}")
    y, m, d = value.split("-")
    if not (y.isdigit() and m.isdigit() and d.isdigit()):
        raise InboxPublicError(f"invalid_{label}")
    return value

# --- PR3 public projection / compact packing (emitter) ---

COMPACT_BUDGET = 2999  # strictly < 3000 UTF-8 bytes

ERROR_ALLOWLIST = frozenset({
    "tracker_unavailable", "findings_missing", "findings_unreadable",
    "invalid_project", "inbox_unavailable", "backend_unavailable",
    "snapshot_changed", "invalid_cursor", "invalid_sort", "invalid_view", "compact_overflow",
    "missing_state", "findings_invalid", "issue_not_found", "invalid_issue",
    "page_empty_overflow",
})

# Inventory / PR2 audit rows (not the closed UI wire contract).
PAGE_ROW_KEYS = frozenset({
    "id", "project", "family", "score", "band", "triage", "why",
    "latest_support_at", "needs_recheck", "confirmed_current_critical",
    "workflow_state", "freshness",
})

_WIRE_KEYS = frozenset({
    "schema_version", "kind", "format", "snapshot_id", "scope_digest",
    "ranking_version", "band",
    "hero", "counts", "rows", "timeline", "coverage", "paging", "projects",
    "bcl_available",
})

_TRIAGE_STATE = {
    "active": "Active",
    "needs_recheck": "Needs recheck",
    "closed_verification_missing": "Needs recheck",
    "parked": "Needs decision",
    "rejected": "Needs decision",
    "verified_recovery": "Resolved",
}

_NEXT_ACTION = {
    "Active": "Inspect",
    "Needs recheck": "Recheck coverage source",
    "Needs decision": "Decide keep or close",
    "Verifying": "Inspect verification",
    "Resolved": "-",
}


def compact_serialize(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _bound_id(value: Any, limit: int = 48) -> str:
    text = str(value or "")
    if not text:
        return "unknown"
    if len(text) <= limit:
        return text
    tail = snap._sha([text])[:8]
    head = max(8, limit - 1 - len(tail))
    return f"{text[:head]}-{tail}"


def public_error(code: str, **extra: Any) -> dict:
    """Closed public error object — never includes exception text."""
    token = str(code).split(":", 1)[0]
    if token not in ERROR_ALLOWLIST:
        token = "inbox_unavailable"
    body = {"error": token, "kind": "inbox"}
    for key, value in extra.items():
        if key in {"snapshot_id", "scope", "next_cursor", "counts", "next_step"}:
            body[key] = value
    return body


def _clip_text(value: Any, limit: int) -> str:
    """Redact then clip for closed wire text fields (no newlines)."""
    text = redact(str(value or ""), limit)
    text = text.replace("\n", " ").replace("\r", " ").strip()
    if len(text) > limit:
        text = text[: max(1, limit - 1)]
    return text or "-"


def _ts(value: datetime | None, *, fallback: datetime | None = None) -> str | None:
    """Real evidence timestamp only — never invent `now` when support is missing."""
    at = value if value is not None else fallback
    if at is None:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _public_state(row: RankedIssue) -> str:
    from .inbox_domain import Declaration, VerifiedRecovery
    workflow = str(row.issue.workflow_state or "").lower()
    reopened = (row.triage == "active" and row.issue.closure.declaration == Declaration.CLOSED
                and isinstance(row.issue.closure.recovery, VerifiedRecovery))
    if "verif" in workflow and row.triage not in {"verified_recovery", "rejected"} and not reopened:
        return "Verifying"
    return _TRIAGE_STATE.get(row.triage, "Active")


def _public_flag(row: RankedIssue, *, now: datetime) -> str | None:
    from .inbox_ranking import _is_regression
    from .inbox_domain import Known

    if _public_state(row) == "Resolved":
        return None
    if _is_regression(row.issue):
        return "Regressed"
    first = row.issue.evidence.first_seen
    if isinstance(first, Known):
        age = (now - first.value).total_seconds()
        if 0 <= age <= 48 * 3600:
            return "New"
    return None


def _cause_parts_for(row: RankedIssue) -> dict:
    from .inbox_domain import Known, Outcome

    signature = "-"
    check = "-"
    diff = "-"
    issue = row.issue
    if isinstance(issue.impact_category, Known):
        signature = _clip_text(issue.impact_category.value, 48)
    for ev in issue.evidence.events:
        if ev.outcome == Outcome.FAILED and isinstance(ev.scope.check, Known):
            check = _clip_text(ev.scope.check.value, 48)
            break
    failed = [ev for ev in issue.evidence.events if ev.outcome == Outcome.FAILED]
    count = min(len(failed), 10_000)
    if row.triage == "needs_recheck":
        diff = "recheck"
    elif _public_flag(row, now=row.latest_support_at or datetime.now(timezone.utc)) == "Regressed":
        diff = "pass→fail"
    return {
        "signature": signature if signature else "-",
        "check": check if check else "-",
        "count": count,
        "diff": diff if diff else "-",
    }


def _next_action_for(state: str) -> str:
    return _NEXT_ACTION.get(state, "Inspect")


def _bcl_detail_for(row: RankedIssue) -> dict | None:
    """BCL layer from tracker authority — schema shape; None when unavailable."""
    from .inbox_domain import Unknown
    auth = row.issue.authority
    if isinstance(auth, Unknown) or auth is None:
        return None
    tid = getattr(auth, "tracker_id", None)
    tid_s = str(tid) if tid is not None else ""
    pr = int(tid_s) if tid_s.isdigit() else None
    return {
        "round": "current",
        "phase": _clip_text(str(row.issue.workflow_state or "unknown"), 32),
        "pr": pr,
        "chips": [],
        "source": f"tracker:{tid_s}" if tid_s else "tracker",
    }


def _last_seen_real(row: RankedIssue) -> str | None:
    """Evidence timestamp only — never invent wall-clock `now`."""
    from .inbox_domain import Known
    if row.latest_support_at is not None:
        return _ts(row.latest_support_at)
    first = row.issue.evidence.first_seen
    if isinstance(first, Known):
        return _ts(first.value)
    for ev in row.issue.evidence.events:
        if isinstance(ev.observed_at, Known):
            return _ts(ev.observed_at.value)
    return None


def _bcl_available(ranked: list[RankedIssue]) -> bool:
    return any(_bcl_detail_for(r) is not None for r in ranked)


def _title_for(row: RankedIssue) -> str:
    """Meaningful title from why/impact — never the bare public id alone."""
    from .inbox_domain import Known
    if row.issue.identity.family == "collector":
        for ev in row.issue.evidence.events:
            if isinstance(ev.scope.check, Known):
                step = _clip_text(str(ev.scope.check.value), 40)
                if step == "api_test_dependencies":
                    return "API test dependencies"
                if step not in {"", "unknown", "[redacted]"}:
                    return step
    why = (row.why or "").strip()
    if why and not why.startswith("I="):
        return _clip_text(why, 40)
    impact = row.issue.impact_category
    if isinstance(impact, Known) and impact.value:
        return _clip_text(f"{impact.value} · {row.issue.identity.key}", 40)
    triage = (row.triage or "").replace("_", " ").strip()
    if triage:
        return _clip_text(f"{triage} · {row.issue.identity.key}", 40)
    return _clip_text(row.issue.identity.key, 40)


def _fresh_label(row: RankedIssue, now: datetime, cadence: CadencePolicy) -> str:
    from .inbox_ranking import freshness_F
    _, label = freshness_F(row.latest_support_at, now, cadence)
    return label


def project_full_row(row: RankedIssue, *, now: datetime, cadence: CadencePolicy) -> dict:
    """Inventory/PR2 audit row (not closed UI wire).

    Band is derived here from the same integer ``score`` the row shows — never a
    stale ``RankedIssue.band`` that could drift if cutoffs or cached inputs moved.
    """
    issue = row.issue
    support = None
    if row.latest_support_at is not None:
        support = row.latest_support_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    score = int(row.score)
    out = {
        "id": issue.identity.key,
        "project": redact(str(issue.identity.project), 64),
        "family": issue.identity.family,
        "score": score,
        "band": band_for_score(score),
        "triage": redact(row.triage, 40),
        "why": redact(row.why, 120),
        "latest_support_at": support,
        "needs_recheck": bool(row.needs_recheck),
        "confirmed_current_critical": bool(row.confirmed_current_critical),
        "workflow_state": redact(str(issue.workflow_state or "unknown"), 32),
        "freshness": _fresh_label(row, now, cadence),
    }
    return {k: out[k] for k in PAGE_ROW_KEYS}


def project_contract_row(
    row: RankedIssue,
    *,
    rank: int,
    now: datetime,
    compact: bool = False,
) -> dict:
    """Closed public wire row (inbox-snapshot/v1)."""
    issue = row.issue
    state = _public_state(row)
    title_limit = 24 if compact else 80
    action_limit = 24 if compact else 80
    cause = _cause_parts_for(row)
    if compact:
        cause = {
            "signature": _clip_text(cause["signature"], 16),
            "check": _clip_text(cause["check"], 16),
            "count": int(cause["count"]),
            "diff": _clip_text(cause["diff"], 12),
        }
    score = int(row.score)
    return {
        "id": scoped_public_id(row, limit=48 if not compact else 24),
        "rank": int(rank),
        "title": _clip_text(_title_for(row), title_limit),
        "project": _clip_text(str(issue.identity.project), 24 if compact else 64),
        "score": score,
        "band": band_for_score(score),
        "state": state,
        "flag": _public_flag(row, now=now),
        "last_seen": _last_seen_real(row),
        "next_action": _clip_text(_next_action_for(state), action_limit),
        "cause_parts": cause,
        "bcl": _bcl_detail_for(row),
    }


def _hero_cause_for(row: RankedIssue) -> str:
    """Real hero cause — never scoring-prose (`I=…→round`) or bare id."""
    from .inbox_domain import Known
    if row.issue.triage_summary:
        return _clip_text(row.issue.triage_summary, 120)
    why = (row.why or "").strip()
    if why and not why.startswith("I=") and "→" not in why and "round((" not in why:
        return _clip_text(why, 120)
    parts = _cause_parts_for(row)
    sig = parts.get("signature") or "-"
    check = parts.get("check") or "-"
    if sig != "-" or check != "-":
        return _clip_text(f"{sig} · {check}", 120)
    impact = row.issue.impact_category
    if isinstance(impact, Known) and impact.value:
        return _clip_text(str(impact.value), 120)
    return _clip_text(row.issue.identity.key, 120)


def project_hero(row: RankedIssue, *, now: datetime) -> dict:
    state = _public_state(row)
    action = _next_action_for(state)
    from .inbox_domain import Known
    impact = "-"
    if isinstance(row.issue.impact_category, Known):
        impact = _clip_text(row.issue.impact_category.value, 80)
    cause = _hero_cause_for(row)
    parts = _cause_parts_for(row)
    score = int(row.score)
    return {
        "id": scoped_public_id(row, limit=48),
        "title": _clip_text(_title_for(row), 80),
        "cause": cause,
        "impact": impact,
        "last_seen": _last_seen_real(row),
        "primary_action": _clip_text(action, 80),
        "score": score,
        "band": band_for_score(score),
        "state": state,
        "flag": _public_flag(row, now=now),
        "project": _clip_text(str(row.issue.identity.project), 64),
        "next_action": _clip_text(row.issue.triage_next_step if row.issue.triage_next_step and state != "Resolved" else action, 120),
        "cause_parts": parts,
        "bcl": _bcl_detail_for(row),
    }


def _counts_contract(ranked: list[RankedIssue], *, now: datetime) -> dict:
    # Deltas are meaningful vs an empty prior page (all current cohort is +delta).
    new_n = sum(1 for r in ranked if _public_flag(r, now=now) == "New")
    reg_n = sum(1 for r in ranked if _public_flag(r, now=now) == "Regressed")
    dec_n = sum(1 for r in ranked if _public_state(r) == "Needs decision")
    return {
        "new": {"value": new_n, "delta": new_n},
        "regressions": {"value": reg_n, "delta": reg_n},
        "needs_decision": {"value": dec_n, "delta": dec_n},
    }


def _timeline_contract(ranked: list[RankedIssue], *, now: datetime) -> list[dict]:
    from .inbox_domain import Known, Outcome
    day0 = now.astimezone(timezone.utc).date()
    days = [(day0.fromordinal(day0.toordinal() - (6 - i))) for i in range(7)]
    counts = {d.isoformat(): 0 for d in days}
    for row in ranked:
        for ev in row.issue.evidence.events:
            if ev.outcome != Outcome.FAILED:
                continue
            if not isinstance(ev.observed_at, Known):
                continue
            at = ev.observed_at.value.astimezone(timezone.utc).date().isoformat()
            if at in counts:
                counts[at] += 1
    return [{"day": d.isoformat(), "count": counts[d.isoformat()]} for d in days]


def _coverage_contract(reconciled: ReconciledInventory, project: str | None) -> dict:
    from .inbox_authority import parse_instant

    def source_times(c):
        values = {"last_event_at": c.last_event_at, "checked_at": c.heartbeat_at}
        return {key: stamp for key, value in values.items() if (stamp := _ts(parse_instant(value)))}

    sources = [
        {
            "source": _clip_text(c.source, 64),
            "status": _clip_text(
                c.status.value if hasattr(c.status, "value") else str(c.status), 32
            ),
            **source_times(c),
        }
        for c in reconciled.coverage
        if project is None or c.source.partition(":")[0].lower() == project.lower()
    ]
    from health import evaluate_snapshot
    stamp = _ts(reconciled.last_collection_at)
    snapshot = evaluate_snapshot(stamp) if stamp else {"status": "unknown", "reason": "no_read_time"}
    # Snapshot-level freshness uses the same read-time clock as health/diagnose.
    snapshot_stale = snapshot["status"] in {"stale", "unknown"}
    stale = snapshot_stale or any(s["status"] == "stale" for s in sources)
    payload = {"stale": bool(stale), "sources": sources, "snapshot": snapshot["status"]}
    if snapshot.get("reason"):
        payload["reason"] = snapshot["reason"]
    if stamp and snapshot.get("reason") != "future_timestamp":
        payload["last_collection_at"] = stamp
    return payload


def _projects_contract(ranked: list[RankedIssue], project: str | None, known: Iterable[str] = ()) -> list[str]:
    seen: list[str] = []
    observed = ([project] if project else []) + [str(row.issue.identity.project) for row in ranked]
    for candidate in (*observed, *sorted(set(known))):
        name = _clip_text(candidate, 64)
        if name not in seen:
            seen.append(name)
        if len(seen) >= _MAX_PROJECTS:
            break
    return seen


def wire_snapshot(obj: Mapping[str, Any]) -> dict:
    """Strip transport-only keys so validate_inbox_snapshot can run."""
    return {k: obj[k] for k in _WIRE_KEYS if k in obj}


def build_snapshot_page(
    ranked: list[RankedIssue],
    reconciled: ReconciledInventory,
    *,
    now: datetime,
    project: str | None = None,
    cadence: CadencePolicy | None = None,
    limit: int = 40,
    cursor: str | None = None,
    format: str = "full",  # full | compact
    sort: str = "priority",
    recovered_view: bool = False,
) -> dict:
    """HTTP/MCP page: closed inbox-snapshot/v1 wire + snapshot-bound cursor."""
    cadence = cadence or CadencePolicy()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    material = snap.snapshot_material(
        ranked, reconciled, now=now, cadence=cadence, project=project,
    )
    snapshot_id = snap.compute_snapshot_id(material)
    scope_def = {"project": project, "sort": sort if sort == "latest" else "inbox-default", "format": format}
    if recovered_view:
        from .inbox_ranking import rank_inventory
        from .inbox_domain import VerifiedRecovery

        scope_def["view"] = "recovered"
        ranked = rank_inventory([
            i for i in reconciled.recovered if not project or str(i.identity.project) == project
        ], now, cadence)
        ranked.sort(key=lambda row: row.issue.closure.recovery.passed_at.timestamp()
                    if isinstance(row.issue.closure.recovery, VerifiedRecovery) else 0, reverse=True)
    elif sort == "latest":
        ranked = sorted(ranked, key=lambda row: row.latest_support_at.timestamp()
                        if row.latest_support_at is not None else float("-inf"), reverse=True)
    digest = snap.scope_digest(scope_def)
    start = snap.decode_cursor(cursor, snapshot_id=snapshot_id, scope_digest_value=digest)

    # Reading a different source cannot make an older issue current. Keep the
    # history searchable, but give an enrolled project's headline to recent evidence.
    scoped_sources = bool(project and _coverage_contract(reconciled, project)["sources"])
    hero_row = next((
        row for row in ranked
        if recovered_view or (_public_state(row) != "Verifying" and (
            not scoped_sources or _fresh_label(row, now, cadence) in {"current", "delayed"}
        ))
    ), None)
    list_ranked = [row for row in ranked if row is not hero_row]
    first_list_rank = 2 if hero_row is not None else 1
    if start > len(list_ranked):
        raise ValueError("invalid_cursor: offset beyond inventory")

    if format == "compact":
        return _pack_compact(
            ranked,
            list_ranked=list_ranked,
            hero_row=hero_row,
            start=start,
            limit=limit,
            snapshot_id=snapshot_id,
            digest=digest,
            reconciled=reconciled,
            now=now,
            project=project,
            recovered_view=recovered_view,
        )

    limit = max(1, min(int(limit or 40), 100))
    window = list_ranked[start: start + limit]
    rows = [
        project_contract_row(r, rank=start + first_list_rank + i, now=now, compact=False)
        for i, r in enumerate(window)
    ]
    returned = len(rows)
    more = (start + returned) < len(list_ranked)
    next_offset = start + returned
    next_cursor = None
    if more:
        next_cursor = snap.encode_cursor(
            snapshot_id=snapshot_id,
            scope_digest_value=digest,
            offset=next_offset,
        )
    hero = project_hero(hero_row, now=now) if hero_row is not None else None
    band = hero["band"] if hero is not None else "Low"
    bcl_on = _bcl_available(ranked)
    if not bcl_on:
        if hero is not None:
            hero = {**hero, "bcl": None}
        rows = [{**r, "bcl": None} for r in rows]
    body = {
        "schema_version": SCHEMA_VERSION,
        "kind": SCHEMA_KIND,
        "format": "full",
        "snapshot_id": snapshot_id,
        "scope_digest": digest,
        "ranking_version": RANKING_VERSION,
        "band": band,
        "bcl_available": bcl_on,
        "projects": _projects_contract(
            ranked, project, (*reconciled.owner_map.values(),
                              *(str(i.identity.project) for i in reconciled.survivors),
                              *(str(i.identity.project) for i in reconciled.recovered))
        ),
        "hero": hero,
        "counts": _counts_contract(ranked, now=now),
        "rows": rows,
        "timeline": _timeline_contract(ranked, now=now),
        "coverage": _coverage_contract(reconciled, project),
        "paging": {
            "cursor": next_cursor,
            "next_offset": next_offset,
            "limit": limit,
            "has_more": more,
            "returned": returned,
        },
    }
    validate_inbox_snapshot(body)
    # Transport aliases used by existing MCP/HTTP helpers and PR3 tests.
    body["next_cursor"] = next_cursor
    body["more"] = more
    return body


def _pack_compact(
    ranked: list[RankedIssue],
    *,
    list_ranked: list[RankedIssue],
    hero_row: RankedIssue | None,
    start: int,
    limit: int,
    snapshot_id: str,
    digest: str,
    reconciled: ReconciledInventory,
    now: datetime,
    project: str | None,
    recovered_view: bool,
) -> dict:
    limit = max(1, min(int(limit or 8), 20))
    first_list_rank = 2 if hero_row is not None else 1
    window = list_ranked[start:]
    hero = project_hero(hero_row, now=now) if hero_row is not None else None
    if hero is not None:
        hero = {
            **hero,
            "title": _clip_text(hero["title"], 24),
            "cause": _clip_text(hero["cause"], 100),
            "impact": _clip_text(hero["impact"], 24),
            "primary_action": _clip_text(hero["primary_action"], 24),
            "next_action": _clip_text(hero["next_action"], 110),
            "cause_parts": {
                "signature": _clip_text(hero["cause_parts"]["signature"], 16),
                "check": _clip_text(hero["cause_parts"]["check"], 16),
                "count": int(hero["cause_parts"]["count"]),
                "diff": _clip_text(hero["cause_parts"]["diff"], 12),
            },
        }
    projects = _projects_contract(ranked, project)[:8]
    counts = _counts_contract(ranked, now=now)
    timeline = _timeline_contract(ranked, now=now)
    coverage_full = _coverage_contract(reconciled, project)
    # Compact coverage: stale bit + at most two sources (budget).
    coverage = {
        "stale": bool(coverage_full["stale"]),
        "sources": list(coverage_full["sources"][:2]),
        **({"last_collection_at": coverage_full["last_collection_at"]} if "last_collection_at" in coverage_full else {}),
        **({"snapshot": coverage_full["snapshot"]} if "snapshot" in coverage_full else {}),
        **({"reason": coverage_full["reason"]} if "reason" in coverage_full else {}),
    }

    def pack(
        rows: list[dict],
        more_flag: bool,
        next_offset: int,
        *,
        hero_obj: dict | None,
        band_value: str,
    ) -> dict:
        next_cursor = None
        if more_flag:
            next_cursor = snap.encode_cursor(
                snapshot_id=snapshot_id,
                scope_digest_value=digest,
                offset=next_offset,
            )
        bcl_on = _bcl_available(ranked)
        if not bcl_on:
            if hero_obj is not None:
                hero_obj = {**hero_obj, "bcl": None}
            rows = [{**r, "bcl": None} for r in rows]
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": SCHEMA_KIND,
            "format": "compact",
            "snapshot_id": snapshot_id,
            "scope_digest": digest,
            "ranking_version": RANKING_VERSION,
            "band": band_value,
            "bcl_available": bcl_on,
            "projects": projects,
            "hero": hero_obj,
            "counts": counts,
            "rows": rows,
            "timeline": timeline,
            "coverage": coverage,
            "paging": {
                "cursor": next_cursor,
                "next_offset": next_offset,
                "limit": limit,
                "has_more": more_flag,
                "returned": len(rows),
            },
        }

    def wire_bytes(body: dict) -> int:
        return len(compact_serialize(wire_snapshot(body)))

    band = hero["band"] if hero is not None else "Low"
    chosen: list[dict] = []
    more = start < len(list_ranked)
    packed: dict | None = None

    for row in window:
        if len(chosen) >= limit:
            more = True
            break
        rank = start + first_list_rank + len(chosen)
        trial = chosen + [project_contract_row(row, rank=rank, now=now, compact=True)]
        trial_more = (start + len(trial)) < len(list_ranked)
        trial_offset = start + len(trial)
        trial_body = pack(trial, trial_more, trial_offset, hero_obj=hero, band_value=band)
        if wire_bytes(trial_body) > COMPACT_BUDGET:
            more = True
            if chosen:
                break
            # Minimum page: one row, drop hero if still over budget.
            slim = project_contract_row(row, rank=start + first_list_rank, now=now, compact=True)
            for hero_obj, band_value in ((hero, band), (None, slim["band"])):
                body = pack([slim], True, start + 1, hero_obj=hero_obj, band_value=band_value)
                if wire_bytes(body) <= COMPACT_BUDGET:
                    validate_inbox_snapshot(body)
                    chosen = [slim]
                    more = True
                    packed = body
                    break
            else:
                err = public_error(
                    "compact_overflow",
                    snapshot_id=_bound_id(snapshot_id, 16),
                    scope=digest,
                    counts={"rows": len(ranked)},
                )
                raw = compact_serialize(err)
                if len(raw) >= COMPACT_BUDGET:
                    raise ValueError("compact_overflow: inbox compact payload exceeds budget")
                return {
                    "structured": err,
                    "text": "Inbox compact overflow; restart without cursor.",
                    "bytes": len(raw),
                    "json": raw.decode("utf-8"),
                }
            break
        chosen = trial
        more = trial_more

    if packed is None:
        next_offset = start + len(chosen)
        packed = pack(chosen, more, next_offset, hero_obj=hero, band_value=band)
        while chosen and wire_bytes(packed) > COMPACT_BUDGET:
            chosen.pop()
            more = True
            next_offset = start + len(chosen)
            packed = pack(chosen, more, next_offset, hero_obj=hero, band_value=band)
        if wire_bytes(packed) > COMPACT_BUDGET:
            # Drop hero as last resort for an empty-row page.
            packed = pack(chosen, more, start + len(chosen), hero_obj=None, band_value=band)
            if wire_bytes(packed) > COMPACT_BUDGET:
                raise ValueError("compact_overflow: inbox compact payload exceeds budget")

    if not chosen and list_ranked and start < len(list_ranked):
        raise ValueError("page_empty_overflow: minimum valid page cannot fit")

    validate_inbox_snapshot(packed)
    raw = compact_serialize(wire_snapshot(packed))
    if recovered_view:
        text = f"Inbox: {len(ranked)} recovered."
    else:
        states = [_public_state(row) for row in ranked]
        text = (
            f"Inbox: {sum(state in ('Active', 'Needs decision') for state in states)} to triage; "
            f"{states.count('Needs recheck')} need recheck; {states.count('Verifying')} await verification. "
            f"{counts['new']['value']} new, {counts['regressions']['value']} regressed."
        )
    if card := packed["hero"]:
        text += f" Headline: {card['title']} ({card['state']})."
        if card["cause"] not in ("", "-"):
            text += f" Evidence: {card['cause']}"
        if card["next_action"]:
            text += f" Next: {card['next_action']}"
    elif ranked:
        text += " No current headline; open a follow-up record to see what evidence is available."
    if project and not coverage["sources"]:
        text += " No scoped source coverage reported."
    packed = {
        **packed,
        "next_cursor": packed["paging"]["cursor"],
        "more": packed["paging"]["has_more"],
    }
    return {
        "structured": packed,
        "text": text,
        "bytes": len(raw),
        "json": raw.decode("utf-8"),
    }


def scoped_public_id(row: RankedIssue, *, limit: int = 48) -> str:
    """Opaque public id scoped by project — never first-match across projects."""
    project = str(row.issue.identity.project)
    key = row.issue.identity.key
    return _bound_id(f"{project}:{key}", limit)


def resolve_public_id(
    ranked: list[RankedIssue],
    public_id: str,
    *,
    project: str | None = None,
) -> RankedIssue | None:
    """Reverse index within optional project scope — no cross-project first match."""
    for row in ranked:
        if project is not None and str(row.issue.identity.project) != str(project):
            continue
        key = row.issue.identity.key
        scoped = scoped_public_id(row, limit=48)
        if (
            key == public_id
            or scoped == public_id
            or scoped_public_id(row, limit=24) == public_id
            or _bound_id(key, 48) == public_id
            or _bound_id(key, 24) == public_id
        ):
            return row
    return None


def project_evidence(row: RankedIssue, *, limit: int = 10) -> dict:
    """Safe evidence DTO — no raw observed/expected/paths/dicts."""
    from .inbox_domain import Known

    events = []
    for ev in row.issue.evidence.events[: max(1, min(int(limit), 10))]:
        at = None
        if isinstance(ev.observed_at, Known):
            at = ev.observed_at.value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        run = str(ev.run_id.value) if isinstance(ev.run_id, Known) else None
        # Public evidence path: same allowlist as every other public string (F6).
        run_public = redact(run, 32) if run else None
        if run_public in (None, "unknown"):
            run_public = None
        elif run_public == run:
            run_public = _bound_id(run, 32)
        events.append({
            "at": at,
            "outcome": ev.outcome.value if hasattr(ev.outcome, "value") else str(ev.outcome),
            "run_id": run_public,
            "source": redact(str(ev.source.value if hasattr(ev.source, "value") else ev.source), 40),
        })
    from .inbox_domain import VerifiedRecovery

    recovered = row.issue.closure.recovery
    check = _cause_parts_for(row)["check"]
    rerun = (f"Rerun {check} and compare its result with the recorded failure." if check != "-"
             else "No failing check is named. Capture fresh evidence from the affected flow before retrying.")
    if row.triage == "verified_recovery" and isinstance(recovered, VerifiedRecovery):
        verification = "A later passing check verified recovery."
        next_step = "No further action unless a new failure is recorded."
    elif row.triage == "closed_verification_missing":
        receipts = [
            (ev.observed_at.value, ev.outcome)
            for ev in row.issue.evidence.events
            if isinstance(ev.observed_at, Known)
            and any("/ve[" in prov.record_locator for prov in ev.provenance)
        ]
        latest_at = max((at for at, _ in receipts), default=None)
        latest = {outcome.value for at, outcome in receipts if at == latest_at}
        if latest == {"failed"}:
            verification = "The latest recorded verification failed."
            next_step = "Rerun that check on the current build before treating this issue as fixed."
        else:
            verification = "Closure was reported, but no passing check verified it."
            next_step = row.issue.triage_next_step or rerun
    else:
        verification = "No verified current recovery is recorded."
        next_step = row.issue.triage_next_step or rerun
    summary = row.issue.triage_summary or "This finding has no safe diagnostic summary."
    return {
        "kind": "inbox_evidence",
        "summary": summary,
        "next_step": next_step,
        "verification": verification,
        "id": row.issue.identity.key,
        "project": redact(str(row.issue.identity.project), 64),
        "events": events,
        "title": _title_for(row),
        "state": _public_state(row),
    }
