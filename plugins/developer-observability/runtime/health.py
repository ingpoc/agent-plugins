"""Service liveness versus evidence freshness. Health never implies the data is fresh."""
from __future__ import annotations

from datetime import datetime
import json
import os
import time

FRESH_MAX_AGE_S = 86400
CLOCK_SKEW_S = 300  # 5 min: small future skew stays readable; beyond this is unknown.
NOTE = (
    "ok and liveness mean the service answered; they do not mean findings or sources are fresh. "
    "Read freshness.snapshot and freshness.sources before treating data as current."
)
# Coverage classes that are not freshness. Quiet is a successful read with no events.
COVERAGE_KEEP = frozenset({"missing", "io_error", "skipped", "deferred", "healthy_idle"})
OK_SOURCE_STATES = frozenset({"fresh", "quiet", "healthy_idle"})
FAILURE_STATES = frozenset({"missing", "io_error", "skipped", "deferred"})


def clock_now(now=None):
    """One clock for health, diagnose, projects and inbox coverage."""
    if now is not None:
        if isinstance(now, datetime):
            return now.timestamp()
        return float(now)
    raw = os.environ.get("OBSERVABILITY_NOW")
    if raw:
        try:
            return float(raw)
        except ValueError:
            parsed = _parse_stamp(raw)
            if parsed is not None:
                return parsed.timestamp()
    return time.time()


def _parse_stamp(stamp):
    if not isinstance(stamp, str) or not stamp or stamp == "unknown":
        return None
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _stamp(value):
    return value if _parse_stamp(value) is not None else None


def age_seconds(stamp, now=None):
    """Signed age in seconds: negative means the timestamp is in the future."""
    parsed = _parse_stamp(stamp)
    if parsed is None:
        return None
    return int(clock_now(now) - parsed.timestamp())


def evaluate_freshness(stamp, now=None, max_age_s=FRESH_MAX_AGE_S):
    """Read-time freshness from a timestamp and one clock. Never uses a stored label."""
    age = age_seconds(stamp, now)
    if age is None:
        return {"status": "unknown", "age_seconds": None, "reason": "no_read_time"}
    if age < -CLOCK_SKEW_S:
        return {"status": "unknown", "age_seconds": age, "reason": "future_timestamp"}
    limit = max_age_s if isinstance(max_age_s, (int, float)) and not isinstance(max_age_s, bool) and max_age_s > 0 else FRESH_MAX_AGE_S
    if age > limit:
        return {"status": "stale", "age_seconds": age, "reason": "aged"}
    return {"status": "fresh", "age_seconds": age, "reason": "within_window"}


def evaluate_snapshot(stamp, now=None, max_age_s=FRESH_MAX_AGE_S):
    """Snapshot-level state uses the same timestamp function as sources."""
    return evaluate_freshness(stamp, now=now, max_age_s=max_age_s)


def _count(value):
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _read_ok(item):
    return item.get("read_in_collect") is True or item.get("read") is True


def _last_read_stamp(item):
    for key in ("last_received_at", "collector_heartbeat_at"):
        stamp = _stamp(item.get(key))
        if stamp:
            return stamp
    return None


def _state(status, age, reason):
    return {"status": status, "age_seconds": age, "reason": reason}


