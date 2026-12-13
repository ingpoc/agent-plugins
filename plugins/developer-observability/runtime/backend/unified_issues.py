"""Phase-1 unified read-only Inbox: BCL tracker issues + collector findings.

One priority formula for MCP and HTTP. Ranking version: inbox-priority-v1.
Schema version for unified records: unified-issue/v2.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

RANKING_VERSION = "inbox-priority-v1"
SCHEMA_VERSION = "unified-issue/v2"
STALE_AFTER = timedelta(hours=24)
COMPACT_BUDGET = 3000

# Impact I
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


def _now():
    return datetime.now(timezone.utc)


def _parse(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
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


def derive_project(finding: dict) -> str:
    """Findings often have project=null; derive from source / workflow_id / owner_ref."""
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
        # wf:samantha:... or owner:samantha — skip role prefixes
        for token in re.findall(r"[a-z0-9][a-z0-9._-]{1,64}", raw, flags=re.I):
            if token.lower() not in skip:
                return token
    return "unassigned"


def impact_I(record: dict) -> tuple[float, str]:
    """Return (I, label). Unknown defaults to 0.4 with uncertainty label."""
    kind = str(record.get("kind") or "").lower()
    severity = str(record.get("severity") or record.get("status_raw") or "").lower()
    title = str(record.get("title") or record.get("headline") or "").lower()
    if "critical" in severity or "critical" in title:
        return I_CRITICAL_WORKFLOW, "critical_workflow_failure"
    if kind in {"storage"} or ("gib" in title and "warn" in title) or ("over" in title and "gib" in title):
        return I_DEGRADATION, "measurable_degradation"
    if any(tok in title for tok in ("release", "blocker", "merge gate", "ci red")):
        return I_RELEASE_BLOCKER, "release_blocker"
    if kind in {"failure"} or severity in {"blocked", "failing", "failed"}:
        return I_FUNCTIONAL, "functional_failure"
    if kind in {"latency_hotspot", "turn_latency", "redundancy"}:
        return I_DEGRADATION, "measurable_degradation"
    if kind in {"island_layout"}:
        return I_INCONVENIENCE, "inconvenience"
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
    """F from supporting sources: current / delayed / stale / unknown."""
    now = now or _now()
    ages = [a for a in source_ages if a is not None]
    if not ages:
        return F_UNKNOWN, "unknown"
    oldest = max(ages)
    hours = oldest.total_seconds() / 3600.0
    if hours <= 6:
        return F_CURRENT, "current"
    if hours <= 24:
        return F_DELAYED, "delayed"
    return F_STALE, "stale"


def score_priority(*, I, R, G, A, B, F) -> dict:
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
    }


def golden_score_example() -> dict:
    """Spec golden: release blocker, 4 combos, 7 fails, 10 days, regression → 79."""
    return score_priority(
        I=I_RELEASE_BLOCKER,
        R=recurrence_R(7)[0],
        G=1.0,
        A=age_A(10)[0],
        B=breadth_B(4)[0],
        F=F_CURRENT,
    )


def _fingerprint(*parts: str) -> str:
    blob = "|".join(parts)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def finding_to_record(finding: dict, *, generated_at=None, now=None) -> dict:
    now = now or _now()
    project = derive_project(finding)
    issue_id = str(finding.get("finding_key") or finding.get("id") or _fingerprint(str(finding)))
    status = str(finding.get("status") or "active").lower()
    first = finding.get("first_seen")
    last = finding.get("last_seen")
    failed = finding.get("failed_attempt_count")
    if not isinstance(failed, int):
        failed = None
    recoveries = finding.get("confirmed_recovery_count")
    is_regression = None
    if isinstance(recoveries, int) and recoveries > 0 and status == "active":
        is_regression = True
    elif status in {"recovered", "stale"}:
        is_regression = False
    unresolved_days = _age_days(first, now) if status == "active" else _age_days(first, _parse(last) or now)
    source_age = None
    gen = _parse(generated_at)
    last_dt = _parse(last)
    if last_dt is not None:
        source_age = now - last_dt
    elif gen is not None:
        source_age = now - gen
    I, i_label = impact_I({**finding, "title": finding.get("headline"), "kind": finding.get("kind")})
    R, r_lab = recurrence_R(failed if status != "stale" else failed)
    G, g_lab = regression_G(is_regression)
    A, a_lab = age_A(unresolved_days)
    B, b_lab = breadth_B(1)  # one project-harness combo observed for a finding row
    F, f_lab = freshness_F([source_age], now=now)
    if status == "stale":
        F, f_lab = F_STALE, "stale"
    ranking = score_priority(I=I, R=R, G=G, A=A, B=B, F=F)
    if status == "recovered":
        triage = "hidden_resolved"
    elif status == "stale" or f_lab == "stale":
        triage = "needs_recheck"
    else:
        triage = "triage"
    return {
        "schema_version": SCHEMA_VERSION,
        "issue_id": issue_id,
        "aliases": [],
        "fingerprint": _fingerprint("finding", issue_id),
        "fingerprint_version": "v1",
        "project_id": project,
        "owner_ref": finding.get("owner_ref"),
        "title": finding.get("headline") or issue_id,
        "summary": finding.get("headline") or "",
        "kind": finding.get("kind") or "unknown",
        "impact": i_label,
        "severity": status,
        "done_when": None,
        "triage_state": triage,
        "workflow_state": None,  # automatic findings stay out of BCL workflow
        "observed_condition": status,
        "verification_state": "independent",
        "independent": True,
        "first_seen": first,
        "last_seen": last,
        "failed_runs_30d": failed,
        "affected_scopes": [project],
        "regression_of": None,
        "score": ranking["score"],
        "score_components": {
            **ranking["components"],
            "labels": {"I": i_label, "R": r_lab, "G": g_lab, "A": a_lab, "B": b_lab, "F": f_lab},
            "why": ranking["why"],
        },
        "ranking_version": RANKING_VERSION,
        "freshness": f_lab,
        "band": ranking["band"],
        "why": ranking["why"],
        "source_refs": [{"kind": "collector_finding", "id": issue_id}],
        "provenance": "observed",
        "confidence": "medium",
        "source_family": "collector",
        "default_view": triage == "triage",
        "latest_observation": last or generated_at,
    }


def bcl_to_record(issue: dict, *, now=None, tracker_mtime=None) -> dict:
    now = now or _now()
    issue_id = str(issue.get("id") or issue.get("issue_id") or "")
    state = str(issue.get("state") or "untested").lower()
    first = (issue.get("first_seen") or {}).get("at") if isinstance(issue.get("first_seen"), dict) else issue.get("first_seen")
    last = issue.get("last_seen_at") or issue.get("last_evidence")
    events = issue.get("events") or []
    if not last and events:
        times = [_parse(e.get("at")) for e in events if isinstance(e, dict)]
        times = [t for t in times if t]
        if times:
            last = max(times).isoformat()
    attempts = issue.get("attempts")
    failed = attempts if isinstance(attempts, int) and attempts > 0 else None
    # Count fail events in 30d when present
    window_start = now - timedelta(days=30)
    fail_n = 0
    for event in events:
        if not isinstance(event, dict):
            continue
        if event.get("kind") not in {"fail", "review_failed", "owner_rejected", "blocked"}:
            continue
        at = _parse(event.get("at"))
        if at and at >= window_start:
            fail_n += 1
    if fail_n:
        failed = fail_n
    is_regression = True if state == "regressed" else (False if state == "resolved" else None)
    unresolved_days = None if state in {"resolved", "parked"} else _age_days(first, now)
    source_age = None
    last_dt = _parse(last) or _parse(first)
    if last_dt is not None:
        source_age = now - last_dt
    elif tracker_mtime is not None:
        source_age = now - tracker_mtime
    I, i_label = impact_I({
        "kind": "failure" if state in {"blocked", "regressed"} else "tracker",
        "title": issue.get("title"),
        "severity": state,
        "status_raw": issue.get("status_raw"),
    })
    if state == "blocked" and "release" not in str(issue.get("title") or "").lower():
        I, i_label = I_FUNCTIONAL, "functional_failure"
    R, r_lab = recurrence_R(failed)
    G, g_lab = regression_G(is_regression)
    A, a_lab = age_A(unresolved_days)
    B, b_lab = breadth_B(1)
    F, f_lab = freshness_F([source_age], now=now)
    ranking = score_priority(I=I, R=R, G=G, A=A, B=B, F=F)
    default_view = state not in {"resolved", "parked"}
    triage = "workflow"
    if state == "parked":
        triage = "parked"
    elif state == "resolved":
        triage = "hidden_resolved"
    elif f_lab == "stale":
        triage = "needs_recheck"
    return {
        "schema_version": SCHEMA_VERSION,
        "issue_id": issue_id,
        "aliases": [],
        "fingerprint": _fingerprint("bcl", issue_id),
        "fingerprint_version": "v1",
        "project_id": issue.get("area") or issue.get("project") or "agent-plugins",
        "owner_ref": None,
        "title": issue.get("title") or issue_id,
        "summary": issue.get("summary") or issue.get("title") or "",
        "kind": "tracker",
        "impact": i_label,
        "severity": state,
        "done_when": issue.get("done_when"),
        "triage_state": triage,
        "workflow_state": state,
        "observed_condition": issue.get("status_raw") or state,
        "verification_state": "declared",
        "independent": False,
        "first_seen": first,
        "last_seen": last,
        "failed_runs_30d": failed,
        "affected_scopes": [issue.get("area") or "agent-plugins"],
        "regression_of": None,
        "score": ranking["score"],
        "score_components": {
            **ranking["components"],
            "labels": {"I": i_label, "R": r_lab, "G": g_lab, "A": a_lab, "B": b_lab, "F": f_lab},
            "why": ranking["why"],
        },
        "ranking_version": RANKING_VERSION,
        "freshness": f_lab,
        "band": ranking["band"],
        "why": ranking["why"],
        "source_refs": [{"kind": "bcl_tracker", "id": issue_id}],
        "provenance": "declared",
        "confidence": "high",
        "source_family": "bcl",
        "default_view": default_view and triage != "needs_recheck",
        "latest_observation": last or first,
        "needs_you": bool(issue.get("needs_you")),
    }


def load_findings_document(path: Path | None) -> dict:
    if path is None or not Path(path).is_file():
        return {"findings": [], "generated_at": None, "coverage_gaps": [], "snapshot_id": None}
    data = json.loads(Path(path).read_text())
    if not isinstance(data, dict):
        return {"findings": [], "generated_at": None, "coverage_gaps": [], "snapshot_id": None}
    return data


def source_freshness(findings_doc: dict, bcl_mtime=None, now=None) -> dict:
    now = now or _now()
    gaps = findings_doc.get("coverage_gaps") or []
    sources = []
    gen = _parse(findings_doc.get("generated_at"))
    findings_age = (now - gen) if gen else None
    sources.append({
        "source": "findings.json",
        "as_of": findings_doc.get("generated_at"),
        "age_seconds": int(findings_age.total_seconds()) if findings_age else None,
        "stale": bool(findings_age and findings_age > STALE_AFTER),
    })
    for gap in gaps:
        if not isinstance(gap, dict):
            continue
        age = gap.get("age_seconds")
        sources.append({
            "source": gap.get("source"),
            "as_of": None,
            "age_seconds": age,
            "stale": gap.get("status") == "stale" or (isinstance(age, (int, float)) and age > STALE_AFTER.total_seconds()),
        })
    if bcl_mtime is not None:
        age = now - bcl_mtime
        sources.append({
            "source": "bcl_tracker",
            "as_of": bcl_mtime.isoformat(),
            "age_seconds": int(age.total_seconds()),
            "stale": age > STALE_AFTER,
        })
    stale = [s for s in sources if s.get("stale")]
    return {
        "sources": sources,
        "stale_count": len(stale),
        "warning": (
            f"{len(stale)} source(s) older than 24h: "
            + ", ".join(str(s.get("source")) for s in stale[:5])
        ) if stale else None,
    }


def merge_inbox(*, findings_doc: dict, bcl_issues: list, now=None, bcl_mtime=None,
                project_filter: str | None = None) -> dict:
    """Merge sources into ranked rows + explicit exclusions. Read-only."""
    now = now or _now()
    exclusions = []
    rows = []
    findings = list(findings_doc.get("findings") or [])
    input_count = len(findings) + len(bcl_issues)

    seen_fp = {}
    for finding in findings:
        if not isinstance(finding, dict):
            exclusions.append({"id": None, "reason": "invalid_finding", "detail": "non-object"})
            continue
        record = finding_to_record(finding, generated_at=findings_doc.get("generated_at"), now=now)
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
                "detail": "collector recovered",
            })
            continue
        seen_fp[fp] = record["issue_id"]
        rows.append(record)

    for issue in bcl_issues:
        if not isinstance(issue, dict):
            exclusions.append({"id": None, "reason": "invalid_bcl", "detail": "non-object"})
            continue
        record = bcl_to_record(issue, now=now, tracker_mtime=bcl_mtime)
        if project_filter and project_filter not in {"all", "*"} and record["project_id"] != project_filter:
            # Also allow filter by requested project id matching agent-plugins area
            if record["project_id"] != project_filter and project_filter != "agent-plugins":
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
                "detail": "bcl resolved/parked",
            })
            continue
        if record["triage_state"] == "parked":
            exclusions.append({
                "id": record["issue_id"], "reason": "parked_hidden_by_filter",
                "detail": "deliberately parked",
            })
            continue
        seen_fp[fp] = record["issue_id"]
        rows.append(record)

    def sort_key(row):
        # Critical current incidents first group via score; needs_recheck after active
        recheck = 1 if row.get("triage_state") == "needs_recheck" else 0
        latest = _parse(row.get("latest_observation")) or datetime.min.replace(tzinfo=timezone.utc)
        return (recheck, -int(row.get("score") or 0), -latest.timestamp(), str(row.get("issue_id") or ""))

    rows.sort(key=sort_key)

    accounting = {
        "input": input_count,
        "rows": len(rows),
        "excluded": len(exclusions),
        "excluded_by_reason": {},
    }
    for row in exclusions:
        reason = row.get("reason") or "unknown"
        accounting["excluded_by_reason"][reason] = accounting["excluded_by_reason"].get(reason, 0) + 1
    accounting["balanced"] = accounting["input"] == accounting["rows"] + accounting["excluded"]

    freshness = source_freshness(findings_doc, bcl_mtime=bcl_mtime, now=now)
    return {
        "schema_version": SCHEMA_VERSION,
        "ranking_version": RANKING_VERSION,
        "snapshot_id": findings_doc.get("snapshot_id") or f"inbox-{int(now.timestamp())}",
        "scope": project_filter or "all",
        "coverage": freshness,
        "accounting": accounting,
        "exclusions": exclusions,
        "issues": rows,
        "counts": {
            "rows": len(rows),
            "needs_recheck": sum(1 for r in rows if r.get("triage_state") == "needs_recheck"),
            "active_incidents": sum(1 for r in rows if r.get("triage_state") != "needs_recheck"),
            "by_band": {
                band: sum(1 for r in rows if r.get("band") == band)
                for band in ("Critical", "High", "Medium", "Low")
            },
        },
    }


def compact_inbox(payload: dict, *, limit: int = 8) -> dict:
    """Model-facing compact JSON under COMPACT_BUDGET bytes."""
    issues = payload.get("issues") or []
    top = []
    for row in issues:
        if len(top) >= limit:
            break
        if row.get("triage_state") == "needs_recheck" and len(top) >= max(3, limit // 2):
            continue
        top.append({
            "id": row.get("issue_id"),
            "title": (row.get("title") or "")[:80],
            "score": row.get("score"),
            "why": (row.get("why") or "")[:100],
            "state": row.get("workflow_state") or row.get("observed_condition"),
            "next": "inspect" if row.get("triage_state") != "needs_recheck" else "recheck",
        })
    compact = {
        "snapshot_id": payload.get("snapshot_id"),
        "scope": payload.get("scope") or "all",
        "coverage": {"stale": (payload.get("coverage") or {}).get("stale_count", 0)},
        "counts": {
            "rows": (payload.get("counts") or {}).get("rows", 0),
            "active": (payload.get("counts") or {}).get("active_incidents", 0),
            "recheck": (payload.get("counts") or {}).get("needs_recheck", 0),
        },
        "issues": top,
        "more": len(issues) > len(top),
        "ranking_version": RANKING_VERSION,
    }
    if (payload.get("coverage") or {}).get("warning"):
        compact["stale_warning"] = True
    text = (
        f"Inbox {compact['counts']['rows']} rows "
        f"({compact['counts']['active']} active, {compact['counts']['recheck']} recheck); "
        f"top {len(top)} shown."
    )
    body = json.dumps(compact, separators=(",", ":"), ensure_ascii=False)
    # Trim titles if over budget
    while len(body.encode("utf-8")) > COMPACT_BUDGET and top:
        top[-1]["title"] = top[-1]["title"][:40]
        top[-1]["why"] = top[-1]["why"][:40]
        if len(top) > 3 and len(body.encode("utf-8")) > COMPACT_BUDGET:
            top.pop()
            compact["more"] = True
        compact["issues"] = top
        body = json.dumps(compact, separators=(",", ":"), ensure_ascii=False)
    return {"structured": compact, "text": text, "bytes": len(body.encode("utf-8")), "json": body}


def default_findings_path() -> Path:
    override = os.environ.get("DEVOBS_FINDINGS_JSON")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local/share/developer-observability/collected/findings.json"


def load_bcl_issues_safe(projects=("agent-plugins", "batched-change-list"), state_dir=None):
    """Read BCL tracker issues without mutating anything. Returns (issues, mtime_or_None)."""
    try:
        from backend.issue_state import build_issues
    except ImportError:
        from issue_state import build_issues  # type: ignore
    issues = []
    mtimes = []
    for project in projects:
        try:
            payload = build_issues(project, pr="current", scope="all", state_dir=state_dir)
        except Exception:
            continue
        for row in payload.get("issues") or []:
            if isinstance(row, dict):
                issues.append(row)
        # Approximate tracker freshness from payload snapshot_at if present
        snap = _parse(payload.get("snapshot_at"))
        # Prefer last event across issues
        for row in payload.get("issues") or []:
            for event in row.get("events") or []:
                at = _parse(event.get("at")) if isinstance(event, dict) else None
                if at:
                    mtimes.append(at)
        if snap:
            mtimes.append(snap)
    # Dedup BCL by id (same issue may appear if multiple projects somehow overlap)
    by_id = {}
    for row in issues:
        by_id[str(row.get("id"))] = row
    return list(by_id.values()), (max(mtimes) if mtimes else None)


def build_inbox(*, findings_path: Path | None = None, project: str | None = "all",
                state_dir=None, now=None, bcl_issues=None, bcl_mtime=None) -> dict:
    findings_path = findings_path or default_findings_path()
    findings_doc = load_findings_document(findings_path)
    if bcl_issues is None:
        bcl_issues, bcl_mtime = load_bcl_issues_safe(state_dir=state_dir)
    return merge_inbox(
        findings_doc=findings_doc,
        bcl_issues=bcl_issues,
        now=now,
        bcl_mtime=bcl_mtime,
        project_filter=project,
    )
