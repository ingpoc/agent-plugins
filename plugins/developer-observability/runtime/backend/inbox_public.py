"""Public Inbox snapshot DTOs and wire-contract validator (PR 3a).

PR 3 emits this payload; PR 4's UI reads it. This module owns the closed public
shape only — no server, viewer, or ranking wiring.

Illegal states are rejected at parse: unknown fields, wrong types, bad band/state
words, and BCL fields when the snapshot has no BCL layer.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping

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
    last_seen: str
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
    last_seen: str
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


@dataclass(frozen=True)
class CoverageStaleness:
    stale: bool
    sources: tuple[CoverageSource, ...]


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
        last_seen=_timestamp(obj["last_seen"], "hero.last_seen"),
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
    rank = _int(obj["rank"], f"rows[{index}].rank", minimum=1, maximum=_MAX_ROWS + 1)
    return InboxRow(
        id=_id(obj["id"], f"rows[{index}].id"),
        rank=rank,
        title=_text(obj["title"], f"rows[{index}].title"),
        project=_project(obj["project"], f"rows[{index}].project"),
        score=_score(obj["score"], f"rows[{index}].score"),
        band=_band(obj["band"], f"rows[{index}].band"),
        state=_state(obj["state"], f"rows[{index}].state"),
        flag=_flag(obj["flag"], f"rows[{index}].flag"),
        last_seen=_timestamp(obj["last_seen"], f"rows[{index}].last_seen"),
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
    _exact_keys(obj, {"stale", "sources"}, "coverage")
    sources_raw = obj["sources"]
    if not isinstance(sources_raw, list):
        raise InboxPublicError("invalid_coverage_sources")
    sources: list[CoverageSource] = []
    for index, item in enumerate(sources_raw):
        src = _object(item, f"coverage.sources[{index}]")
        _exact_keys(src, {"source", "status"}, f"coverage.sources[{index}]")
        sources.append(
            CoverageSource(
                source=_text(src["source"], f"coverage.sources[{index}].source", max_len=64),
                status=_text(src["status"], f"coverage.sources[{index}].status", max_len=32),
            )
        )
    return CoverageStaleness(stale=_bool(obj["stale"], "coverage.stale"), sources=tuple(sources))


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
