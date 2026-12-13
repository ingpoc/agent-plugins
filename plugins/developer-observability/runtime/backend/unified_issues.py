"""Phase-1 unified read-only Inbox: BCL tracker issues + collector findings.

Ranking version: inbox-priority-v1. Schema: unified-issue/v2.
Formula (section 2.2): Priority = round((40I + 25R + 15G + 10A + 10B) × F).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .finding_text import redact

RANKING_VERSION = "inbox-priority-v1"
SCHEMA_VERSION = "unified-issue/v2"
STALE_AFTER = timedelta(hours=24)
DELAYED_AFTER = timedelta(hours=6)
COMPACT_BUDGET = 2999  # strictly < 3000 UTF-8 bytes on final serialization
FAIL_KINDS = frozenset({"fail", "review_failed", "owner_rejected", "blocked"})
_FAIL_OUTCOMES = frozenset({"fail", "error", "failed", "tool_error", "failure"})
_PASS_OUTCOMES = frozenset({"recovered", "ok", "pass", "success"})
# Explicit policy: e2e scratch trackers are not production Inbox inventory.
SCRATCH_PROJECTS = frozenset({"bcl-e2e-scratch"})
SCRATCH_REASON = "scratch_project_excluded_by_policy"
ERROR_ALLOWLIST = frozenset({
    "tracker_unavailable", "findings_missing", "findings_unreadable",
    "invalid_project", "inbox_unavailable", "backend_unavailable",
    "snapshot_changed", "invalid_cursor", "compact_overflow",
    "missing_state", "findings_invalid", "issue_not_found", "invalid_issue",
})

I_CRITICAL_WORKFLOW = 1.0
I_RELEASE_BLOCKER = 0.8
I_FUNCTIONAL = 0.6
I_DEGRADATION = 0.4
I_INCONVENIENCE = 0.2
I_UNKNOWN = 0.4

F_CURRENT = 1.0
F_DELAYED = 0.8
F_STALE = 0.55
F_UNKNOWN = 0.4

# Production collector keys are hex; storage keys use sto-…; both are mergeable.
COLLECTOR_KEY_RE = re.compile(r"\b((?:col|sto)-[a-f0-9]{8,})\b", re.I)
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}$")
# Standalone secret-shaped tokens must never survive as public ids
UNSAFE_ID_RE = re.compile(r"(?i)(?:^|[^A-Za-z0-9])(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})")


def _now():
    return datetime.now(timezone.utc)


def _parse(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, dict):
        return _parse(value.get("at") or value.get("timestamp") or value.get("finished_at") or value.get("updated_at"))
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _age_days(then, now=None):
    then = _parse(then)
    if then is None:
        return None
    now = now or _now()
    return max(0.0, (now - then).total_seconds() / 86400.0)


def _sha(parts) -> str:
    blob = "|".join(str(p) for p in parts)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def derive_project(finding: dict) -> str:
    """Prefer latest_evidence.project; then source / workflow_id / owner_ref; else unassigned."""
    evidence = finding.get("latest_evidence")
    if isinstance(evidence, dict):
        value = evidence.get("project")
        if isinstance(value, str) and value.strip():
            return value.strip()
    for key in ("project", "project_id"):
        value = finding.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    source = str(finding.get("source") or "")
    if ":" in source:
        head = source.split(":", 1)[0].strip()
        if head:
            return head
    skip = {"wf", "owner", "step", "source"}
    for key in ("workflow_id", "owner_ref"):
        raw = str(finding.get(key) or "")
        for token in re.findall(r"[a-z0-9][a-z0-9._-]{1,64}", raw, flags=re.I):
            if token.lower() not in skip:
                return token
    return "unassigned"


def impact_I(record: dict) -> tuple[float, str]:
    """Map explicit categories first; free-text alone does not justify high impact."""
    kind = str(record.get("kind") or "").lower()
    severity = str(record.get("severity") or record.get("status_raw") or "").lower()
    title = str(record.get("title") or record.get("headline") or "").lower()
    impact_text = str(record.get("impact") or "").strip()
    declared = str(record.get("declared_impact") or "").strip()
    category = str(
        record.get("impact_category")
        or record.get("declared_impact_category")
        or ""
    ).strip().lower()
    # Explicit category / enum first (BCL declared impact category, collector kind)
    explicit = category or declared.lower() or impact_text.lower()
    explicit_map = {
        "critical_workflow_failure": (I_CRITICAL_WORKFLOW, "critical_workflow_failure"),
        "critical_workflow": (I_CRITICAL_WORKFLOW, "critical_workflow_failure"),
        "release_blocker": (I_RELEASE_BLOCKER, "release_blocker"),
        "functional_failure": (I_FUNCTIONAL, "functional_failure"),
        "measurable_degradation": (I_DEGRADATION, "measurable_degradation"),
        "inconvenience": (I_INCONVENIENCE, "inconvenience"),
        "unknown_impact": (I_UNKNOWN, "unknown_impact"),
        "unknown": (I_UNKNOWN, "unknown_impact"),
    }
    if explicit in explicit_map:
        return explicit_map[explicit]
    if kind in {"storage"}:
        return I_DEGRADATION, "measurable_degradation"
    if kind in {"failure"}:
        return I_FUNCTIONAL, "functional_failure"
    if kind in {"latency_hotspot", "turn_latency", "redundancy"}:
        return I_DEGRADATION, "measurable_degradation"
    if kind in {"island_layout"}:
        return I_INCONVENIENCE, "inconvenience"
    # Corroborated operational failure only — not free-text "release notes contain a typo"
    error_class = str(record.get("error_class") or "").lower()
    evidence = record.get("latest_evidence") if isinstance(record.get("latest_evidence"), dict) else {}
    corroborated = bool(evidence.get("outcome") in _FAIL_OUTCOMES or error_class in _FAIL_OUTCOMES)
    blob = f"{severity} {title}".lower()
    if corroborated and "critical" in blob and ("workflow" in blob or "outage" in blob):
        return I_CRITICAL_WORKFLOW, "critical_workflow_failure"
    if corroborated and any(tok in blob for tok in ("release blocker", "merge gate", "ci red")):
        return I_RELEASE_BLOCKER, "release_blocker"
    if severity in {"failing", "failed", "regressed"} and (corroborated or kind == "tracker"):
        # Tracker severity alone is not impact; need declared category or evidence
        if impact_text.lower() in explicit_map:
            return explicit_map[impact_text.lower()]
        return I_UNKNOWN, "unknown_impact"
    if severity in {"blocked", "untested", "in_progress"}:
        return I_UNKNOWN, "unknown_impact"
    # Free text alone → uncertain
    return I_UNKNOWN, "unknown_impact"


def recurrence_R(failed_runs_30d: int | None) -> tuple[float, str]:
    if failed_runs_30d is None:
        return 0.0, "unknown"
    return min(1.0, math.log2(1 + max(0, int(failed_runs_30d))) / 4.0), "observed"


def regression_G(is_regression: bool | None) -> tuple[float, str]:
    if is_regression is None:
        return 0.0, "unknown"
    return (1.0 if is_regression else 0.0), "observed"


def age_A(unresolved_days: float | None) -> tuple[float, str]:
    if unresolved_days is None:
        return 0.0, "unknown"
    return min(1.0, float(unresolved_days) / 30.0), "observed"


def breadth_B(combos: int | None) -> tuple[float, str]:
    if combos is None:
        return 0.0, "unknown"
    return min(1.0, float(combos) / 4.0), "observed"


def freshness_F(source_ages: list[timedelta | None], now=None) -> tuple[float, str]:
    """Unknown timestamps stay unknown — never treat missing evidence as current."""
    ages = [a for a in source_ages if a is not None]
    if not ages:
        return F_UNKNOWN, "unknown"
    oldest = max(ages)
    if oldest <= DELAYED_AFTER:
        return F_CURRENT, "current"
    if oldest <= STALE_AFTER:
        return F_DELAYED, "delayed"
    return F_STALE, "stale"


def score_priority(*, I, R, G, A, B, F, i_label: str | None = None) -> dict:
    raw = (40 * I + 25 * R + 15 * G + 10 * A + 10 * B) * F
    score = int(round(raw))
    if score >= 80:
        band = "Critical"
    elif score >= 60:
        band = "High"
    elif score >= 35:
        band = "Medium"
    else:
        band = "Low"
    return {
        "score": score,
        "band": band,
        "raw": raw,
        "components": {
            "I": I, "R": R, "G": G, "A": A, "B": B, "F": F,
            "weights": {"I": 40, "R": 25, "G": 15, "A": 10, "B": 10},
        },
        "ranking_version": RANKING_VERSION,
        "why": (
            f"I={I:.2f} R={R:.2f} G={G:.2f} A={A:.2f} B={B:.2f} F={F:.2f} "
            f"→ round((40I+25R+15G+10A+10B)×F)={score} ({band})"
        ),
        "consequence": _consequence(band, I, i_label),
    }


def _consequence(band: str, I: float, i_label: str | None = None) -> str:
    if i_label == "unknown_impact":
        return "Impact uncertain — gather evidence before escalating"
    if band == "Critical" or I >= 1.0:
        return "Critical workflow failure — act first"
    if I >= 0.8:
        return "Release blocker — clears the path to ship"
    if I >= 0.6:
        return "Functional failure — user-visible break"
    if I >= 0.4:
        return "Measurable degradation — watch and triage"
    return "Low urgency — inconvenience or uncertain impact"


def golden_score_example() -> dict:
    return score_priority(
        I=I_RELEASE_BLOCKER,
        R=recurrence_R(7)[0],
        G=1.0,
        A=age_A(10)[0],
        B=breadth_B(4)[0],
        F=F_CURRENT,
    )


def _execution_ref(row: dict) -> str | None:
    """Stable identity for one failed execution; prefer run_id / event_id / job|check ref."""
    for key in ("run_id", "event_id", "execution_id"):
        value = row.get(key)
        if value:
            return f"{key}:{value}"
    ref = str(row.get("ref") or "")
    if ref.startswith(("job:", "check:")):
        return ref
    return None


def _collector_failed_30d(finding: dict, now) -> tuple[int | None, str]:
    """Distinct failed executions in 30 days; prefer execution identity over timestamp."""
    window = now - timedelta(days=30)
    timeline = finding.get("event_timeline")
    if isinstance(timeline, list) and timeline:
        ids = set()
        for row in timeline:
            if not isinstance(row, dict):
                continue
            if str(row.get("outcome") or "").lower() not in _FAIL_OUTCOMES:
                continue
            # Storage threshold observations are not failed executions
            if str(row.get("kind") or row.get("source") or "").lower() in {"storage_threshold", "threshold"}:
                continue
            at = _parse(row.get("event_at") or row.get("at"))
            if at is not None and at < window:
                continue
            ref = _execution_ref(row)
            if ref is None:
                safe = row.get("safe_evidence") if isinstance(row.get("safe_evidence"), dict) else {}
                run_ref = safe.get("run_ref") or row.get("run_ref")
                if run_ref:
                    ref = f"run_ref:{run_ref}"
            if ref is None and at is not None:
                # Same timestamp alone can mirror one execution — collapse
                ref = f"at:{at.isoformat()}"
            if ref:
                ids.add(ref)
        if ids:
            return len(ids), "observed"
        return None, "unknown"
    times = finding.get("failure_attempt_times")
    complete = finding.get("failure_attempt_times_complete")
    refs = finding.get("failure_attempt_refs")
    if isinstance(refs, list) and refs:
        ids = {str(r) for r in refs if r}
        if ids:
            return len(ids), "observed"
    if isinstance(times, list) and times:
        # Prefer paired execution refs when present; else collapse mirrored timestamps
        seen = set()
        for i, t in enumerate(times):
            at = _parse(t)
            if at is None or at < window:
                continue
            if isinstance(refs, list) and i < len(refs) and refs[i]:
                seen.add(str(refs[i]))
            else:
                seen.add(at.isoformat())
        if complete is False and not seen:
            return None, "unknown"
        return len(seen), "observed"
    # attempts alone without dated distinct executions → unknown
    return None, "unknown"


def _bcl_failed_30d(issue: dict, now) -> tuple[int | None, str]:
    """Distinct failed job:/check: executions in 30 days; prefer run_id / check_id identity."""
    window = now - timedelta(days=30)
    ids = set()
    for event in issue.get("events") or []:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("kind") or "")
        if kind not in FAIL_KINDS:
            continue
        at = _parse(event.get("at"))
        if at is None or at < window:
            continue
        ref = _execution_ref(event)
        if ref is None:
            for key in ("run_id", "check_id", "id"):
                if event.get(key):
                    ref = f"{key}:{event[key]}"
                    break
        if ref is None:
            # owner_rejected / blocked without an execution ref does not count as a run
            if kind in {"owner_rejected", "blocked"}:
                continue
            # first-seen-only history without execution identity stays unknown contributor
            continue
        # Normalize check:current:OBS-02 collapse: keep check_id + run when both present
        if ref.startswith("check:") and event.get("run_id"):
            ref = f"run_id:{event['run_id']}|{ref}"
        ids.add(ref)
    if ids:
        return len(ids), "observed"
    # First-seen / admin dates alone must not become observed-zero recurrence
    return None, "unknown"


def _first_seen_at(issue_or_finding: dict):
    first = issue_or_finding.get("first_seen")
    if isinstance(first, dict):
        return _parse(first.get("at"))
    for key in ("first_seen", "first_seen_at", "created_at"):
        at = _parse(issue_or_finding.get(key))
        if at:
            return at
    observed = issue_or_finding.get("observed")
    if isinstance(observed, str):
        # best-effort ISO prefix only; do not invent
        at = _parse(observed[:25] if len(observed) > 25 else observed)
        if at:
            return at
    return None


def _observation_at(issue: dict):
    """Latest supporting observation time. Never uses request snapshot_at."""
    candidates = []
    for key in ("last_seen_at", "last_seen"):
        at = _parse(issue.get(key))
        if at:
            candidates.append(at)
    last_ev = issue.get("last_evidence")
    if isinstance(last_ev, dict):
        at = _parse(last_ev)
        if at:
            candidates.append(at)
    elif last_ev:
        at = _parse(last_ev)
        if at:
            candidates.append(at)
    for event in issue.get("events") or []:
        if isinstance(event, dict):
            at = _parse(event.get("at"))
            if at:
                candidates.append(at)
    for row in issue.get("verification_evidence") or []:
        if isinstance(row, dict):
            at = _parse(row.get("timestamp") or row.get("at"))
            if at:
                candidates.append(at)
    raw = issue.get("raw") if isinstance(issue.get("raw"), dict) else {}
    for row in raw.get("verification_evidence") or []:
        if isinstance(row, dict):
            at = _parse(row.get("timestamp") or row.get("at"))
            if at:
                candidates.append(at)
    return max(candidates) if candidates else None


def _comparable_regression(finding: dict) -> bool | None:
    """True only when failure follows verified recovery on comparable scope, chronologically."""
    status = str(finding.get("status") or "").lower()
    recoveries = finding.get("confirmed_recovery_count")
    if status == "recovered":
        return False
    if status == "stale":
        return False
    timeline = finding.get("event_timeline")
    if not isinstance(timeline, list) or not timeline:
        # Declared regressed / recovery count without ordered evidence stays unknown
        return None
    ordered = sorted(
        (row for row in timeline if isinstance(row, dict)),
        key=lambda row: _parse(row.get("event_at") or row.get("at")) or datetime.min.replace(tzinfo=timezone.utc),
    )
    saw_recovery = False
    recovery_scope = None
    for row in ordered:
        outcome = str(row.get("outcome") or "").lower()
        scope = row.get("scope") or row.get("workflow_id") or row.get("step_id")
        if outcome in _PASS_OUTCOMES:
            saw_recovery = True
            recovery_scope = scope
        elif saw_recovery and outcome in _FAIL_OUTCOMES:
            # Require affirmative comparable scope — missing scope is not comparable
            if recovery_scope is not None and scope is not None and scope == recovery_scope:
                return True
            if recovery_scope is not None and scope is not None and scope != recovery_scope:
                continue
            # Both scopes missing → not comparable
            continue
    if status == "regressed" and isinstance(recoveries, int) and recoveries > 0 and not saw_recovery:
        return None
    return None


def _breadth_pairs(record: dict) -> set[tuple[str, str]] | None:
    """Distinct evidenced (project, harness) pairs. Never invent a project-only pair."""
    pairs: set[tuple[str, str]] = set()
    scopes = record.get("affected_scopes") or record.get("breadth_scopes")
    if isinstance(scopes, list):
        for item in scopes:
            if isinstance(item, dict):
                project = str(item.get("project") or item.get("project_id") or "").strip()
                harness = str(item.get("harness") or item.get("runtime") or "").strip()
                if project and harness:
                    pairs.add((project, harness))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                project, harness = str(item[0]).strip(), str(item[1]).strip()
                if project and harness:
                    pairs.add((project, harness))
            # bare string scopes are not (project, harness) pairs
    matrix = record.get("harness_matrix")
    if isinstance(matrix, list):
        for item in matrix:
            if isinstance(item, dict):
                project = str(item.get("project") or record.get("project_id") or "").strip()
                harness = str(item.get("harness") or item.get("name") or item.get("id") or "").strip()
                if project and harness:
                    pairs.add((project, harness))
            elif isinstance(item, str) and item.strip() and record.get("project_id"):
                pairs.add((str(record["project_id"]), item.strip()))
    if isinstance(matrix, dict):
        for harness, meta in matrix.items():
            if harness in {"combos", "count"}:
                continue
            project = str(record.get("project_id") or "").strip()
            if isinstance(meta, dict):
                project = str(meta.get("project") or project).strip()
            if project and harness:
                pairs.add((project, str(harness)))
    if pairs:
        return pairs
    # Explicit validated combo count only when pairs themselves are absent
    combos = record.get("breadth_combos") or record.get("affected_combo_count")
    if isinstance(combos, int) and combos > 0:
        return {("__explicit__", str(i)) for i in range(combos)}
    return None


def _breadth_combos(record: dict) -> int | None:
    """Derive breadth from evidenced (project, harness) pairs only; otherwise unknown."""
    pairs = _breadth_pairs(record)
    if pairs is None:
        return None
    return len(pairs)


def _confirmed_critical(*, i_label: str, freshness: str, triage: str, status: str) -> bool:
    """Critical confirmation is independent of the numeric score band."""
    if triage in {"hidden_resolved", "parked"}:
        return False
    if status in {"recovered", "resolved", "parked"}:
        return False
    if freshness != "current":
        return False
    return i_label == "critical_workflow_failure"


def _safe_issue_id(value: str, *, fallback_parts) -> str:
    text = str(value or "").strip()
    if not text or text.startswith(("/", "~")) or UNSAFE_ID_RE.search(text):
        return "id-" + _sha(fallback_parts)
    if text.startswith("sk-") or "sk-" in text.split(":")[-1]:
        return "id-" + _sha(fallback_parts)
    if SAFE_ID_RE.match(text):
        return text
    return "id-" + _sha(fallback_parts)


def _normalize_verification_evidence(rows) -> list:
    """Retain only allowlisted verification fields — never observed blobs or paths."""
    out = []
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = {}
        for key in ("timestamp", "at", "check_id", "id", "run_id", "outcome", "verdict", "status"):
            if row.get(key) is not None and key != "observed":
                item[key] = row[key]
        if item.get("timestamp") or item.get("at"):
            out.append(item)
    return out


def _latest_support_ts(row: dict):
    """Latest supporting observation used for equal-score tie-breaks."""
    candidates = []
    for key in ("latest_observation", "last_seen", "last_seen_at"):
        at = _parse(row.get(key))
        if at:
            candidates.append(at)
    for event in row.get("events") or []:
        if isinstance(event, dict):
            at = _parse(event.get("at"))
            if at:
                candidates.append(at)
    for item in row.get("verification_evidence") or []:
        if isinstance(item, dict):
            at = _parse(item.get("timestamp") or item.get("at"))
            if at:
                candidates.append(at)
    return max(candidates) if candidates else None


def finding_to_record(finding: dict, *, generated_at=None, now=None) -> dict:
    now = now or _now()
    project = derive_project(finding)
    bare_id = str(finding.get("finding_key") or finding.get("id") or _sha(["finding", str(finding)]))
    issue_id = _safe_issue_id(bare_id, fallback_parts=["finding", bare_id, project])
    status = str(finding.get("status") or "active").lower()
    first = finding.get("first_seen")
    last = finding.get("last_seen")
    failed, r_lab_hint = _collector_failed_30d(finding, now)
    is_regression = _comparable_regression(finding)
    first_dt = _first_seen_at(finding) or _parse(first)
    unresolved_days = None
    # Score unresolved stale findings for age too — only resolved/recovered drop age
    if status not in {"recovered", "resolved"} and first_dt is not None:
        unresolved_days = _age_days(first_dt, now)
    source_age = None
    last_dt = _parse(last) or _observation_at(finding)
    if last_dt is not None:
        source_age = now - last_dt
    I, i_label = impact_I({**finding, "title": finding.get("headline"), "kind": finding.get("kind")})
    R, r_lab = recurrence_R(failed)
    if r_lab_hint == "unknown" and failed is None:
        r_lab = "unknown"
    G, g_lab = regression_G(is_regression)
    A, a_lab = age_A(unresolved_days)
    breadth_record = {
        **finding,
        "project_id": project,
        "affected_scopes": finding.get("affected_scopes") or finding.get("breadth_scopes"),
        "harness_matrix": finding.get("harness_matrix"),
        "breadth_combos": finding.get("breadth_combos"),
    }
    B, b_lab = breadth_B(_breadth_combos(breadth_record))
    F, f_lab = freshness_F([source_age], now=now)
    if status == "stale":
        F, f_lab = F_STALE, "stale"
    ranking = score_priority(I=I, R=R, G=G, A=A, B=B, F=F, i_label=i_label)
    if status == "recovered":
        triage = "hidden_resolved"
    elif status == "stale" or f_lab == "stale":
        triage = "needs_recheck"
    else:
        triage = "triage"
    confirmed_critical = _confirmed_critical(
        i_label=i_label, freshness=f_lab, triage=triage, status=status,
    )
    title = redact(str(finding.get("headline") or issue_id), 160)
    project_id = redact(str(project), 64) if ("/" in str(project) or str(project).startswith("~")) else project
    return {
        "schema_version": SCHEMA_VERSION,
        "issue_id": issue_id,
        "aliases": [],
        "fingerprint": _sha(["finding", issue_id]),
        "fingerprint_version": "v1",
        "project_id": project_id,
        "owner_ref": finding.get("owner_ref"),
        "title": title,
        "summary": title,
        "kind": finding.get("kind") or "unknown",
        "impact": i_label,
        "severity": status,
        "done_when": None,
        "triage_state": triage,
        "workflow_state": None,
        "observed_condition": status,
        "verification_state": "independent",
        "independent": True,
        "first_seen": first,
        "last_seen": last,
        "failed_runs_30d": failed,
        "affected_scopes": breadth_record.get("affected_scopes") or [project_id],
        "regression_of": None,
        "score": ranking["score"],
        "score_components": {
            **ranking["components"],
            "labels": {"I": i_label, "R": r_lab, "G": g_lab, "A": a_lab, "B": b_lab, "F": f_lab},
            "why": ranking["why"],
            "consequence": ranking["consequence"],
        },
        "ranking_version": RANKING_VERSION,
        "freshness": f_lab,
        "band": ranking["band"],
        "why": ranking["why"],
        "consequence": ranking["consequence"],
        "source_refs": [{"kind": "collector_finding", "id": issue_id}],
        "provenance": "observed",
        "confidence": "medium",
        "source_family": "collector",
        "default_view": triage == "triage",
        "latest_observation": last or generated_at,
        "events": [
            {"kind": str(row.get("outcome") or row.get("kind") or ""),
             "at": row.get("event_at") or row.get("at"),
             "ref": _execution_ref(row)}
            for row in (finding.get("event_timeline") or [])
            if isinstance(row, dict)
        ],
        "confirmed_critical": confirmed_critical,
        "next_action": "inspect" if triage == "triage" else ("recheck" if triage == "needs_recheck" else "none"),
    }


def _bcl_regression(issue: dict, state: str) -> bool | None:
    """Regression only with comparable-scope recovery then failure; ordered affirmative proof."""
    if state == "resolved":
        return False
    events = [e for e in (issue.get("events") or []) if isinstance(e, dict)]
    ordered = sorted(
        events,
        key=lambda e: _parse(e.get("at")) or datetime.min.replace(tzinfo=timezone.utc),
    )
    saw_pass = False
    recovery_scope = None
    for event in ordered:
        kind = str(event.get("kind") or "")
        scope = event.get("scope") or event.get("workflow_id") or event.get("step_id")
        if kind in {"pass", "resolved", "verified", "ok"}:
            saw_pass = True
            recovery_scope = scope
        elif saw_pass and kind in FAIL_KINDS and _execution_ref(event):
            if recovery_scope is not None and scope is not None and scope == recovery_scope:
                return True
            if recovery_scope is None or scope is None:
                continue
    if state == "regressed":
        # Declared regressed without comparable recovery→failure proof stays unknown
        return None
    # A pass alone (or failure-before-pass) is not regression
    return None


def bcl_to_record(issue: dict, *, now=None, project_id: str, collector_refs: list | None = None) -> dict:
    now = now or _now()
    bare_id = str(issue.get("id") or issue.get("issue_id") or "")
    issue_id = _safe_issue_id(f"{project_id}:{bare_id}", fallback_parts=["bcl", project_id, bare_id])
    state = str(issue.get("state") or "untested").lower()
    first_dt = _first_seen_at(issue)
    first = issue.get("first_seen")
    if isinstance(first, dict):
        first_at = first.get("at")
    else:
        first_at = first
    # Preserve normalized verification evidence dates for freshness (no observed blobs)
    verification_evidence = _normalize_verification_evidence(issue.get("verification_evidence"))
    raw = issue.get("raw") if isinstance(issue.get("raw"), dict) else {}
    for row in _normalize_verification_evidence(raw.get("verification_evidence")):
        if row not in verification_evidence:
            verification_evidence.append(row)
    issue_for_obs = {**issue, "verification_evidence": verification_evidence}
    obs_at = _observation_at(issue_for_obs)
    last = issue.get("last_seen_at")
    if not last and obs_at:
        last = obs_at.isoformat()
    failed, _ = _bcl_failed_30d(issue, now)
    is_regression = _bcl_regression(issue, state)
    unresolved_days = None if state in {"resolved", "parked"} else (
        _age_days(first_dt, now) if first_dt is not None else None
    )
    source_age = (now - obs_at) if obs_at is not None else None
    I, i_label = impact_I({
        "kind": "tracker",
        "title": issue.get("title"),
        "severity": state,
        "status_raw": issue.get("status_raw"),
        "impact": issue.get("impact"),
        "declared_impact": issue.get("impact"),
    })
    R, r_lab = recurrence_R(failed)
    G, g_lab = regression_G(is_regression)
    A, a_lab = age_A(unresolved_days)
    B, b_lab = breadth_B(_breadth_combos({
        **issue,
        "project_id": project_id,
        "affected_scopes": issue.get("affected_scopes") or issue.get("breadth_scopes"),
        "harness_matrix": issue.get("harness_matrix"),
        "breadth_combos": issue.get("breadth_combos"),
    }))
    F, f_lab = freshness_F([source_age], now=now)
    ranking = score_priority(I=I, R=R, G=G, A=A, B=B, F=F, i_label=i_label)
    if state == "parked":
        triage = "parked"
    elif state == "resolved":
        triage = "hidden_resolved"
    elif f_lab == "stale":
        triage = "needs_recheck"
    else:
        triage = "workflow"
    confirmed_critical = _confirmed_critical(
        i_label=i_label, freshness=f_lab, triage=triage, status=state,
    )
    title = redact(str(issue.get("title") or bare_id), 160)
    aliases = list(collector_refs or [])
    return {
        "schema_version": SCHEMA_VERSION,
        "issue_id": issue_id,
        "bare_id": bare_id,
        "aliases": aliases,
        "fingerprint": _sha(["bcl", project_id, bare_id]),
        "fingerprint_version": "v1",
        "project_id": project_id,
        "area": issue.get("area"),  # component field — not project
        "owner_ref": None,
        "title": title,
        "summary": redact(str(issue.get("summary") or title), 200),
        "kind": "tracker",
        "impact": i_label,
        "severity": state,
        "done_when": issue.get("done_when"),
        "triage_state": triage,
        "workflow_state": state,
        "observed_condition": issue.get("status_raw") or state,
        "verification_state": "declared",
        "independent": False,
        "first_seen": first_at,
        "last_seen": last,
        "failed_runs_30d": failed,
        "affected_scopes": [project_id],
        "verification_evidence": verification_evidence,
        "events": list(issue.get("events") or []),
        "regression_of": None,
        "score": ranking["score"],
        "score_components": {
            **ranking["components"],
            "labels": {"I": i_label, "R": r_lab, "G": g_lab, "A": a_lab, "B": b_lab, "F": f_lab},
            "why": ranking["why"],
            "consequence": ranking["consequence"],
        },
        "ranking_version": RANKING_VERSION,
        "freshness": f_lab,
        "band": ranking["band"],
        "why": ranking["why"],
        "consequence": ranking["consequence"],
        "source_refs": [{"kind": "bcl_tracker", "id": issue_id}],
        "provenance": "declared",
        "confidence": "high",
        "source_family": "bcl",
        "default_view": triage in {"workflow", "needs_recheck"} and triage != "needs_recheck",
        "latest_observation": last or (first_at if isinstance(first_at, str) else None),
        "needs_you": bool(issue.get("needs_you")),
        "confirmed_critical": confirmed_critical,
        "collector_refs": list(collector_refs or []),
        "next_action": "inspect" if triage == "workflow" else ("recheck" if triage == "needs_recheck" else "none"),
    }


def load_findings_document(path: Path | None) -> tuple[dict, dict]:
    """Return (doc, source_meta). Missing/invalid shapes are explicit rejected sources."""
    meta = {"source": "findings.json", "path": str(path) if path else None}
    if path is None or not Path(path).is_file():
        meta.update({"status": "missing", "input_count": 0, "error": "findings_missing",
                     "rejected_count": 0})
        return {"findings": [], "generated_at": None, "coverage_gaps": [], "snapshot_id": None,
                "_missing": True, "_status": "missing"}, meta
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as err:
        meta.update({"status": "unavailable", "input_count": 0, "error": "findings_unreadable",
                     "detail": type(err).__name__, "rejected_count": 0})
        return {"findings": [], "generated_at": None, "coverage_gaps": [], "snapshot_id": None,
                "_status": "unavailable"}, meta
    if not isinstance(data, dict):
        meta.update({"status": "unavailable", "input_count": 0, "error": "findings_invalid",
                     "rejected_count": 1, "detail": "non_object_document"})
        return {"findings": [], "generated_at": None, "coverage_gaps": [], "snapshot_id": None,
                "_status": "unavailable"}, meta
    raw_findings = data.get("findings")
    if raw_findings is None:
        # Missing findings key on an otherwise object document → invalid shape
        meta.update({"status": "unavailable", "input_count": 0, "error": "findings_invalid",
                     "rejected_count": 1, "detail": "missing_findings_key"})
        return {**data, "findings": [], "_status": "unavailable"}, meta
    if not isinstance(raw_findings, list):
        meta.update({"status": "unavailable", "input_count": 0, "error": "findings_invalid",
                     "rejected_count": 1, "detail": "findings_not_list"})
        return {**data, "findings": [], "_status": "unavailable"}, meta
    accepted = []
    rejected = 0
    for row in raw_findings:
        if not isinstance(row, dict):
            rejected += 1
            continue
        if not (row.get("finding_key") or row.get("id") or row.get("headline")):
            rejected += 1
            continue
        accepted.append(row)
    data = {**data, "findings": accepted, "_rejected_count": rejected}
    meta.update({
        "status": "ok",
        "input_count": len(accepted) + rejected,
        "accepted_count": len(accepted),
        "rejected_count": rejected,
        "revision": data.get("snapshot_id") or data.get("generated_at"),
        "as_of": data.get("generated_at"),
    })
    return data, meta


def _coverage_detail_row(details: dict, source: str) -> dict | None:
    if not isinstance(details, dict):
        return None
    row = details.get(source)
    if isinstance(row, dict):
        return row
    for key, value in details.items():
        if key == source or str(key).endswith(str(source)) or str(source).endswith(str(key)):
            return value if isinstance(value, dict) else None
    return None


def _coverage_detail_age(details: dict, source: str, now) -> timedelta | None:
    row = _coverage_detail_row(details, source)
    if not isinstance(row, dict):
        return None
    for key in ("last_event_at", "last_seen_at", "heartbeat_at", "as_of", "generated_at"):
        at = _parse(row.get(key))
        if at:
            return now - at
    return None


def _classify_source_age(age: timedelta | None, *, threshold: timedelta, detail_status: str | None = None,
                        heartbeat_age: timedelta | None = None) -> str:
    """missing/unavailable handled by callers; classify timed sources."""
    if age is None:
        return "unknown"
    if age > threshold:
        return "stale"
    if age > DELAYED_AFTER:
        return "delayed"
    # Within cadence: collected/ok with a fresh heartbeat but quiet traffic → healthy-idle
    status = str(detail_status or "").lower()
    if status in {"collected", "ok", "idle", "healthy"} and heartbeat_age is not None and heartbeat_age <= DELAYED_AFTER:
        if age > timedelta(hours=1):
            return "healthy-idle"
    if age <= DELAYED_AFTER:
        return "ok"
    return "ok"


def source_freshness(findings_doc: dict, bcl_sources: list, now=None) -> dict:
    """Recompute ages at read time from coverage_details timestamps — never trust frozen gap ages alone."""
    now = now or _now()
    gaps = findings_doc.get("coverage_gaps") or []
    details = findings_doc.get("coverage_details") or {}
    sources = []
    gen = _parse(findings_doc.get("generated_at"))
    findings_age = (now - gen) if gen else None
    if findings_doc.get("_missing") or (isinstance(findings_doc.get("findings"), list) and findings_doc.get("_status") == "missing"):
        findings_status = "missing"
    elif findings_age is None and not findings_doc.get("generated_at"):
        findings_status = "missing" if not (findings_doc.get("findings")) else "unknown"
    else:
        findings_status = _classify_source_age(findings_age, threshold=STALE_AFTER)
    sources.append({
        "source": "findings.json",
        "as_of": findings_doc.get("generated_at"),
        "age_seconds": int(findings_age.total_seconds()) if findings_age else None,
        "status": findings_status,
        "stale": findings_status == "stale",
    })
    def _public_coverage_error(detail: dict, declared: str) -> str:
        # Allowlisted short codes only — never raw paths or exception text
        raw = str(detail.get("error") or declared or "unavailable")
        code = raw.split(":", 1)[0].strip().lower()
        allowed = {
            "missing", "skipped", "unavailable", "error", "failed", "read_failed",
            "io_error", "permission", "file_missing", "timeout", "stale",
        }
        return code if code in allowed else declared or "unavailable"

    seen_gap_sources = set()
    coverage_map = findings_doc.get("coverage") if isinstance(findings_doc.get("coverage"), dict) else {}
    for gap in gaps:
        if not isinstance(gap, dict):
            continue
        name = gap.get("source")
        seen_gap_sources.add(name)
        detail = _coverage_detail_row(details, str(name or "")) or {}
        declared = str(detail.get("status") or gap.get("status") or coverage_map.get(name) or "").lower()
        # Explicit collection failures win over age classification
        if declared in {"missing", "skipped"}:
            sources.append({
                "source": name,
                "as_of": detail.get("last_event_at"),
                "age_seconds": None,
                "status": "missing",
                "stale": True,
                "error": _public_coverage_error(detail, declared),
                "dropped_rows": detail.get("dropped_rows") or detail.get("skipped") or gap.get("dropped_rows"),
            })
            continue
        if declared in {"unavailable", "error", "failed", "read_failed"} or detail.get("io_errors"):
            sources.append({
                "source": name,
                "as_of": detail.get("last_event_at"),
                "age_seconds": None,
                "status": "unavailable",
                "stale": True,
                "error": _public_coverage_error(detail, declared or "io_error"),
                "dropped_rows": detail.get("dropped_rows") or detail.get("skipped"),
            })
            continue
        age = _coverage_detail_age(details, str(name or ""), now)
        # Frozen gap.age_seconds is collection-time only — ignore when last_event_at exists
        if age is None and isinstance(gap.get("age_seconds"), (int, float)) and not detail.get("last_event_at"):
            age = timedelta(seconds=float(gap["age_seconds"]))
        stale_after = detail.get("stale_after_s", gap.get("stale_after_s"))
        threshold = timedelta(seconds=float(stale_after)) if isinstance(stale_after, (int, float)) else STALE_AFTER
        heartbeat_age = None
        hb = _parse(detail.get("collector_heartbeat_at") or detail.get("last_received_at"))
        if hb:
            heartbeat_age = now - hb
        status = _classify_source_age(
            age, threshold=threshold,
            detail_status=detail.get("status") or gap.get("status"),
            heartbeat_age=heartbeat_age,
        )
        sources.append({
            "source": name,
            "as_of": detail.get("last_event_at"),
            "age_seconds": int(age.total_seconds()) if age else None,
            "status": status,
            "stale": status == "stale",
            "stale_after_s": int(stale_after) if isinstance(stale_after, (int, float)) else int(STALE_AFTER.total_seconds()),
        })
    # Details / coverage map present without a gap row — normalize both branches together
    if isinstance(details, dict):
        for name, detail in details.items():
            if name in seen_gap_sources or not isinstance(detail, dict):
                continue
            declared = str(detail.get("status") or coverage_map.get(name) or "").lower()
            if declared in {"missing", "unavailable", "error", "failed", "read_failed", "skipped"} or detail.get("io_errors"):
                status = "missing" if declared in {"missing", "skipped"} else "unavailable"
                sources.append({
                    "source": name,
                    "as_of": detail.get("last_event_at"),
                    "age_seconds": None,
                    "status": status,
                    "stale": True,
                    "error": _public_coverage_error(detail, declared),
                    "dropped_rows": detail.get("dropped_rows") or detail.get("skipped"),
                })
                seen_gap_sources.add(name)
                continue
    if isinstance(coverage_map, dict):
        for name, declared in coverage_map.items():
            if name in seen_gap_sources:
                continue
            declared = str(declared or "").lower()
            if declared in {"missing", "skipped", "unavailable", "error", "failed", "stale"}:
                status = "missing" if declared in {"missing", "skipped"} else (
                    "unavailable" if declared in {"unavailable", "error", "failed"} else "stale"
                )
                sources.append({
                    "source": name,
                    "as_of": None,
                    "age_seconds": None,
                    "status": status,
                    "stale": True,
                    "error": declared,
                })
                seen_gap_sources.add(name)
    if isinstance(details, dict):
        for name, detail in details.items():
            if name in seen_gap_sources or not isinstance(detail, dict):
                continue
            declared = str(detail.get("status") or "").lower()
            if declared in {"missing", "unavailable", "error", "failed", "read_failed", "skipped"}:
                continue
            age = _coverage_detail_age(details, str(name), now)
            stale_after = detail.get("stale_after_s")
            threshold = timedelta(seconds=float(stale_after)) if isinstance(stale_after, (int, float)) else STALE_AFTER
            heartbeat_age = None
            hb = _parse(detail.get("collector_heartbeat_at") or detail.get("last_received_at"))
            if hb:
                heartbeat_age = now - hb
            # Heartbeat-only idle: fresh heartbeat, no last_event → healthy-idle
            if age is None and heartbeat_age is not None and heartbeat_age <= DELAYED_AFTER:
                status = "healthy-idle"
            else:
                status = _classify_source_age(
                    age, threshold=threshold, detail_status=detail.get("status"), heartbeat_age=heartbeat_age,
                )
            sources.append({
                "source": name,
                "as_of": detail.get("last_event_at"),
                "age_seconds": int(age.total_seconds()) if age else None,
                "status": status,
                "stale": status == "stale",
            })
    for src in bcl_sources:
        if not isinstance(src, dict):
            continue
        raw_status = src.get("status") or "ok"
        if raw_status in {"unavailable", "missing", "excluded"}:
            status = raw_status if raw_status != "excluded" else "ok"
            if raw_status == "unavailable":
                status = "unavailable"
            elif raw_status == "missing":
                status = "missing"
            else:
                status = "ok"
            sources.append({
                "source": src.get("source"),
                "as_of": src.get("as_of"),
                "age_seconds": None,
                "status": status if raw_status != "excluded" else "ok",
                "stale": status in {"unavailable", "missing"},
                "error": src.get("error"),
                "detail": src.get("detail") or src.get("reason"),
            })
            if raw_status == "excluded":
                # Scratch exclusion is not a freshness warning
                sources[-1]["stale"] = False
                sources[-1]["status"] = "ok"
            continue
        as_of = src.get("as_of")
        age = None
        at = _parse(as_of)
        if at:
            age = now - at
        status = _classify_source_age(age, threshold=STALE_AFTER)
        sources.append({
            "source": src.get("source"),
            "as_of": as_of,
            "age_seconds": int(age.total_seconds()) if age else None,
            "status": status,
            "stale": status == "stale",
            "error": src.get("error"),
            "detail": src.get("detail") or src.get("reason"),
        })
    stale = [s for s in sources if s.get("stale") or s.get("status") in {"stale", "unavailable", "missing"}]
    oldest = None
    for s in stale:
        age_s = s.get("age_seconds")
        if isinstance(age_s, (int, float)):
            if oldest is None or age_s > oldest[0]:
                oldest = (age_s, s.get("source"))
    warning = None
    if stale:
        if oldest:
            days = oldest[0] / 86400.0
            warning = (
                f"{len(stale)} source(s) stale/unavailable; oldest {oldest[1]} "
                f"~{days:.1f}d"
            )
        else:
            warning = f"{len(stale)} source(s) stale or unavailable: " + ", ".join(
                str(s.get("source")) for s in stale[:6]
            )
    return {"sources": sources, "stale_count": len(stale), "warning": warning, "oldest": (
        {"source": oldest[1], "age_seconds": oldest[0]} if oldest else None
    )}


def _index_collector_refs(state_dir=None) -> dict:
    """Map (project, bare_id) → [collector finding keys] from raw tracker details."""
    try:
        from backend.round_view import (
            _iter_all_trackers, _canonical_project, _configured_projects,
        )
    except ImportError:
        from round_view import (  # type: ignore
            _iter_all_trackers, _canonical_project, _configured_projects,
        )
    configured = _configured_projects()
    refs: dict[tuple[str, str], list[str]] = {}
    for path, data, _ident in _iter_all_trackers(state_dir):
        project = _canonical_project(path, data, configured)
        for finding in data.get("findings") or []:
            if not isinstance(finding, dict):
                continue
            bare = str(finding.get("id") or "")
            if not bare:
                continue
            details = finding.get("details") if isinstance(finding.get("details"), dict) else {}
            blob = str(details.get("Observability issue") or details.get("observability_issue") or "")
            keys = COLLECTOR_KEY_RE.findall(blob)
            if keys:
                refs.setdefault((project, bare), [])
                for key in keys:
                    if key not in refs[(project, bare)]:
                        refs[(project, bare)].append(key)
    return refs


def discover_inbox_projects(state_dir=None) -> list[dict]:
    try:
        from backend.round_view import _list_projects
    except ImportError:
        from round_view import _list_projects  # type: ignore
    return _list_projects(state_dir)


def _scan_unreadable_trackers(state_dir=None) -> list[dict]:
    """Report tracker paths that exist but cannot be read as accounting gaps.

    Known BCL sync-cache directories are excluded (not reported as tracker_invalid).
    Genuine malformed trackers under project folders are still reported.
    """
    try:
        from backend.round_view import (
            _state_root, _is_tracker_path, _is_tracker_document, _is_sync_cache_path,
        )
    except ImportError:
        from round_view import (  # type: ignore
            _state_root, _is_tracker_path, _is_tracker_document, _is_sync_cache_path,
        )
    root = _state_root(state_dir)
    gaps = []
    if not root.exists():
        return gaps
    for path in sorted(root.glob("*/*.json")):
        if _is_sync_cache_path(path):
            continue
        if not _is_tracker_path(path):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            gaps.append({
                "source": f"bcl:{path.parent.name}/{path.stem}",
                "status": "unavailable",
                "input_count": 0,
                "error": "tracker_unreadable",
                "detail": type(err).__name__,
            })
            continue
        if not _is_tracker_document(data):
            gaps.append({
                "source": f"bcl:{path.parent.name}/{path.stem}",
                "status": "unavailable",
                "input_count": 0,
                "error": "tracker_invalid",
                "detail": "not_a_tracker_document",
            })
    return gaps


def load_bcl_issues_safe(state_dir=None, projects=None):
    """Discover projects via round_view, load each through build_issues.

    Returns (issues, source_metas, revisions). Counts inputs per source BEFORE
    cross-project identity work. Scratch projects are explicit exclusions.
    Never swallows unavailable trackers silently.
    """
    try:
        from backend.issue_state import build_issues
    except ImportError:
        from issue_state import build_issues  # type: ignore

    if projects is None:
        projects = [row["id"] for row in discover_inbox_projects(state_dir)]
    collector_refs = _index_collector_refs(state_dir)
    issues = []
    sources = []
    revisions = []
    # Explicit accounting for unreadable / missing tracker documents
    sources.extend(_scan_unreadable_trackers(state_dir))
    for project in projects:
        source_name = f"bcl:{project}"
        if project in SCRATCH_PROJECTS:
            sources.append({
                "source": source_name,
                "status": "excluded",
                "input_count": 0,
                "error": None,
                "reason": SCRATCH_REASON,
                "detail": "e2e scratch tracker excluded from production Inbox",
            })
            continue
        try:
            payload = build_issues(project, pr="current", scope="all", state_dir=state_dir)
        except Exception as err:
            code = str(err).split(":", 1)[0]
            if code not in ERROR_ALLOWLIST:
                code = "tracker_unavailable"
            sources.append({
                "source": source_name,
                "status": "unavailable",
                "input_count": 0,
                "error": code,
                "detail": type(err).__name__,
            })
            continue
        rows = [row for row in (payload.get("issues") or []) if isinstance(row, dict)]
        # Freshness from last event across issues — never snapshot_at
        mtimes = []
        for row in rows:
            at = _observation_at(row)
            if at:
                mtimes.append(at)
            # Preserve verification_evidence on the row for ranking freshness
            if not row.get("verification_evidence"):
                raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
                if isinstance(raw.get("verification_evidence"), list):
                    row["verification_evidence"] = list(raw["verification_evidence"])
        as_of = max(mtimes).isoformat() if mtimes else None
        # Revision includes ranking-relevant fields so score-only edits change the snapshot
        issue_sig = ",".join(
            sorted(
                f"{r.get('id')}:{r.get('state')}:{r.get('impact') or ''}:"
                f"{(r.get('last_seen_at') or '')}:{(r.get('title') or '')[:40]}"
                for r in rows
            )
        )
        revision = f"{project}:{_sha([issue_sig, as_of or 'none'])}"
        sources.append({
            "source": source_name,
            "status": "ok",
            "input_count": len(rows),
            "as_of": as_of,
            "revision": revision,
        })
        revisions.append(revision)
        for row in rows:
            bare = str(row.get("id") or "")
            if not bare:
                sources[-1]["rejected_count"] = int(sources[-1].get("rejected_count") or 0) + 1
                # Counted in input; will be rejected at merge
            row = {
                **row,
                "_inbox_project": project,
                "_collector_refs": collector_refs.get((project, bare), []),
            }
            issues.append(row)
    # Explicit missing-state when no BCL root exists
    try:
        from backend.round_view import _state_root
    except ImportError:
        from round_view import _state_root  # type: ignore
    root = _state_root(state_dir)
    if not root.exists():
        sources.append({
            "source": "bcl:state",
            "status": "missing",
            "input_count": 0,
            "error": "missing_state",
            "detail": "bcl_state_directory_absent",
        })
    return issues, sources, revisions


def merge_inbox(*, findings_doc: dict, bcl_issues: list, now=None,
                project_filter: str | None = None, source_metas: list | None = None,
                findings_meta: dict | None = None, revisions: list | None = None) -> dict:
    """Merge sources into ranked rows + explicit exclusions. Read-only."""
    now = now or _now()
    exclusions = []
    merge_receipts = []
    rows = []
    findings = list(findings_doc.get("findings") or [])
    source_metas = list(source_metas or [])
    findings_meta = findings_meta or {"source": "findings.json", "status": "ok", "input_count": len(findings)}

    # Input counts BEFORE dedupe / cross-source merge
    input_by_source = {
        "findings.json": int(findings_meta.get("input_count") or len(findings)),
    }
    for meta in source_metas:
        name = str(meta.get("source") or "bcl")
        input_by_source[name] = int(meta.get("input_count") or 0)
        if meta.get("status") == "excluded" and meta.get("reason") == SCRATCH_REASON:
            exclusions.append({
                "id": None,
                "reason": SCRATCH_REASON,
                "detail": meta.get("detail") or meta.get("source"),
            })
        elif meta.get("status") in {"unavailable", "missing"}:
            exclusions.append({
                "id": None,
                "reason": "source_unavailable",
                "detail": f"{meta.get('source')}:{meta.get('error') or meta.get('status')}",
            })
    if findings_meta.get("status") in {"missing", "unavailable"}:
        exclusions.append({
            "id": None,
            "reason": "source_unavailable",
            "detail": f"findings.json:{findings_meta.get('error') or findings_meta.get('status')}",
        })

    input_count = sum(input_by_source.values())

    # Account for rejected findings from the loader before normalization
    rejected_pre = int(findings_meta.get("rejected_count") or findings_doc.get("_rejected_count") or 0)
    for _ in range(rejected_pre):
        exclusions.append({"id": None, "reason": "rejected_finding", "detail": "invalid_or_idless"})

    # Index collector records by finding_key for explicit merges.
    # Facets are derived from SURVIVORS after reconciliation (not from pre-merge inputs).
    finding_records = {}
    for finding in findings:
        if not isinstance(finding, dict):
            exclusions.append({"id": None, "reason": "invalid_finding", "detail": "non-object"})
            continue
        if not (finding.get("finding_key") or finding.get("id") or finding.get("headline")):
            exclusions.append({"id": None, "reason": "rejected_finding", "detail": "idless_finding"})
            continue
        record = finding_to_record(finding, generated_at=findings_doc.get("generated_at"), now=now)
        if project_filter and project_filter not in {"all", "*"} and record["project_id"] != project_filter:
            exclusions.append({
                "id": record["issue_id"], "reason": "filtered_project",
                "detail": f"project={record['project_id']}",
            })
            continue
        if record["issue_id"] in finding_records:
            # Recovered duplicate before active: keep the active one
            existing = finding_records[record["issue_id"]]
            existing_active = existing.get("triage_state") not in {"hidden_resolved"} and str(
                existing.get("observed_condition") or ""
            ).lower() not in {"recovered", "resolved"}
            new_active = record.get("triage_state") not in {"hidden_resolved"} and str(
                record.get("observed_condition") or ""
            ).lower() not in {"recovered", "resolved"}
            if new_active and not existing_active:
                exclusions.append({
                    "id": existing["issue_id"], "reason": "merged_into",
                    "detail": "recovered_duplicate_before_active",
                })
                finding_records[record["issue_id"]] = record
            else:
                exclusions.append({
                    "id": record["issue_id"], "reason": "merged_into",
                    "detail": record["issue_id"],
                })
            continue
        finding_records[record["issue_id"]] = record

    merged_collector_ids = set()
    seen_fp = {}

    for issue in bcl_issues:
        if not isinstance(issue, dict):
            exclusions.append({"id": None, "reason": "invalid_bcl", "detail": "non-object"})
            continue
        if not (issue.get("id") or issue.get("issue_id")):
            exclusions.append({
                "id": None, "reason": "rejected_finding",
                "detail": f"idless_tracker:{issue.get('_inbox_project') or 'unknown'}",
            })
            continue
        project_id = str(issue.get("_inbox_project") or "unassigned")
        refs = list(issue.get("_collector_refs") or [])
        record = bcl_to_record(issue, now=now, project_id=project_id, collector_refs=refs)
        if project_filter and project_filter not in {"all", "*"} and record["project_id"] != project_filter:
            exclusions.append({
                "id": record["issue_id"], "reason": "filtered_project",
                "detail": f"project={record['project_id']}",
            })
            continue
        fp = record["fingerprint"]
        if fp in seen_fp:
            exclusions.append({
                "id": record["issue_id"], "reason": "merged_into",
                "detail": seen_fp[fp],
            })
            continue
        if record["triage_state"] == "hidden_resolved":
            exclusions.append({
                "id": record["issue_id"], "reason": "resolved_hidden_by_filter",
                "detail": "bcl resolved",
            })
            # Resolved workflow must not erase active collector failures. Each collector
            # identity is consumed at most once; active evidence stays as its own row.
            for ref in dict.fromkeys(refs):
                if ref not in finding_records or ref in merged_collector_ids:
                    continue
                other = finding_records[ref]
                active = other.get("triage_state") not in {"hidden_resolved"} and str(
                    other.get("observed_condition") or other.get("severity") or ""
                ).lower() not in {"recovered", "resolved"}
                if active:
                    merge_receipts.append({
                        "survivor": ref, "merged": record["issue_id"],
                        "basis": "resolved_bcl_keeps_active_collector",
                    })
                    continue
                merged_collector_ids.add(ref)
                exclusions.append({
                    "id": ref, "reason": "merged_into",
                    "detail": record["issue_id"],
                })
                merge_receipts.append({
                    "survivor": record["issue_id"], "merged": ref,
                    "basis": "explicit_observability_issue_ref",
                })
            continue
        if record["triage_state"] == "parked":
            exclusions.append({
                "id": record["issue_id"], "reason": "parked_hidden_by_filter",
                "detail": "deliberately parked",
            })
            continue

        # Explicit collector merge — each collector identity consumed once; recompute ALL components
        for ref in dict.fromkeys(refs):
            if ref in merged_collector_ids:
                continue
            other = finding_records.get(ref)
            if not other:
                continue
            merged_collector_ids.add(ref)
            if ref not in record["aliases"]:
                record["aliases"].append(ref)
            record["source_refs"] = list(record.get("source_refs") or []) + list(other.get("source_refs") or [])
            # Union distinct evidence
            record["events"] = list(record.get("events") or []) + [
                e for e in (other.get("events") or []) if e not in (record.get("events") or [])
            ]
            record["verification_evidence"] = _normalize_verification_evidence(
                list(record.get("verification_evidence") or []) + list(other.get("verification_evidence") or [])
            )
            if other.get("failed_runs_30d") is not None:
                if record.get("failed_runs_30d") is None:
                    record["failed_runs_30d"] = other["failed_runs_30d"]
                else:
                    record["failed_runs_30d"] = max(int(record["failed_runs_30d"]), int(other["failed_runs_30d"]))
            other_obs = _parse(other.get("latest_observation") or other.get("last_seen"))
            self_obs = _parse(record.get("latest_observation") or record.get("last_seen"))
            if other_obs and (self_obs is None or other_obs > self_obs):
                record["latest_observation"] = other.get("latest_observation") or other.get("last_seen")
                record["last_seen"] = record["latest_observation"]
            # Prefer higher operational impact from collector when corroborated
            other_I = (other.get("score_components") or {}).get("I")
            self_I = (record.get("score_components") or {}).get("I")
            other_label = ((other.get("score_components") or {}).get("labels") or {}).get("I")
            if other_I is not None and (self_I is None or float(other_I) > float(self_I or 0)):
                i_val, i_lab = float(other_I), other_label or record.get("impact")
            else:
                i_val = float(self_I or I_UNKNOWN)
                i_lab = ((record.get("score_components") or {}).get("labels") or {}).get("I") or record.get("impact")
            other_G = (other.get("score_components") or {}).get("G")
            self_G = (record.get("score_components") or {}).get("G")
            g_val = max(float(other_G or 0), float(self_G or 0))
            g_lab = "observed" if (other_G is not None or self_G is not None) else "unknown"
            if other_G is None and self_G is None:
                g_val, g_lab = 0.0, "unknown"
            other_A = (other.get("score_components") or {}).get("A")
            self_A = (record.get("score_components") or {}).get("A")
            a_val = max(float(x) for x in (other_A, self_A) if x is not None) if (other_A is not None or self_A is not None) else 0.0
            a_lab = "observed" if (other_A is not None or self_A is not None) else "unknown"
            other_B = (other.get("score_components") or {}).get("B")
            self_B = (record.get("score_components") or {}).get("B")
            if other_B is not None or self_B is not None:
                b_val = max(float(x) for x in (other_B, self_B) if x is not None)
                b_lab = "observed"
            else:
                b_val, b_lab = 0.0, "unknown"
            R, r_lab = recurrence_R(record.get("failed_runs_30d"))
            obs = _parse(record.get("latest_observation") or record.get("last_seen"))
            source_age = (now - obs) if obs is not None else None
            F, f_lab = freshness_F([source_age], now=now)
            # Active collector evidence must not be marked needs_recheck solely from BCL age
            if other.get("triage_state") == "triage" and f_lab == "stale" and other.get("freshness") == "current":
                F, f_lab = freshness_F([(now - (_parse(other.get("last_seen")) or now))], now=now)
            ranking = score_priority(I=i_val, R=R, G=g_val, A=a_val, B=b_val, F=F, i_label=i_lab)
            labels = {"I": i_lab, "R": r_lab, "G": g_lab, "A": a_lab, "B": b_lab, "F": f_lab}
            record["score"] = ranking["score"]
            record["band"] = ranking["band"]
            record["freshness"] = f_lab
            record["impact"] = i_lab
            record["why"] = ranking["why"]
            record["consequence"] = ranking["consequence"]
            record["score_components"] = {
                **ranking["components"],
                "labels": labels,
                "why": ranking["why"],
                "consequence": ranking["consequence"],
            }
            # Triage / confirmation / next_action together from recomputed freshness
            if record.get("triage_state") not in {"hidden_resolved", "parked"}:
                if f_lab == "stale":
                    record["triage_state"] = "needs_recheck"
                elif other.get("triage_state") == "triage" and f_lab in {"current", "delayed"}:
                    record["triage_state"] = "workflow"
            record["confirmed_critical"] = _confirmed_critical(
                i_label=i_lab or "",
                freshness=f_lab,
                triage=record.get("triage_state") or "workflow",
                status=str(record.get("severity") or ""),
            )
            record["next_action"] = (
                "inspect" if record.get("triage_state") in {"workflow", "triage"}
                else ("recheck" if record.get("triage_state") == "needs_recheck" else "none")
            )
            exclusions.append({
                "id": ref, "reason": "merged_into",
                "detail": record["issue_id"],
            })
            merge_receipts.append({
                "survivor": record["issue_id"], "merged": ref,
                "basis": "explicit_observability_issue_ref",
            })

        seen_fp[fp] = record["issue_id"]
        rows.append(record)

    for key, record in finding_records.items():
        if key in merged_collector_ids:
            continue
        fp = record["fingerprint"]
        if fp in seen_fp:
            exclusions.append({"id": record["issue_id"], "reason": "merged_into", "detail": seen_fp[fp]})
            continue
        if record["triage_state"] == "hidden_resolved":
            exclusions.append({
                "id": record["issue_id"], "reason": "resolved_hidden_by_filter",
                "detail": "collector recovered",
            })
            continue
        seen_fp[fp] = record["issue_id"]
        rows.append(record)

    def sort_key(row):
        # Confirmed current critical incidents occupy the first group
        critical = 0 if row.get("confirmed_critical") else 1
        recheck = 1 if row.get("triage_state") == "needs_recheck" else 0
        latest = _latest_support_ts(row) or _parse(row.get("latest_observation"))
        latest = latest or datetime.min.replace(tzinfo=timezone.utc)
        return (critical, recheck, -int(row.get("score") or 0), -latest.timestamp(), str(row.get("issue_id") or ""))

    rows.sort(key=sort_key)

    # Facets from survivors only — must sum to row count
    facet_counts: dict[str, int] = {}
    for row in rows:
        pid = str(row.get("project_id") or "unassigned")
        facet_counts[pid] = facet_counts.get(pid, 0) + 1

    accounting = {
        "input": input_count,
        "input_by_source": input_by_source,
        "rows": len(rows),
        "excluded": len(exclusions),
        "excluded_by_reason": {},
        "merge_receipts": len(merge_receipts),
    }
    for row in exclusions:
        reason = row.get("reason") or "unknown"
        accounting["excluded_by_reason"][reason] = accounting["excluded_by_reason"].get(reason, 0) + 1
    ingested_exclusions = [
        e for e in exclusions
        if e.get("reason") not in {SCRATCH_REASON, "source_unavailable"} or e.get("id") is not None
    ]
    accounting["excluded_ingested"] = len(ingested_exclusions)
    accounting["balanced"] = accounting["input"] == accounting["rows"] + accounting["excluded_ingested"]

    freshness = source_freshness(findings_doc, source_metas, now=now)
    # Snapshot must change when ranking inputs / ordering change (score-only reorder invalidates cursors)
    row_sig = ",".join(
        sorted(
            f"{r.get('issue_id')}:{r.get('workflow_state') or r.get('observed_condition') or r.get('severity')}:"
            f"{r.get('triage_state')}:{r.get('score')}:{r.get('freshness')}:"
            f"{(r.get('score_components') or {}).get('I')}:"
            f"{(r.get('score_components') or {}).get('R')}:"
            f"{(r.get('score_components') or {}).get('G')}:"
            f"{(r.get('score_components') or {}).get('A')}:"
            f"{(r.get('score_components') or {}).get('B')}:"
            f"{(r.get('score_components') or {}).get('F')}:"
            f"{r.get('latest_observation') or r.get('last_seen') or ''}"
            for r in rows
        )
    )
    order_sig = "|".join(str(r.get("issue_id") or "") for r in rows)
    excl_sig = ",".join(
        sorted(f"{e.get('id')}:{e.get('reason')}" for e in exclusions if e.get("id") is not None)
    )
    rev_parts = [str(findings_doc.get("snapshot_id") or findings_doc.get("generated_at") or "nofindings")]
    rev_parts.extend(sorted(str(r) for r in (revisions or [])))
    for meta in source_metas:
        if meta.get("revision"):
            rev_parts.append(str(meta["revision"]))
    rev_parts.append(row_sig)
    rev_parts.append(order_sig)
    rev_parts.append(excl_sig)
    snapshot_id = "inbox-" + _sha(rev_parts)

    projects = [
        {"id": p, "label": p, "count": facet_counts[p]}
        for p in sorted(facet_counts)
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "inbox",
        "ranking_version": RANKING_VERSION,
        "snapshot_id": snapshot_id,
        "scope": project_filter or "all",
        "coverage": freshness,
        "accounting": accounting,
        "exclusions": exclusions,
        "merge_receipts": merge_receipts,
        "issues": rows,
        "projects": projects,
        "counts": {
            "rows": len(rows),
            "needs_recheck": sum(1 for r in rows if r.get("triage_state") == "needs_recheck"),
            "active_incidents": sum(1 for r in rows if r.get("triage_state") != "needs_recheck"),
            "by_band": {
                band: sum(1 for r in rows if r.get("band") == band)
                for band in ("Critical", "High", "Medium", "Low")
            },
        },
        "sources": source_metas + [findings_meta],
    }


def _compact_serialize(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _bound_id(value, limit=48) -> str:
    """Bound an id for compact payloads without colliding common prefixes.

    When truncation would drop a distinguishing suffix, keep a short hash tail so
    two ids that share a long prefix stay distinguishable.
    """
    text = str(value or "")
    if not text:
        return "unknown"
    if len(text) <= limit:
        return text
    # Keep head + '-' + 8-char content hash so shared prefixes remain unique
    tail = _sha([text])[:8]
    head_budget = max(8, limit - 1 - len(tail))
    return f"{text[:head_budget]}-{tail}"


def _scope_digest(scope: str) -> str:
    """Bounded opaque scope token for cursors — safe with '|' and multi-kilobyte names."""
    return "s" + _sha([str(scope or "all")])[:12]


def encode_inbox_cursor(*, snapshot_id: str, scope: str, offset: int) -> str:
    """Bind pagination cursors to snapshot + scope digest (never raw scope with '|')."""
    return f"{_bound_id(snapshot_id, 48)}|{_scope_digest(scope)}|{int(offset)}"


def decode_inbox_cursor(cursor: str | None, *, snapshot_id: str, scope: str) -> int:
    """Return start offset, or raise ValueError('snapshot_changed') when binding mismatches."""
    if not cursor:
        return 0
    text = str(cursor)
    parts = text.split("|")
    if len(parts) != 3:
        raise ValueError("invalid_cursor: malformed inbox cursor")
    snap, curscope, off = parts
    expected_snap = _bound_id(snapshot_id, 48)
    expected_scope = _scope_digest(scope)
    if snap not in {str(snapshot_id), expected_snap} or curscope not in {str(scope or "all"), expected_scope}:
        raise ValueError("snapshot_changed: inbox snapshot or scope changed; restart from the first page")
    try:
        return max(0, int(off))
    except (TypeError, ValueError):
        raise ValueError("invalid_cursor: malformed inbox cursor") from None


def _minimal_compact_fallback(payload: dict, *, start: int, more: bool, advance: int = 1) -> dict:
    """Bounded fallback that always advances the cursor when more rows remain, or errors under budget."""
    snapshot_id = str(payload.get("snapshot_id") or "inbox")
    scope = str(payload.get("scope") or "all")
    total = int((payload.get("counts") or {}).get("rows") or len(payload.get("issues") or []))
    next_offset = start + max(1, int(advance))
    still_more = next_offset < total if more else False
    body = {
        "snapshot_id": _bound_id(snapshot_id, 24),
        "scope": _scope_digest(scope),
        "kind": "inbox",
        "counts": {"rows": total},
        "issues": [],
        "more": still_more or (more and next_offset < max(total, start + 1)),
        "ranking_version": RANKING_VERSION,
    }
    if body["more"] or (more and start < total):
        body["more"] = True
        body["next_cursor"] = encode_inbox_cursor(
            snapshot_id=snapshot_id, scope=scope, offset=next_offset,
        )
    raw = _compact_serialize(body)
    if len(raw) > COMPACT_BUDGET:
        # Explicit bounded error — still under budget, never repeating non-advancing cursor
        err = {
            "error": "compact_overflow",
            "kind": "inbox",
            "snapshot_id": _bound_id(snapshot_id, 16),
            "scope": _scope_digest(scope),
            "counts": {"rows": total},
            "next_cursor": encode_inbox_cursor(
                snapshot_id=snapshot_id, scope=scope, offset=next_offset,
            ) if start < total else None,
        }
        return err
    return body


def compact_inbox(payload: dict, *, limit: int = 8, cursor: str | None = None) -> dict:
    """Model-facing compact JSON strictly under COMPACT_BUDGET bytes on FINAL serialization."""
    issues = list(payload.get("issues") or [])
    snapshot_id = str(payload.get("snapshot_id") or "inbox")
    scope = str(payload.get("scope") or "all")
    start = decode_inbox_cursor(cursor, snapshot_id=snapshot_id, scope=scope)
    window = issues[start:]
    limit = max(1, min(int(limit or 8), 20))
    used_ids: set[str] = set()

    def pack(rows, more_flag):
        body = {
            "snapshot_id": _bound_id(snapshot_id, 64),
            "scope": _scope_digest(scope) if len(str(scope)) > 48 or "|" in str(scope) else _bound_id(scope, 32),
            "kind": "inbox",
            "coverage": {"stale": (payload.get("coverage") or {}).get("stale_count", 0)},
            "counts": {
                "rows": (payload.get("counts") or {}).get("rows", 0),
                "active": (payload.get("counts") or {}).get("active_incidents", 0),
                "recheck": (payload.get("counts") or {}).get("needs_recheck", 0),
            },
            "issues": rows,
            "more": more_flag,
            "ranking_version": RANKING_VERSION,
        }
        if (payload.get("coverage") or {}).get("warning"):
            body["stale_warning"] = True
        if more_flag:
            body["next_cursor"] = encode_inbox_cursor(
                snapshot_id=snapshot_id, scope=scope, offset=start + max(len(rows), 1),
            )
        return body

    def row_proj(row):
        raw_id = str(row.get("issue_id") or "")
        bound = _bound_id(raw_id, 48)
        if bound in used_ids:
            bound = _bound_id(raw_id + "#" + _sha([raw_id, str(len(used_ids))]), 48)
        used_ids.add(bound)
        return {
            "id": bound,
            "title": str(row.get("title") or "")[:40],
            "score": int(row.get("score") or 0),
            "why": str(row.get("consequence") or row.get("why") or "")[:40],
            "state": _bound_id(row.get("workflow_state") or row.get("observed_condition"), 16),
            "fresh": _bound_id(row.get("freshness"), 12),
            "next": _bound_id(row.get("next_action") or "inspect", 12),
        }

    # Incremental packing: add rows while the serialization stays under budget
    chosen = []
    more = start < len(issues)
    for row in window:
        if len(chosen) >= limit:
            more = True
            break
        if row.get("triage_state") == "needs_recheck" and len(chosen) >= max(3, limit // 2) and start == 0:
            continue
        trial = chosen + [row_proj(row)]
        trial_more = (start + len(trial)) < len(issues)
        raw_trial = _compact_serialize(pack(trial, trial_more))
        if len(raw_trial) > COMPACT_BUDGET:
            more = True
            if not chosen:
                # Single row still over budget — shrink fields until it fits
                slim = row_proj(row)
                while True:
                    raw_slim = _compact_serialize(pack([slim], True))
                    if len(raw_slim) <= COMPACT_BUDGET:
                        chosen = [slim]
                        break
                    if len(slim.get("title") or "") > 8:
                        slim["title"] = slim["title"][: max(4, len(slim["title"]) // 2)]
                        continue
                    slim = {"id": _bound_id(slim.get("id"), 16), "score": slim.get("score", 0), "next": "inspect"}
                    if len(_compact_serialize(pack([slim], True))) <= COMPACT_BUDGET:
                        chosen = [slim]
                        break
                    body = _minimal_compact_fallback(payload, start=start, more=True, advance=1)
                    raw = _compact_serialize(body)
                    if len(raw) > COMPACT_BUDGET:
                        raise ValueError("compact_overflow: inbox compact payload exceeds budget")
                    text = f"Inbox {body.get('counts', {}).get('rows', 0)} rows; compact fallback."
                    return {"structured": body, "text": text, "bytes": len(raw), "json": raw.decode("utf-8")}
            break
        chosen = trial
        more = trial_more

    body = pack(chosen, more)
    raw = _compact_serialize(body)

    # Validated fallback before any failure — never raise on packing unless explicit overflow
    if len(raw) > COMPACT_BUDGET:
        while chosen and len(raw) > COMPACT_BUDGET:
            chosen.pop()
            more = True
            body = pack(chosen, more)
            raw = _compact_serialize(body)
        if len(raw) > COMPACT_BUDGET:
            body = _minimal_compact_fallback(payload, start=start, more=True, advance=1)
            raw = _compact_serialize(body)
            if len(raw) > COMPACT_BUDGET:
                raise ValueError("compact_overflow: inbox compact payload exceeds budget")

    # Guarantee advancing pagination when more=true
    if body.get("more") and body.get("next_cursor"):
        try:
            nxt = decode_inbox_cursor(body["next_cursor"], snapshot_id=snapshot_id, scope=scope)
            if nxt <= start:
                body["next_cursor"] = encode_inbox_cursor(
                    snapshot_id=snapshot_id, scope=scope, offset=start + 1,
                )
                raw = _compact_serialize(body)
        except ValueError:
            pass

    text = (
        f"Inbox {body['counts']['rows']} rows "
        f"({body.get('counts', {}).get('active', 0)} active, "
        f"{body.get('counts', {}).get('recheck', 0)} recheck); "
        f"top {len(chosen)} shown."
    )
    if body.get("error") or "active" not in (body.get("counts") or {}):
        text = f"Inbox {body.get('counts', {}).get('rows', 0)} rows; compact fallback."
    return {"structured": body, "text": text, "bytes": len(raw), "json": raw.decode("utf-8")}


def paginate_inbox(payload: dict, *, limit: int = 40, cursor: str | None = None) -> dict:
    """Shared paginated projection for MCP and HTTP (non-compact UI payload)."""
    issues = payload.get("issues") or []
    snapshot_id = str(payload.get("snapshot_id") or "inbox")
    scope = str(payload.get("scope") or "all")
    start = decode_inbox_cursor(cursor, snapshot_id=snapshot_id, scope=scope)
    limit = max(1, min(int(limit or 40), 100))
    slice_rows = issues[start: start + limit]
    more = (start + len(slice_rows)) < len(issues)
    projection = []
    for r in slice_rows:
        c = r.get("score_components") or {}
        labels = c.get("labels") or {}
        projection.append({
            "issue_id": r.get("issue_id"),
            "title": r.get("title"),
            "project_id": r.get("project_id"),
            "score": r.get("score"),
            "band": r.get("band"),
            "why": r.get("why"),
            "consequence": r.get("consequence"),
            "triage_state": r.get("triage_state"),
            "workflow_state": r.get("workflow_state"),
            "freshness": r.get("freshness"),
            "failed_runs_30d": r.get("failed_runs_30d"),
            "labels": labels,
            "source_family": r.get("source_family"),
            "ranking_version": r.get("ranking_version") or payload.get("ranking_version"),
            "score_components": {
                "I": c.get("I"), "R": c.get("R"), "G": c.get("G"),
                "A": c.get("A"), "B": c.get("B"), "F": c.get("F"),
                "labels": labels,
            },
            "aliases": r.get("aliases") or [],
            "next_action": r.get("next_action"),
            # verification_evidence is evidence-panel only — never list/compact
        })
    # Public coverage: drop raw paths / opaque detail blobs
    coverage = payload.get("coverage") or {}
    public_sources = []
    for s in (coverage.get("sources") or []):
        if not isinstance(s, dict):
            continue
        public_sources.append({
            k: s.get(k) for k in ("source", "status", "age_seconds", "stale", "error", "dropped_rows", "as_of")
            if s.get(k) is not None
        })
    public_coverage = {
        "stale_count": coverage.get("stale_count"),
        "warning": coverage.get("warning"),
        "sources": public_sources,
    }
    out = {
        "kind": "inbox",
        "snapshot_id": snapshot_id,
        "scope": scope if len(str(scope)) <= 64 and "|" not in str(scope) else _scope_digest(scope),
        "scope_digest": _scope_digest(scope),
        "coverage": public_coverage,
        "accounting": payload.get("accounting"),
        "counts": payload.get("counts"),
        "ranking_version": payload.get("ranking_version"),
        "projects": payload.get("projects") or [],
        "sources": [
            {k: s.get(k) for k in ("source", "status", "input_count", "error", "reason", "as_of")}
            for s in (payload.get("sources") or [])
            if isinstance(s, dict)
        ],
        "issues": projection,
        "more": more,
        "next_cursor": encode_inbox_cursor(
            snapshot_id=snapshot_id, scope=scope, offset=start + len(slice_rows),
        ) if more else None,
        "merge_receipts": payload.get("merge_receipts") or [],
    }
    return out


def default_findings_path(config_collected=None) -> Path:
    override = os.environ.get("DEVOBS_FINDINGS_JSON")
    if override:
        return Path(override).expanduser()
    if config_collected:
        return Path(config_collected).expanduser() / "findings.json"
    return Path.home() / ".local/share/developer-observability/collected/findings.json"


def build_inbox(*, findings_path: Path | None = None, project: str | None = "all",
                state_dir=None, now=None, bcl_issues=None, source_metas=None,
                findings_meta=None, revisions=None, collected_dir=None) -> dict:
    findings_path = findings_path or default_findings_path(collected_dir)
    if state_dir is None:
        state_dir = os.environ.get("DEVOBS_STATE_DIR") or os.environ.get("BCL_STATE_DIR")
    findings_doc, fmeta = load_findings_document(findings_path)
    if findings_meta is None:
        findings_meta = fmeta
    if bcl_issues is None:
        bcl_issues, source_metas, revisions = load_bcl_issues_safe(state_dir=state_dir)
    return merge_inbox(
        findings_doc=findings_doc,
        bcl_issues=bcl_issues,
        now=now,
        project_filter=project,
        source_metas=source_metas or [],
        findings_meta=findings_meta,
        revisions=revisions or [],
    )


def inbox_evidence(issue_id: str, *, project: str | None = "all", state_dir=None,
                   collected_dir=None, now=None) -> dict:
    """Source-specific evidence panel payload for a namespaced Inbox id (BCL or collector)."""
    token = str(issue_id or "").strip()
    if not token:
        raise ValueError("invalid_issue: issue_id required")
    if state_dir is None:
        state_dir = os.environ.get("DEVOBS_STATE_DIR") or os.environ.get("BCL_STATE_DIR")
    payload = build_inbox(project=project or "all", state_dir=state_dir,
                          collected_dir=collected_dir, now=now)
    row = None
    for item in payload.get("issues") or []:
        if not isinstance(item, dict):
            continue
        if item.get("issue_id") == token or token in (item.get("aliases") or []):
            row = item
            break
        bare = token.split(":", 1)[-1] if ":" in token else token
        if item.get("bare_id") == bare and (
            project in {None, "all", "*", item.get("project_id")}
        ):
            row = item
            break
    if row is None:
        raise ValueError("issue_not_found: no inbox row for that id")
    family = str(row.get("source_family") or "bcl")
    evidence = {
        "issue_id": row.get("issue_id"),
        "project_id": row.get("project_id"),
        "source_family": family,
        "title": row.get("title"),
        "summary": row.get("summary"),
        "triage_state": row.get("triage_state"),
        "workflow_state": row.get("workflow_state"),
        "freshness": row.get("freshness"),
        "score": row.get("score"),
        "band": row.get("band"),
        "why": row.get("why"),
        "consequence": row.get("consequence"),
        "events": list(row.get("events") or [])[:40],
        "verification_evidence": _normalize_verification_evidence(row.get("verification_evidence")),
        "source_refs": list(row.get("source_refs") or []),
        "aliases": list(row.get("aliases") or []),
        "first_seen": row.get("first_seen"),
        "last_seen": row.get("last_seen") or row.get("latest_observation"),
        "routing": "bcl_tracker" if family == "bcl" else "collector_finding",
    }
    return {"kind": "inbox_evidence", "issue": evidence, "error": None}
