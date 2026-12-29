"""Single-read inventory ingest for Inbox (PR 1).

`load_inventory` is the only stage that opens source files. Downstream stages
consume the returned Inventory; issue_trail and round_view reuse its catalog.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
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
# Per-build document cache only (ContextVar). Process-wide bleed across
# independent build_round / build_inbox calls is a production bug (F4 / N6).
_BUILD_DOC_CACHE: ContextVar[dict[str, Any] | None] = ContextVar(
    "inbox_build_doc_cache", default=None,
)


def _doc_cache() -> dict[str, Any]:
    cache = _BUILD_DOC_CACHE.get()
    if cache is None:
        cache = {}
        _BUILD_DOC_CACHE.set(cache)
    return cache


def _record_read(path: Path) -> None:
    _READ_LOG.append(str(path.resolve()))


def reset_read_log() -> None:
    _READ_LOG.clear()
    # Start a fresh per-build cache; do not keep a process-wide map.
    _BUILD_DOC_CACHE.set({})


def read_log() -> tuple[str, ...]:
    return tuple(_READ_LOG)


def cached_document(path: Path) -> Any | None:
    """Return a document body loaded in the current build, or None."""
    return _doc_cache().get(str(Path(path).resolve()))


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
    last_collection_at: datetime | None = None
    # Per-build document bodies — never a process-wide map (F4 / N6).
    documents_by_path: dict[str, Any] = field(default_factory=dict)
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


def _enumerate_raw_evidence_locators(
    finding: dict,
    *,
    loc: str,
    evidence_disp: list,
    disposition: str,
) -> None:
    """Count every raw evidence locator under a finding, independent of issue disposition.

    Conservation must see timeline / verification_evidence even when the finding is
    idless or otherwise rejected — dispositions only label, they do not gate discovery.
    """
    ve = finding.get("verification_evidence")
    if isinstance(ve, list):
        for v_i, _row in enumerate(ve):
            evidence_disp.append((f"{loc}/ve[{v_i}]", disposition))
    timeline = finding.get("event_timeline")
    if isinstance(timeline, list):
        for t_i, _row in enumerate(timeline):
            evidence_disp.append((f"{loc}/timeline[{t_i}]", disposition))


def raw_evidence_locator_count(data: dict, *, locator: str = "doc") -> int:
    """Independent walk of raw evidence sites (for conservation assertions / mutations)."""
    n = 0
    findings = data.get("findings") if isinstance(data.get("findings"), list) else []
    for index, finding in enumerate(findings):
        if not isinstance(finding, dict):
            continue
        loc = f"{locator}#findings[{index}]"
        ve = finding.get("verification_evidence")
        if isinstance(ve, list):
            n += len(ve)
        timeline = finding.get("event_timeline")
        if isinstance(timeline, list):
            n += len(timeline)
    return n


def _account_rejected_descendants(
    data: dict,
    *,
    locator: str,
    revision_name: str,
    code: str,
    raw_issue_count: int,
    rejected_issue_count: int,
    issue_disp: list,
    evidence_disp: list,
    rejections: list,
) -> tuple[int, int, int]:
    """Enumerate findings/evidence under a rejected document into conservation ledgers.

    Locators are counted independently of whether the document is later accepted.
    Returns (raw_issue_count, rejected_issue_count, raw_finding_n).
    """
    findings = data.get("findings") if isinstance(data.get("findings"), list) else []
    for index, finding in enumerate(findings):
        raw_issue_count += 1
        rejected_issue_count += 1
        loc = f"{locator}#findings[{index}]"
        issue_disp.append((loc, "rejected"))
        rejections.append(Rejection(
            source=Source.TRACKER, revision=revision_name, locator=loc, code=code,
        ))
        if not isinstance(finding, dict):
            continue
        _enumerate_raw_evidence_locators(
            finding, loc=loc, evidence_disp=evidence_disp, disposition="rejected",
        )
    return raw_issue_count, rejected_issue_count, len(findings)


def _read_json(path: Path) -> tuple[dict | list | None, str | None]:
    key = str(path.resolve())
    cache = _doc_cache()
    if key in cache:
        cached = cache[key]
        if isinstance(cached, tuple):
            return cached  # (None, err)
        return cached, None
    _record_read(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        err = f"unreadable:{type(error).__name__}"
        cache[key] = (None, err)
        return None, err
    try:
        data = json.loads(text)
    except ValueError as error:
        err = f"invalid_json:{type(error).__name__}"
        cache[key] = (None, err)
        return None, err
    cache[key] = data
    return data, None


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


def _verification_outcome(row: dict) -> Outcome:
    # Canonical state/outcome take precedence. Historical BCL attachments use a
    # leading verdict in a complete check receipt, not a bare prose note.
    states = {
        "pass": Outcome.PASSED, "passed": Outcome.PASSED, "passing": Outcome.PASSED,
        "fixed": Outcome.PASSED, "verified_fixed": Outcome.PASSED, "verified": Outcome.PASSED,
        "ok": Outcome.PASSED, "success": Outcome.PASSED, "done": Outcome.PASSED,
        "fail": Outcome.FAILED, "failed": Outcome.FAILED, "failing": Outcome.FAILED,
        "not_fixed": Outcome.FAILED, "not passing": Outcome.FAILED,
        "inconclusive": Outcome.INCONCLUSIVE, "pending": Outcome.INCONCLUSIVE,
        "blocked": Outcome.INCONCLUSIVE,
    }
    for key in ("state", "outcome", "status", "verdict"):
        value = row.get(key)
        if isinstance(value, str) and value.strip().lower() in states:
            return states[value.strip().lower()]
    fields = ("check_id", "checked", "expected", "observed", "build", "session", "reference")
    if not all(isinstance(row.get(key), str) and row[key].strip() for key in fields):
        return Outcome.UNKNOWN
    verdict = row.get("verdict")
    if not isinstance(verdict, str):
        return Outcome.UNKNOWN
    verdict = verdict.strip().lower()
    if verdict.startswith(("passing because ", "fixed because ")):
        return Outcome.PASSED
    if verdict.startswith(("failing because ", "not passing.", "not fully passing.", "not fixed because ")):
        return Outcome.FAILED
    return Outcome.UNKNOWN


def _verification_at(row: dict) -> datetime | None:
    return authority.parse_instant(row.get("timestamp") or row.get("at") or row.get("finished_at") or row.get("event_at"))


def _positive_verification(finding: dict, project: ProjectId) -> VerifiedRecovery | None:
    evidence = finding.get("verification_evidence")
    if not isinstance(evidence, list):
        return None
    latest = None
    negative_dates = set()
    for i, row in enumerate(evidence):
        if not isinstance(row, dict):
            continue
        at = _verification_at(row)
        if at is None:
            continue
        outcome = _verification_outcome(row)
        if outcome == Outcome.FAILED:
            negative_dates.add(at)
        if outcome == Outcome.PASSED and (latest is None or at >= latest.passed_at):
            latest = VerifiedRecovery(passed_at=at, scope=Scope(project=project),
                                      evidence_id=EvidenceId(f"{finding['id']}:ve:{i}"))
    # Contradictory checks at the same time are not independent recovery proof.
    return latest if latest is not None and latest.passed_at not in negative_dates else None


def _declaration_of(finding: dict) -> Declaration:
    status = str(finding.get("status") or "").strip().lower()
    if status in {"parked", "deferred"}:
        return Declaration.PARKED
    if status in {"verified_fixed", "closed", "resolved", "fixed"}:
        return Declaration.CLOSED
    if status in {"rejected"}:
        return Declaration.REJECTED
    return Declaration.OPEN


def _closure_for(finding: dict, owner: ProjectId) -> Closure:
    declaration = _declaration_of(finding)
    recovery = _positive_verification(finding, owner)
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


_FAIL_OUTCOMES = frozenset({"fail", "error", "failed", "tool_error", "failure"})
_PASS_OUTCOMES = frozenset({"recovered", "ok", "pass", "success", "passed"})


def _collector_impact(finding: dict) -> Known[str] | Unknown:
    category = str(
        finding.get("impact_category") or finding.get("declared_impact_category") or ""
    ).strip().lower()
    if category:
        return known(category, "declared")
    kind = str(finding.get("kind") or "").lower()
    kind_map = {
        "failure": "functional_failure",
        "storage": "measurable_degradation",
        "latency_hotspot": "measurable_degradation",
        "turn_latency": "measurable_degradation",
        "redundancy": "measurable_degradation",
        "island_layout": "inconvenience",
    }
    if kind in kind_map:
        return known(kind_map[kind], "derived_high")
    return unknown(UnknownReason.ABSENT)



def _collector_triage(finding: dict) -> tuple[str, str]:
    """Synthesize from known event types or bounded numeric facts, not raw log text."""
    evidence = finding.get("latest_evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    tool = evidence.get("tool")
    error = evidence.get("first_error_line")
    if tool == "mic_preflight":
        device = re.fullmatch(r"Error querying device (-?\d{1,4})", error or "") if isinstance(error, str) else None
        summary = (f"Microphone preflight could not query input device {device[1]}."
                   if device else "Microphone preflight recorded an input check failure.")
        return summary, "Check the selected microphone, then rerun microphone preflight."
    if tool == "api_test_dependencies" and evidence.get("error_type") == "node_dependency_missing":
        # Only re-use a bounded npm package identifier, never a raw log line.
        package = re.fullmatch(r"Missing Node dependency: ((?:@[a-z0-9][a-z0-9._-]{0,31}/)?"
                               r"[a-z0-9][a-z0-9._-]{0,63})", error or "") if isinstance(error, str) else None
        summary = (f"API tests did not start: Node dependency {package[1]} is missing."
                   if package else "API tests did not start because a Node dependency is missing.")
        if finding.get("source") == "likeminded:api-tests.jsonl":
            return summary, "Run npm ci, then npm run test:api:observed from the same checkout."
        return summary, "Run npm ci, then rerun npm run test:api from the same checkout and with the same log."
    if tool == "validation_api_start":
        if evidence.get("error_type") == "validation_port_occupied":
            return ("The validation API could not start because its port is already in use.",
                    "Use an available validation port or stop the listener from its owning session.")
        if evidence.get("error_type") == "validation_store_owned":
            return ("Another validation API already owns this database.",
                    "Reuse the owning API, or choose a separate validation database.")
    if tool == "response_overlap":
        return ("A model response was still active when another request was queued.",
                "Verify that a new request interrupts an in-progress response in a current run.")
    if finding.get("kind") == "storage":
        storage = finding.get("storage")
        storage = storage if isinstance(storage, dict) else {}
        used, limit = storage.get("bytes"), storage.get("warn_bytes")
        if all(type(n) is int and 0 <= n <= 2**60 for n in (used, limit)) and used > limit:
            return (f"An observability storage category uses {used / 2**30:.1f} GiB "
                    f"against a {limit / 2**30:.1f} GiB warning threshold.",
                    "Inspect storage by category before clearing any files.")
    if finding.get("error_class") == "collector_failure":
        return ("The collector could not fully read this source.",
                "Check Coverage gaps for the source, then rescan it after fixing access or the file.")
    if finding.get("kind") == "latency_hotspot":
        latency = finding.get("latency")
        measured = latency.get("p95_ms") if isinstance(latency, dict) else None
        if type(measured) in (int, float) and 0 <= measured < 10**8:
            return (f"The measured 95th-percentile step time was {measured:,.0f} ms.",
                    "Compare a current trace with a known-good run before attributing the slowdown.")
    if finding.get("junit_check"):
        return ("A test run recorded a failure for this check.",
                "Inspect the failing test output and verify with a new run of the same test.")
    return "", ""


def _collector_evidence(
    finding: dict, *, project: ProjectId, locator: str,
) -> tuple[tuple[EvidenceEvent, ...], frozenset[tuple[ProjectId, str]], Known[int] | Unknown]:
    """Normalize producer timeline / execution_evidence into typed events."""
    events: list[EvidenceEvent] = []
    rows: list[dict] = []
    exec_ev = finding.get("execution_evidence")
    if isinstance(exec_ev, list):
        rows.extend(r for r in exec_ev if isinstance(r, dict))
    timeline = finding.get("event_timeline")
    if isinstance(timeline, list):
        rows.extend(r for r in timeline if isinstance(r, dict))
    attempts = finding.get("failure_attempt_times")
    if isinstance(attempts, list) and not rows:
        for i, at_raw in enumerate(attempts):
            rows.append({"outcome": "failure", "at": at_raw, "run_id": f"attempt-{i}"})
    check = (finding.get("junit_check") or (finding.get("latest_evidence") or {}).get("tool"))
    if not isinstance(check, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,62}", check):
        check = None
    seen_run: set[str] = set()
    for i, row in enumerate(rows):
        outcome_raw = str(row.get("outcome") or row.get("kind") or "").lower()
        if outcome_raw in _FAIL_OUTCOMES:
            outcome = Outcome.FAILED
        elif outcome_raw in _PASS_OUTCOMES:
            outcome = Outcome.PASSED
        elif outcome_raw in {"threshold", "storage_threshold"}:
            outcome = Outcome.THRESHOLD
        elif outcome_raw in {"unknown", ""}:
            outcome = Outcome.UNKNOWN
        else:
            outcome = Outcome.OBSERVED
        at = authority.parse_instant(
            row.get("event_at") or row.get("at") or row.get("timestamp") or row.get("observed_at")
        )
        run_raw = row.get("run_id") or row.get("run_ref") or (row.get("safe_evidence") or {}).get("run_ref")
        if isinstance(run_raw, str) and run_raw.strip():
            run_id: Known[RunId] | Unknown = known(RunId(run_raw.strip()), "observed")
            if run_raw.strip() in seen_run and outcome == Outcome.FAILED:
                continue  # run_id dedupe at ingest boundary for mirrors
            if outcome == Outcome.FAILED:
                seen_run.add(run_raw.strip())
        else:
            run_id = unknown(UnknownReason.ABSENT)
        events.append(EvidenceEvent(
            evidence_id=EvidenceId(f"{locator}:ev:{i}"),
            run_id=run_id,
            observed_at=known(at, "observed") if at else unknown(UnknownReason.ABSENT),
            scope=Scope(
                project=project,
                workflow=known(str(row["workflow_id"]), "observed") if row.get("workflow_id") else unknown(),
                check=known(check, "observed") if check else unknown(),
                step=known(str(row["step_id"]), "observed") if row.get("step_id") else unknown(),
            ),
            outcome=outcome,
            source=Source.COLLECTOR,
            provenance=(Provenance(
                source=Source.COLLECTOR,
                document_revision="findings",
                record_locator=f"{locator}:ev:{i}",
                method="observed",
            ),),
        ))
    pairs: set[tuple[ProjectId, str]] = set()
    for scope in finding.get("affected_scopes") or finding.get("breadth_scopes") or []:
        if isinstance(scope, str) and scope.strip():
            pairs.add((project, scope.strip()))
        elif isinstance(scope, dict):
            harness = scope.get("harness") or scope.get("name") or scope.get("id")
            if harness:
                pairs.add((project, str(harness)))
    breadth: Known[int] | Unknown
    if pairs:
        breadth = known(len(pairs), "observed")
    elif finding.get("breadth_combos") is not None:
        try:
            breadth = known(int(finding.get("breadth_combos")), "declared")
        except (TypeError, ValueError):
            breadth = unknown(UnknownReason.INVALID)
    else:
        breadth = unknown(UnknownReason.ABSENT)
    return tuple(events), frozenset(pairs), breadth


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


_TRAIL_EVENT_NAMES = frozenset({
    "issue_failed_first", "root_cause_identified", "fix_verified",
})


def load_jobs_for_hashes(
    state_dir: Path,
    path_hashes: set[str],
) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """Read each matching hashed-job events.jsonl once.

    Returns (jobs_by_hash, trail_events_by_hash). Trail rows live in the same
    hashed job folders on Mini — never require a second independent scan.
    """
    root = Path(state_dir)
    jobs: dict[str, list[dict]] = {}
    trails: dict[str, list[dict]] = {}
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
        folded: dict[str, dict] = {}
        trail_rows: list[dict] = []
        try:
            for line in events_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                tagged = {**row, "_job_dir": name, "tracker_hash": name}
                if tagged.get("event") in _TRAIL_EVENT_NAMES:
                    trail_rows.append(tagged)
                    continue
                job_id = tagged.get("job_id")
                if not job_id:
                    continue
                # Fold start+finish like round_view._fold_jobs so model survives.
                folded[str(job_id)] = {**folded.get(str(job_id), {}), **tagged}
        except OSError:
            continue
        job_rows: list[dict] = []
        for item in folded.values():
            if item.get("event") == "start" and "finished_at" not in item:
                item = {**item, "event": "incomplete"}
            job_rows.append(item)
        jobs[name] = job_rows
        if trail_rows:
            trails[name] = trail_rows
    return jobs, trails


def _classify_coverage(stats: dict, source: str, now: datetime) -> CoverageHealth:
    item = stats.get(source) if isinstance(stats, dict) else None
    if not isinstance(item, dict):
        return CoverageHealth(source=source, status=CoverageStatus.UNKNOWN)
    missing = int(item.get("missing") or 0)
    skipped = int(item.get("skipped") or 0)
    io_errors = int(item.get("io_errors") or 0)
    last_event_at = item.get("last_event_at")
    from health import evaluate_source
    evaluated = evaluate_source(item, now=now)
    age = evaluated.get("age_seconds")
    stale_after = int(item.get("stale_after_s") or 86400)
    if item.get("status") == "deferred" or item.get("deferred"):
        status = CoverageStatus.DEFERRED
    elif missing:
        status = CoverageStatus.MISSING
    elif io_errors:
        status = CoverageStatus.IO_ERROR
    elif skipped:
        status = CoverageStatus.SKIPPED
    elif evaluated.get("reason") == "future_timestamp":
        status = CoverageStatus.UNKNOWN
    elif (item.get("read") is True and
          (item.get("on_demand") is True or item.get("status") == "healthy_idle") and
          (age is None or age > stale_after)):
        status = CoverageStatus.HEALTHY_IDLE
    elif evaluated.get("status") == "stale" or (age is not None and age > stale_after):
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
        heartbeat_at=(item.get("collector_heartbeat_at")
                      if item.get("read_in_collect") is True and status in {CoverageStatus.COLLECTED, CoverageStatus.STALE, CoverageStatus.HEALTHY_IDLE}
                      else None),
        age_seconds=age,
    )


def load_inventory(paths: SourcePaths, *, now: datetime | None = None) -> Inventory:
    """Ingest once. Capture now once per build (caller may pass it).

    Document cache is scoped to this call via ContextVar — a later independent
    build_round / load_inventory cannot read this build's bodies.
    """
    reset_read_log()
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    inv = Inventory(now=now, owner_map=authority.configured_owner_map(paths.config_path))
    state_dir = Path(paths.state_dir)
    path_hash_cache: dict[Path, str] = {}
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

        # Enumerate raw finding/evidence locators before ownership validation so
        # conservation cannot stay True when a document (and its descendants) drop.
        findings = data.get("findings") if isinstance(data.get("findings"), list) else []
        owner = authority.resolve_owner(path, data, inv.owner_map)
        if owner is None:
            rejected_docs += 1
            raw_issue_count, rejected_issue_count, finding_n = _account_rejected_descendants(
                data,
                locator=locator,
                revision_name=path.name,
                code="ownership_ambiguous",
                raw_issue_count=raw_issue_count,
                rejected_issue_count=rejected_issue_count,
                issue_disp=issue_disp,
                evidence_disp=evidence_disp,
                rejections=inv.rejections,
            )
            doc_disp.append((locator, "invalid"))
            inv.documents.append(DocumentReceipt(
                path=locator, disposition="invalid", revision=_revision_of(path, data),
                record_count=finding_n, detail="ownership_ambiguous",
            ))
            inv.rejections.append(Rejection(
                source=Source.TRACKER, revision=path.name, locator=locator,
                code="ownership_ambiguous",
            ))
            inv.coverage_complete = False
            continue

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
                # Evidence under idless findings still exists on disk — count it.
                _enumerate_raw_evidence_locators(
                    finding, loc=loc, evidence_disp=evidence_disp, disposition="rejected",
                )
                continue
            fid = str(fid)
            finding_ids.add(fid)
            valid_issue_count += 1
            issue_disp.append((loc, "accepted"))
            # path_hash once per tracker document (D2) — never once per finding
            if path not in path_hash_cache:
                path_hash_cache[path] = authority.tracker_path_hash(path)
            revision = authority.build_tracker_revision(
                path, data, project=owner, path_hash=path_hash_cache[path],
            )
            closure = _closure_for(finding, owner)
            identity = IssueIdentity(project=owner, family="tracker", key=fid)
            events: list[EvidenceEvent] = []
            # verification_evidence → typed events (positive / inconclusive)
            ve = finding.get("verification_evidence")
            if isinstance(ve, list):
                for v_i, row in enumerate(ve):
                    evidence_disp.append((f"{loc}/ve[{v_i}]", "accepted" if isinstance(row, dict) else "rejected"))
                    if not isinstance(row, dict):
                        continue
                    at = _verification_at(row)
                    outcome = _verification_outcome(row)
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
            # Mini-shaped event_timeline rows (event_at + nested safe_evidence.run_ref)
            timeline = finding.get("event_timeline")
            if isinstance(timeline, list):
                seen_run: set[str] = set()
                for t_i, row in enumerate(timeline):
                    ok = isinstance(row, dict)
                    evidence_disp.append((f"{loc}/timeline[{t_i}]", "accepted" if ok else "rejected"))
                    if not ok:
                        continue
                    at = authority.parse_instant(
                        row.get("event_at") or row.get("at") or row.get("timestamp")
                    )
                    safe = row.get("safe_evidence") if isinstance(row.get("safe_evidence"), dict) else {}
                    run_raw = safe.get("run_ref") or row.get("run_id") or row.get("run_ref")
                    outcome_raw = str(row.get("outcome") or "").lower()
                    if outcome_raw in {"pass", "passed", "success"}:
                        outcome = Outcome.PASSED
                    elif outcome_raw in {"fail", "failed", "failure"}:
                        outcome = Outcome.FAILED
                    elif outcome_raw in {"inconclusive", "pending"}:
                        outcome = Outcome.INCONCLUSIVE
                    else:
                        outcome = Outcome.UNKNOWN
                    if isinstance(run_raw, str) and run_raw.strip():
                        if run_raw.strip() in seen_run and outcome == Outcome.FAILED:
                            continue
                        if outcome == Outcome.FAILED:
                            seen_run.add(run_raw.strip())
                        run_id: Known[RunId] | Unknown = known(RunId(run_raw.strip()), "observed")
                    else:
                        run_id = unknown(UnknownReason.ABSENT)
                    events.append(EvidenceEvent(
                        evidence_id=EvidenceId(f"{fid}:tl:{t_i}"),
                        run_id=run_id,
                        observed_at=known(at, "observed") if at else unknown(UnknownReason.ABSENT),
                        scope=Scope(project=owner),
                        outcome=outcome,
                        source=Source.TRACKER,
                        provenance=(Provenance(
                            source=Source.TRACKER,
                            document_revision=revision.revision,
                            record_locator=f"{loc}/timeline[{t_i}]",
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
        if path not in path_hash_cache:
            path_hash_cache[path] = authority.tracker_path_hash(path)
        nodes.append(authority.RolloverNode(
            revision=authority.build_tracker_revision(
                path, data, project=owner, path_hash=path_hash_cache[path],
            ),
            finding_ids=frozenset(finding_ids),
            path=path,
        ))

    inv.tracker_nodes = nodes
    inv.path_hash_index = {path_hash_cache[p]: p for p in accepted_paths if p in path_hash_cache}
    jobs_by_hash, trail_by_hash = load_jobs_for_hashes(state_dir, set(inv.path_hash_index))
    inv.jobs_by_hash = jobs_by_hash
    inv.trail_events_by_hash = dict(trail_by_hash)
    # Also fold project-folder events.jsonl once into the same hash keys (single-read).
    for folder in sorted({path.parent for path in accepted_paths}):
        events_path = folder / "events.jsonl"
        if not events_path.is_file():
            continue
        # Skip if this path was already opened as a hashed job dir read
        if str(events_path.resolve()) in _READ_LOG:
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
                if isinstance(row, dict) and row.get("event") in _TRAIL_EVENT_NAMES:
                    rows.append(row)
        except OSError:
            inv.coverage_complete = False
            continue
        for path in accepted_paths:
            if path.parent == folder:
                inv.trail_events_by_hash.setdefault(path_hash_cache[path], []).extend(rows)

    # Collector findings
    findings_path = paths.findings_path
    if findings_path is None:
        from findings_path import resolve_findings_path
        findings_path = resolve_findings_path()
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
            inv.last_collection_at = authority.parse_instant(data.get("generated_at"))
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
                events, pairs, breadth = _collector_evidence(finding, project=project, locator=loc)
                for e_i, _ in enumerate(events):
                    evidence_disp.append((f"{loc}/ev[{e_i}]", "accepted"))
                impact = _collector_impact(finding)
                proof = None
                # Only explicit correlated passes are authoritative.
                # An inferred recovery or a lesson is not a pass.
                if finding.get("junit_check") or finding.get("dependency_check_verified") is True:
                    passed = [ev for ev in events if ev.outcome == Outcome.PASSED
                              and isinstance(ev.observed_at, Known)]
                    if passed:
                        ev = max(passed, key=lambda row: row.observed_at.value)
                        proof = VerifiedRecovery(ev.observed_at.value, ev.scope, ev.evidence_id)
                declaration = (Declaration.CLOSED if proof or finding.get("status") == "recovered"
                               else Declaration.OPEN)
                summary, next_step = _collector_triage(finding)
                closure = Closure.from_declaration(declaration, recovery=proof)
                if finding.get("manual_refresh_required") and declaration == Declaration.OPEN:
                    closure = replace(closure, triage_hint=TriageHint.NEEDS_RECHECK)
                    summary = ("Last observed in a foreground scan. " + summary).strip()
                    next_step = "Run a foreground scan to refresh this source."
                inv.issues.append(CanonicalIssue(
                    identity=identity,
                    aliases=frozenset(),
                    authority=unknown(UnknownReason.ABSENT),
                    workflow_state=str(finding.get("status") or "active"),
                    triage_summary=summary,
                    triage_next_step=next_step,
                    closure=closure,
                    evidence=EvidenceSet(
                        events=events,
                        first_seen=_first_seen(finding),
                        affected_pairs=pairs,
                        breadth_count=breadth,
                        complete_failure_history=bool(finding.get("failure_attempt_times_complete")),
                    ),
                    impact_category=impact,
                    provenance=(Provenance(
                        source=Source.COLLECTOR,
                        document_revision=_revision_of(findings_path, data),
                        record_locator=loc,
                        method="observed",
                    ),),
                ))

    # Persist authoritative revision once: keep only the chosen tracker row per
    # (project, issue_id). Downstream must consume issue.authority — never re-pick.
    by_project: dict[str, list[authority.RolloverNode]] = {}
    for node in nodes:
        by_project.setdefault(str(node.revision.project), []).append(node)
    collectors = [i for i in inv.issues if i.identity.family == "collector"]
    trackers = [i for i in inv.issues if i.identity.family == "tracker"]
    by_issue: dict[tuple[str, str], list] = {}
    for issue in trackers:
        by_issue.setdefault((str(issue.identity.project), issue.identity.key), []).append(issue)
    authoritative: list = []
    for (project_key, issue_id), group in sorted(by_issue.items()):
        project = group[0].identity.project
        selection = authority.select_authoritative(
            by_project.get(project_key, []),
            issue_id=issue_id,
            project=project,
        )
        inv.ambiguities.extend(selection.ambiguities)
        if selection.chosen is None:
            authoritative.append(group[0])
            continue
        # Match by path_hash (revision identity), not file stem — aliases can share 120.json.
        chosen_hash = selection.chosen.revision.path_hash
        winner = next(
            (
                issue for issue in group
                if not isinstance(issue.authority, Unknown)
                and str(issue.authority.path_hash) == chosen_hash
            ),
            None,
        )
        if winner is None:
            # Attach the selected revision onto the first candidate when ids diverge.
            winner = replace(group[0], authority=selection.chosen.revision)
        authoritative.append(winner)
    inv.issues = authoritative + collectors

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
    # Hand ownership of bodies to this Inventory; clear the ContextVar so an
    # independent build_round cannot read this build's docs (F4 / N6).
    inv.documents_by_path = dict(_doc_cache())
    _BUILD_DOC_CACHE.set(None)
    return inv


def bind_inventory_documents(inventory: Inventory):
    """Re-bind a prior inventory's document map for same-build round_view reads."""
    return _BUILD_DOC_CACHE.set(inventory.documents_by_path)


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
