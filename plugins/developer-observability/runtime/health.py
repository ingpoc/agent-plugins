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
COVERAGE_KEEP = frozenset({"missing", "io_error", "skipped", "deferred", "healthy_idle"})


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
        return {"status": "unknown", "age_seconds": None, "reason": None}
    if age < -CLOCK_SKEW_S:
        return {"status": "unknown", "age_seconds": age, "reason": "future_timestamp"}
    limit = max_age_s if isinstance(max_age_s, (int, float)) and not isinstance(max_age_s, bool) and max_age_s > 0 else FRESH_MAX_AGE_S
    if age > limit:
        return {"status": "stale", "age_seconds": age, "reason": None}
    return {"status": "fresh", "age_seconds": age, "reason": None}


def evaluate_source(item, now=None, *, health_labels=False):
    """Source freshness at read time. Coverage classes that are not freshness stay."""
    item = item if isinstance(item, dict) else {}
    stored = item.get("status") if isinstance(item.get("status"), str) else None
    if item.get("missing") or stored == "missing":
        return {"status": "missing", "age_seconds": None, "reason": None}
    if stored in {"io_error", "skipped", "deferred"}:
        return {"status": stored, "age_seconds": age_seconds(item.get("last_event_at"), now), "reason": None}
    stale_after = item.get("stale_after_s") if isinstance(item.get("stale_after_s"), (int, float)) else FRESH_MAX_AGE_S
    evaluated = evaluate_freshness(item.get("last_event_at"), now=now, max_age_s=stale_after)
    if stored == "healthy_idle" and evaluated.get("reason") != "future_timestamp":
        status = "fresh" if health_labels else "healthy_idle"
        return {"status": status, "age_seconds": evaluated["age_seconds"], "reason": None}
    if health_labels:
        return evaluated
    if evaluated["status"] == "fresh":
        return {"status": "collected", "age_seconds": evaluated["age_seconds"], "reason": None}
    return evaluated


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
    snapshot = evaluate_freshness(generated_at, now=now)
    coverage = data.get("coverage") if isinstance(data.get("coverage"), dict) else {}
    details = data.get("coverage_details") if isinstance(data.get("coverage_details"), dict) else {}
    sources = []
    for source in sorted(set(coverage) | set(details)):
        if not isinstance(source, str) or not source:
            continue
        item = details.get(source) if isinstance(details.get(source), dict) else {}
        evaluated = evaluate_source(item, now=now, health_labels=True)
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
