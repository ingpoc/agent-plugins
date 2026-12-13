"""Single-read inventory ingest for Inbox (PR 1).

`load_inventory` is the only stage that opens source files. Downstream stages
consume the returned Inventory; issue_trail and round_view reuse its catalog.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import inbox_authority as authority
from .inbox_domain import (
    CanonicalIssue,
    Closure,
    CoverageHealth,
    CoverageStatus,
    Declaration,
    DocumentReceipt,
    EvidenceEvent,
    EvidenceId,
    EvidenceSet,
    IssueIdentity,
    Known,
    Ledger,
    Outcome,
    ProjectId,
    Provenance,
    Rejection,
    RunId,
    Scope,
    Source,
    TrackerId,
    TriageHint,
    UNASSIGNED,
    Unknown,
    UnknownReason,
    VerifiedRecovery,
    aware_utc,
    known,
    unknown,
)

_READ_LOG: list[str] = []


def _record_read(path: Path) -> None:
    _READ_LOG.append(str(path.resolve()))


def reset_read_log() -> None:
    _READ_LOG.clear()


def read_log() -> tuple[str, ...]:
    return tuple(_READ_LOG)


def assert_single_reads() -> None:
    """Fail when any source path was opened more than once in this build."""
    counts: dict[str, int] = {}
    for path in _READ_LOG:
        counts[path] = counts.get(path, 0) + 1
    dupes = {path: n for path, n in counts.items() if n > 1}
    if dupes:
        raise AssertionError(f"duplicate_source_reads: {dupes}")


@dataclass(frozen=True)
class SourcePaths:
    state_dir: Path
    findings_path: Path | None = None
    config_path: Path | None = None
    scratch_projects: frozenset[str] = frozenset({"bcl-e2e-scratch"})


@dataclass
class Inventory:
    documents: list[DocumentReceipt] = field(default_factory=list)
    issues: list[CanonicalIssue] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    jobs_by_hash: dict[str, list[dict]] = field(default_factory=dict)
    trail_events_by_hash: dict[str, list[dict]] = field(default_factory=dict)
    coverage: list[CoverageHealth] = field(default_factory=list)
    document_ledger: Ledger = field(default_factory=lambda: Ledger(name="documents"))
    issue_ledger: Ledger = field(default_factory=lambda: Ledger(name="issue_records"))
    evidence_ledger: Ledger = field(default_factory=lambda: Ledger(name="evidence_records"))
    coverage_complete: bool = True
    tracker_nodes: list[authority.RolloverNode] = field(default_factory=list)
    owner_map: dict[str, str] = field(default_factory=dict)
    ambiguities: list = field(default_factory=list)
    path_hash_index: dict[str, Path] = field(default_factory=dict)
    raw_findings: list[dict] = field(default_factory=list)
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def conservation_ok(self) -> bool:
        return (
            self.document_ledger.balanced
            and self.issue_ledger.balanced
            and self.evidence_ledger.balanced
        )


def is_sync_cache_path(path: Path, state_root: Path) -> bool:
    """State-root-relative: first relative segment must be `sync`."""
    path = Path(path)
    try:
        rel = path.resolve().relative_to(Path(state_root).resolve())
        return bool(rel.parts) and rel.parts[0].lower() == "sync"
    except ValueError:
        return False


def is_sync_cache_document(data: dict) -> bool:
    return (
        isinstance(data, dict)
        and "main_sha" in data
        and "pull_requests" in data
        and "tracking" not in data
    )


def _read_json(path: Path) -> tuple[dict | list | None, str | None]:
    _record_read(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        return None, f"unreadable:{type(error).__name__}"
    try:
        return json.loads(text), None
    except ValueError as error:
        return None, f"invalid_json:{type(error).__name__}"


def _revision_of(path: Path, data: Any) -> str:
    if isinstance(data, dict):
        tracking = data.get("tracking") if isinstance(data.get("tracking"), dict) else {}
        for key in ("revision", "last_written_at", "written_at"):
            if tracking.get(key):
                return f"{path.name}:{tracking.get(key)}"
        if data.get("generated_at"):
            return f"{path.name}:{data.get('generated_at')}"
    try:
        return f"{path.name}:{path.stat().st_size}"
    except OSError:
        return path.name


def _positive_verification(finding: dict) -> VerifiedRecovery | None:
    evidence = finding.get("verification_evidence")
    if not isinstance(evidence, list):
        return None
    positive = {"pass", "passed", "fixed", "ok", "verified", "verified_fixed", "success", "done"}
    for row in evidence:
        if not isinstance(row, dict):
            continue
        outcome = str(row.get("outcome") or row.get("verdict") or row.get("status") or "").lower()
        if outcome not in positive:
            continue
        at = authority.parse_instant(row.get("timestamp") or row.get("at") or row.get("finished_at"))
        if at is None:
            continue
        eid = EvidenceId(str(row.get("id") or row.get("check_id") or f"ve:{at.isoformat()}"))
        project = ProjectId(str(finding.get("project") or UNASSIGNED))
        return VerifiedRecovery(
            passed_at=at,
            scope=Scope(project=project),
            evidence_id=eid,
        )
    for key in ("resolved_at", "fixed_at", "verified_at"):
        at = authority.parse_instant(finding.get(key))
        if at is not None and evidence:
            # timestamp alone without positive evidence row is not enough
            break
    return None


def _declaration_of(finding: dict) -> Declaration:
    status = str(finding.get("status") or "").strip().lower()
    if status in {"parked", "deferred"}:
        return Declaration.PARKED
    if status in {"verified_fixed", "closed", "resolved", "fixed"}:
        return Declaration.CLOSED
    if status in {"rejected"}:
        return Declaration.REJECTED
    return Declaration.OPEN


def _closure_for(finding: dict) -> Closure:
    declaration = _declaration_of(finding)
    recovery = _positive_verification(finding)
    rationale_text = finding.get("closure_rationale") or finding.get("blocked_reason")
    rationale: Known[str] | Unknown
    if isinstance(rationale_text, str) and rationale_text.strip():
        rationale = known(rationale_text.strip(), "declared")
    else:
        rationale = unknown(UnknownReason.ABSENT)
    if declaration == Declaration.CLOSED and recovery is None:
        # Owner decision: stays Needs recheck as "Closed — verification missing"
        return Closure.from_declaration(
            Declaration.CLOSED,
            rationale=rationale if isinstance(rationale, Known) else known(
                "Closed — verification missing", "derived_high"
            ),
            recovery=unknown(UnknownReason.ABSENT),
        )
    return Closure.from_declaration(
        declaration,
        rationale=rationale,
        recovery=recovery if recovery is not None else unknown(UnknownReason.ABSENT),
    )


def _first_seen(finding: dict) -> Known[datetime] | Unknown:
    for key in ("first_seen_at", "created_at"):
        at = authority.parse_instant(finding.get(key))
        if at is not None:
            return known(at, "declared")
    first = finding.get("first_seen")
    if isinstance(first, dict):
        at = authority.parse_instant(first.get("at"))
        if at is not None:
            return known(at, "observed")
    if isinstance(first, str):
        at = authority.parse_instant(first)
        if at is not None:
            return known(at, "declared")
    return unknown(UnknownReason.ABSENT)


def _collector_refs(finding: dict) -> list[str]:
    details = finding.get("details") if isinstance(finding.get("details"), dict) else {}
    refs = []
    blob = str(details.get("Observability issue") or details.get("observability_issue") or "")
    import re
    refs.extend(re.findall(r"\b(?:col|sto)-[a-f0-9]{8,}\b", blob, flags=re.I))
    key = details.get("finding_key")
    if isinstance(key, str) and key.strip():
        refs.append(key.strip())
    return refs


def discover_tracker_paths(state_dir: Path) -> list[Path]:
    root = Path(state_dir)
    if not root.is_dir():
        return []
    paths = []
    for path in sorted(root.glob("*/*.json")):
        if path.name in {"archive.json", "parked.json", "registry.json"} or path.name.startswith("."):
            continue
        if path.parent.name == "viewers" or path.name.endswith(".viewer.json"):
            continue
        paths.append(path)
    return paths


def load_jobs_for_hashes(
    state_dir: Path,
    path_hashes: set[str],
) -> dict[str, list[dict]]:
    """Read each matching events.jsonl once; key by path hash."""
    root = Path(state_dir)
    out: dict[str, list[dict]] = {}
    # BCL stores jobs under <state>/<sha256>/events.jsonl OR next to trackers
    # Observed Mini layout: events under project folder events.jsonl; hashed dirs for jobs
    for hash_dir in sorted(root.iterdir()) if root.is_dir() else []:
        if not hash_dir.is_dir():
            continue
        name = hash_dir.name
        if len(name) != 64 or any(c not in "0123456789abcdef" for c in name.lower()):
            continue
        if path_hashes and name not in path_hashes:
            continue
        events_path = hash_dir / "events.jsonl"
        if not events_path.is_file():
            continue
        _record_read(events_path)
        rows = []
        try:
            for line in events_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    row = {**row, "_job_dir": name, "tracker_hash": name}
                    rows.append(row)
        except OSError:
            continue
        out[name] = rows
    return out


def _classify_coverage(stats: dict, source: str, now: datetime) -> CoverageHealth:
    item = stats.get(source) if isinstance(stats, dict) else None
    if not isinstance(item, dict):
        return CoverageHealth(source=source, status=CoverageStatus.UNKNOWN)
    missing = int(item.get("missing") or 0)
    skipped = int(item.get("skipped") or 0)
    io_errors = int(item.get("io_errors") or 0)
    last_event_at = item.get("last_event_at")
    age = None
    if last_event_at:
        at = authority.parse_instant(last_event_at)
        if at is not None:
            age = max(0, int((now - at).total_seconds()))
    stale_after = int(item.get("stale_after_s") or 86400)
    if missing:
        status = CoverageStatus.MISSING
    elif io_errors:
        status = CoverageStatus.IO_ERROR
    elif skipped:
        status = CoverageStatus.SKIPPED
    elif age is not None and age > stale_after:
        status = CoverageStatus.STALE
    elif item.get("read") and not io_errors and not skipped:
        status = CoverageStatus.COLLECTED
    else:
        status = CoverageStatus.UNKNOWN
    return CoverageHealth(
        source=source,
        status=status,
        missing=missing,
        skipped=skipped,
        io_errors=io_errors,
        dropped_rows=skipped,
        last_event_at=str(last_event_at) if last_event_at else None,
        heartbeat_at=None,
        age_seconds=age,
    )


def load_inventory(paths: SourcePaths, *, now: datetime | None = None) -> Inventory:
    """Ingest once. Capture now once per build (caller may pass it)."""
    reset_read_log()
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    inv = Inventory(now=now, owner_map=authority.configured_owner_map(paths.config_path))
    state_dir = Path(paths.state_dir)
    doc_disp: list[tuple[str, str]] = []
    issue_disp: list[tuple[str, str]] = []
    evidence_disp: list[tuple[str, str]] = []

    discovered_docs = 0
    accepted_docs = 0
    rejected_docs = 0
    excluded_docs = 0

    raw_issue_count = 0
    valid_issue_count = 0
    rejected_issue_count = 0

    tracker_paths = discover_tracker_paths(state_dir)
    nodes: list[authority.RolloverNode] = []
    accepted_paths: list[Path] = []

    for path in tracker_paths:
        discovered_docs += 1
        locator = str(path)
        if is_sync_cache_path(path, state_dir):
            excluded_docs += 1
            doc_disp.append((locator, "sync_cache"))
            inv.documents.append(DocumentReceipt(
                path=locator, disposition="sync_cache", revision=None, record_count=0,
                detail="state-root sync/",
            ))
            # Still need to confirm shape without double-counting reads if we peek
            data, err = _read_json(path)
            if err:
                inv.coverage_complete = False
            continue
        folder = path.parent.name
        project_guess = folder.split("--", 1)[-1] if "--" in folder else folder
        if project_guess in paths.scratch_projects or folder.endswith("--bcl-e2e-scratch"):
            excluded_docs += 1
            doc_disp.append((locator, "scratch"))
            inv.documents.append(DocumentReceipt(
                path=locator, disposition="scratch", revision=None, record_count=0,
                detail="scratch_policy",
            ))
            continue

        data, err = _read_json(path)
        if err or not isinstance(data, dict):
            rejected_docs += 1
            doc_disp.append((locator, "unreadable" if err and err.startswith("unreadable") else "invalid"))
            inv.documents.append(DocumentReceipt(
                path=locator,
                disposition="unreadable" if err and "unreadable" in err else "invalid",
                revision=None,
                record_count=None,
                detail=err or "non_object",
            ))
            inv.coverage_complete = False
            inv.rejections.append(Rejection(
                source=Source.TRACKER, revision=path.name, locator=locator,
                code="unreadable_document" if err and "unreadable" in (err or "") else "invalid_document",
            ))
            continue

        if is_sync_cache_document(data):
            excluded_docs += 1
            doc_disp.append((locator, "sync_cache"))
            inv.documents.append(DocumentReceipt(
                path=locator, disposition="sync_cache",
                revision=_revision_of(path, data), record_count=0, detail="sync_shape",
            ))
            continue

        if not (
            isinstance(data.get("tracking"), dict) or isinstance(data.get("findings"), list)
        ):
            rejected_docs += 1
            doc_disp.append((locator, "invalid"))
            inv.documents.append(DocumentReceipt(
                path=locator, disposition="invalid", revision=_revision_of(path, data),
                record_count=0, detail="not_tracker",
            ))
            inv.rejections.append(Rejection(
                source=Source.TRACKER, revision=path.name, locator=locator, code="not_tracker",
            ))
            continue

        owner = authority.resolve_owner(path, data, inv.owner_map)
        if owner is None:
            # Contradictory / unresolvable — reject document ownership, keep record accounting
            rejected_docs += 1
            doc_disp.append((locator, "invalid"))
            inv.documents.append(DocumentReceipt(
                path=locator, disposition="invalid", revision=_revision_of(path, data),
                record_count=None, detail="ownership_ambiguous",
            ))
            inv.rejections.append(Rejection(
                source=Source.TRACKER, revision=path.name, locator=locator,
                code="ownership_ambiguous",
            ))
            inv.coverage_complete = False
            continue

        findings = data.get("findings") if isinstance(data.get("findings"), list) else []
        finding_ids: set[str] = set()
        for index, finding in enumerate(findings):
            raw_issue_count += 1
            loc = f"{locator}#findings[{index}]"
            if not isinstance(finding, dict):
                rejected_issue_count += 1
                issue_disp.append((loc, "rejected"))
                inv.rejections.append(Rejection(
                    source=Source.TRACKER, revision=path.name, locator=loc, code="non_object_finding",
                ))
                continue
            fid = finding.get("id")
            if not fid:
                rejected_issue_count += 1
                issue_disp.append((loc, "rejected"))
                inv.rejections.append(Rejection(
                    source=Source.TRACKER, revision=path.name, locator=loc, code="idless_finding",
                ))
                continue
            fid = str(fid)
            finding_ids.add(fid)
            valid_issue_count += 1
            issue_disp.append((loc, "accepted"))
            revision = authority.build_tracker_revision(path, data, project=owner)
            closure = _closure_for(finding)
            identity = IssueIdentity(project=owner, family="tracker", key=fid)
            events: list[EvidenceEvent] = []
            # verification_evidence → typed events (positive / inconclusive)
            ve = finding.get("verification_evidence")
            if isinstance(ve, list):
                for v_i, row in enumerate(ve):
                    evidence_disp.append((f"{loc}/ve[{v_i}]", "accepted" if isinstance(row, dict) else "rejected"))
                    if not isinstance(row, dict):
                        continue
                    at = authority.parse_instant(row.get("timestamp") or row.get("at"))
                    outcome_raw = str(row.get("outcome") or row.get("verdict") or row.get("status") or "").lower()
                    if outcome_raw in {"pass", "passed", "fixed", "verified", "verified_fixed", "success", "done"}:
                        outcome = Outcome.PASSED
                    elif outcome_raw in {"fail", "failed", "not_fixed"}:
                        outcome = Outcome.FAILED
                    elif outcome_raw in {"inconclusive", "pending"}:
                        outcome = Outcome.INCONCLUSIVE
                    else:
                        outcome = Outcome.UNKNOWN
                    events.append(EvidenceEvent(
                        evidence_id=EvidenceId(f"{fid}:ve:{v_i}"),
                        run_id=unknown(UnknownReason.ABSENT),
                        observed_at=known(at, "observed") if at else unknown(UnknownReason.ABSENT),
                        scope=Scope(project=owner),
                        outcome=outcome,
                        source=Source.TRACKER,
                        provenance=(Provenance(
                            source=Source.TRACKER,
                            document_revision=revision.revision,
                            record_locator=f"{loc}/ve[{v_i}]",
                            method="declared",
                        ),),
                    ))
            issue = CanonicalIssue(
                identity=identity,
                aliases=frozenset(),
                authority=revision,
                workflow_state=str(finding.get("status") or "unknown"),
                closure=closure,
                evidence=EvidenceSet(
                    events=tuple(events),
                    first_seen=_first_seen(finding),
                    affected_pairs=frozenset(),
                    breadth_count=unknown(UnknownReason.ABSENT),
                    complete_failure_history=False,
                ),
                impact_category=(
                    known(str(finding.get("impact_category")), "declared")
                    if finding.get("impact_category")
                    else unknown(UnknownReason.ABSENT)
                ),
                provenance=(Provenance(
                    source=Source.TRACKER,
                    document_revision=revision.revision,
                    record_locator=loc,
                    method="declared",
                ),),
            )
            # Stash collector refs on a private attribute via workflow extension:
            # store in aliases as collector identities for authority selection later
            refs = _collector_refs(finding)
            if refs:
                aliases = set(issue.aliases)
                for ref in refs:
                    aliases.add(IssueIdentity(project=owner, family="collector", key=ref))
                object.__setattr__(issue, "aliases", frozenset(aliases))
            inv.issues.append(issue)

        accepted_docs += 1
        doc_disp.append((locator, "accepted"))
        inv.documents.append(DocumentReceipt(
            path=locator, disposition="accepted", revision=_revision_of(path, data),
            record_count=len(finding_ids),
        ))
        accepted_paths.append(path)
        nodes.append(authority.RolloverNode(
            revision=authority.build_tracker_revision(path, data, project=owner),
            finding_ids=frozenset(finding_ids),
            path=path,
        ))

    inv.tracker_nodes = nodes
    inv.path_hash_index = authority.build_path_hash_index(accepted_paths)
    inv.jobs_by_hash = load_jobs_for_hashes(state_dir, set(inv.path_hash_index))

    # Also read per-project events.jsonl once (trail) — keyed by folder, not bare ID
    for folder in sorted({path.parent for path in accepted_paths}):
        events_path = folder / "events.jsonl"
        if not events_path.is_file():
            continue
        _record_read(events_path)
        rows = []
        try:
            for line in events_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
        except OSError:
            inv.coverage_complete = False
            continue
        # Index by each accepted tracker hash in this folder
        for path in accepted_paths:
            if path.parent == folder:
                inv.trail_events_by_hash.setdefault(authority.tracker_path_hash(path), []).extend(rows)

    # Collector findings
    findings_path = paths.findings_path
    if findings_path is None:
        env = os.environ.get("DEVOBS_FINDINGS_JSON")
        if env:
            findings_path = Path(env)
    if findings_path and Path(findings_path).exists():
        findings_path = Path(findings_path)
        discovered_docs += 1
        data, err = _read_json(findings_path)
        if err or not isinstance(data, dict):
            rejected_docs += 1
            doc_disp.append((str(findings_path), "unreadable" if err else "invalid"))
            inv.documents.append(DocumentReceipt(
                path=str(findings_path),
                disposition="unreadable" if err else "invalid",
                revision=None, record_count=None, detail=err or "invalid",
            ))
            inv.coverage_complete = False
        else:
            accepted_docs += 1
            doc_disp.append((str(findings_path), "accepted"))
            findings = data.get("findings") if isinstance(data.get("findings"), list) else []
            inv.documents.append(DocumentReceipt(
                path=str(findings_path), disposition="accepted",
                revision=_revision_of(findings_path, data), record_count=len(findings),
            ))
            inv.raw_findings = [f for f in findings if isinstance(f, dict)]
            stats = data.get("collector_stats") if isinstance(data.get("collector_stats"), dict) else {}
            # Prefer producer-emitted distinct failure classes from coverage_details
            details = data.get("coverage_details") if isinstance(data.get("coverage_details"), dict) else {}
            sources = set(stats) | set(details)
            for gap in data.get("coverage_gaps") or []:
                if isinstance(gap, dict) and gap.get("source"):
                    sources.add(gap["source"])
            for source in sorted(sources):
                detail = details.get(source) if isinstance(details.get(source), dict) else {}
                # Merge stats + detail fields for classification
                merged_stat = {**(stats.get(source) or {}), **detail}
                # Map producer fields: skipped / io_errors / missing preserved distinctly
                if detail.get("status") == "skipped" or merged_stat.get("skipped"):
                    merged_stat["skipped"] = int(merged_stat.get("skipped") or detail.get("dropped_rows") or 1)
                if detail.get("status") in {"io_error", "unavailable", "error", "failed", "read_failed"}:
                    merged_stat["io_errors"] = int(merged_stat.get("io_errors") or 1)
                if detail.get("status") == "missing" or merged_stat.get("missing"):
                    merged_stat["missing"] = int(merged_stat.get("missing") or 1)
                health = _classify_coverage({source: merged_stat}, source, now)
                inv.coverage.append(health)
            for index, finding in enumerate(findings):
                raw_issue_count += 1
                loc = f"{findings_path}#findings[{index}]"
                if not isinstance(finding, dict):
                    rejected_issue_count += 1
                    issue_disp.append((loc, "rejected"))
                    inv.rejections.append(Rejection(
                        source=Source.COLLECTOR, revision=str(findings_path.name),
                        locator=loc, code="non_object_finding",
                    ))
                    continue
                key = finding.get("finding_key") or finding.get("id")
                if not key:
                    rejected_issue_count += 1
                    issue_disp.append((loc, "rejected"))
                    inv.rejections.append(Rejection(
                        source=Source.COLLECTOR, revision=str(findings_path.name),
                        locator=loc, code="idless_finding",
                    ))
                    continue
                valid_issue_count += 1
                issue_disp.append((loc, "accepted"))
                project = ProjectId(str(
                    finding.get("owner_ref")
                    or (finding.get("latest_evidence") or {}).get("project")
                    or UNASSIGNED
                ))
                # Ambiguous collector ownership → unassigned partition
                if project != UNASSIGNED and project not in inv.owner_map.values():
                    mapped = inv.owner_map.get(str(project)) or inv.owner_map.get(str(project).lower())
                    project = ProjectId(mapped) if mapped else UNASSIGNED
                identity = IssueIdentity(project=project, family="collector", key=str(key))
                inv.issues.append(CanonicalIssue(
                    identity=identity,
                    aliases=frozenset(),
                    authority=unknown(UnknownReason.ABSENT),
                    workflow_state=str(finding.get("status") or "active"),
                    closure=Closure.from_declaration(Declaration.OPEN),
                    evidence=EvidenceSet(
                        events=(),
                        first_seen=_first_seen(finding),
                        affected_pairs=frozenset(),
                        breadth_count=unknown(UnknownReason.ABSENT),
                        complete_failure_history=bool(finding.get("failure_attempt_times_complete")),
                    ),
                    impact_category=unknown(UnknownReason.ABSENT),
                    provenance=(Provenance(
                        source=Source.COLLECTOR,
                        document_revision=_revision_of(findings_path, data),
                        record_locator=loc,
                        method="observed",
                    ),),
                ))

    # Rollover ambiguity receipts for tracker issues
    by_project: dict[str, list[authority.RolloverNode]] = {}
    for node in nodes:
        by_project.setdefault(str(node.revision.project), []).append(node)
    seen_ids: set[tuple[str, str]] = set()
    for issue in inv.issues:
        if issue.identity.family != "tracker":
            continue
        key = (str(issue.identity.project), issue.identity.key)
        if key in seen_ids:
            continue
        seen_ids.add(key)
        selection = authority.select_authoritative(
            by_project.get(str(issue.identity.project), []),
            issue_id=issue.identity.key,
            project=issue.identity.project,
        )
        inv.ambiguities.extend(selection.ambiguities)

    inv.document_ledger = Ledger(
        name="documents",
        discovered=discovered_docs,
        accepted=accepted_docs,
        rejected=rejected_docs,
        excluded=excluded_docs,
        dispositions=tuple(doc_disp),
    )
    # valid + rejected = raw
    inv.issue_ledger = Ledger(
        name="issue_records",
        discovered=raw_issue_count,
        accepted=valid_issue_count,
        rejected=rejected_issue_count,
        excluded=0,
        dispositions=tuple(issue_disp),
    )
    inv.evidence_ledger = Ledger(
        name="evidence_records",
        discovered=len(evidence_disp),
        accepted=sum(1 for _, d in evidence_disp if d == "accepted"),
        rejected=sum(1 for _, d in evidence_disp if d == "rejected"),
        excluded=0,
        dispositions=tuple(evidence_disp),
    )
    return inv


def jobs_for_issue(
    inventory: Inventory,
    *,
    tracker_path: Path,
    issue_id: str,
    project: ProjectId | None = None,
) -> list[dict]:
    """Exact hash join + finding_ids membership. Never bare-ID across trackers."""
    path_hash = authority.tracker_path_hash(tracker_path)
    rows = list(inventory.jobs_by_hash.get(path_hash) or ())
    rows.extend(inventory.trail_events_by_hash.get(path_hash) or ())
    matched = []
    for row in rows:
        ids = row.get("finding_ids") if isinstance(row.get("finding_ids"), list) else []
        extra = row.get("ids") if isinstance(row.get("ids"), list) else []
        if issue_id not in {str(x) for x in (*ids, *extra) if x}:
            continue
        job_dir = row.get("_job_dir") or row.get("tracker_hash")
        if job_dir and str(job_dir) != path_hash:
            continue
        if project is not None and not authority.job_matches_tracker(
            row, tracker_path=tracker_path, tracker_project=project, path_hash=path_hash,
        ):
            # Hash match with contradictory owners is rejected inside job_matches_tracker
            if job_dir == path_hash:
                continue
        matched.append(row)
    return matched