def evaluate_source(item, now=None):
    """One source-state for every reader: missing, quiet, fresh, stale, unknown.

    Coverage failures (io_error, skipped, deferred) and on-demand healthy_idle stay
    distinct. Quiet means the source was read and has no events; freshness then
    comes from the last successful read, never from a missing event stamp.
    """
    item = item if isinstance(item, dict) else {}
    stored = item.get("status") if isinstance(item.get("status"), str) else None
    missing = item.get("missing")
    if missing is True or _count(missing) or stored == "missing":
        return _state("missing", None, "cannot_read")
    if stored in {"io_error", "skipped", "deferred"} or item.get("deferred") or _count(item.get("io_errors")) or _count(item.get("skipped")):
        status = stored if stored in {"io_error", "skipped", "deferred"} else (
            "deferred" if item.get("deferred") else "io_error" if _count(item.get("io_errors")) else "skipped"
        )
        return _state(status, age_seconds(item.get("last_event_at"), now), status)

    stale_after = item.get("stale_after_s") if isinstance(item.get("stale_after_s"), (int, float)) else FRESH_MAX_AGE_S
    event_stamp = _stamp(item.get("last_event_at"))
    on_demand = item.get("on_demand") is True or stored == "healthy_idle"

    if event_stamp:
        evaluated = evaluate_freshness(event_stamp, now=now, max_age_s=stale_after)
        if evaluated["reason"] == "future_timestamp":
            return evaluated
        if on_demand and evaluated["status"] == "stale":
            return _state("healthy_idle", evaluated["age_seconds"], "on_demand_idle")
        return evaluated

    if on_demand and _read_ok(item):
        read_stamp = _last_read_stamp(item)
        evaluated = evaluate_freshness(read_stamp, now=now, max_age_s=stale_after) if read_stamp else None
        if evaluated and evaluated["reason"] == "future_timestamp":
            return evaluated
        age = evaluated["age_seconds"] if evaluated else None
        return _state("healthy_idle", age, "on_demand_idle")

    if _read_ok(item):
        read_stamp = _last_read_stamp(item)
        if not read_stamp:
            return _state("unknown", None, "no_read_time")
        evaluated = evaluate_freshness(read_stamp, now=now, max_age_s=stale_after)
        if evaluated["reason"] == "future_timestamp":
            return evaluated
        if evaluated["status"] == "stale":
            return _state("stale", evaluated["age_seconds"], "aged")
        return _state("quiet", evaluated["age_seconds"], "no_events")

    return _state("unknown", None, "no_read_time")


def source_is_gap(status):
    """A successfully read quiet or fresh source is not a coverage gap."""
    return status not in OK_SOURCE_STATES


def _collected_findings(config=None):
    from findings_path import resolve_findings_path
    path = resolve_findings_path(config)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def freshness_block(now=None):
    """Snapshot and per-source freshness from timestamps at read time."""
    now = clock_now(now)
    data = _collected_findings()
    if data is None:
        return {
            "snapshot": "unavailable",
            "generated_at": None,
            "age_seconds": None,
            "reason": None,
            "sources": [],
        }
    generated_at = data.get("generated_at") if isinstance(data.get("generated_at"), str) else None
    snapshot = evaluate_snapshot(generated_at, now=now)
    coverage = data.get("coverage") if isinstance(data.get("coverage"), dict) else {}
    details = data.get("coverage_details") if isinstance(data.get("coverage_details"), dict) else {}
    sources = []
    for source in sorted(set(coverage) | set(details)):
        if not isinstance(source, str) or not source:
            continue
        item = details.get(source) if isinstance(details.get(source), dict) else {}
        evaluated = evaluate_source(item, now=now)
        last_event_at = item.get("last_event_at") if isinstance(item, dict) else None
        sources.append({
            "source": source,
            "status": evaluated["status"],
            "age_seconds": evaluated["age_seconds"],
            "reason": evaluated.get("reason"),
            "last_event_at": last_event_at if isinstance(last_event_at, str) else None,
        })
    return {
        "snapshot": snapshot["status"],
        "generated_at": generated_at,
        "age_seconds": snapshot["age_seconds"],
        "reason": snapshot.get("reason"),
        "sources": sources,
    }


def health_payload(*, service, plugin_version, mcp_dependency=None, now=None, liveness_extra=None):
    """Liveness of this process, plus a separate freshness block. ok is never data freshness."""
    payload = {
        "ok": True,
        "service": service,
        "plugin_version": plugin_version,
        "liveness": {"ok": True, "service": service, **(liveness_extra or {})},
        "freshness": freshness_block(now=now),
        "note": NOTE,
    }
    if mcp_dependency is not None:
        payload["mcp_dependency"] = mcp_dependency
    return payload
