"""Global reconciliation of CanonicalIssue evidence (PR 2).

Group exact source identities, resolve authority, process explicit adoption
links, union evidence by identity / run_id. Filters apply only after merge.
No component maxima, no historical reference scanner, no generated-time
freshness, no pre-merge project filtering.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Iterable

from .inbox_domain import (
    CanonicalIssue,
    Closure,
    Declaration,
    EvidenceEvent,
    EvidenceId,
    EvidenceSet,
    IssueIdentity,
    Known,
    Outcome,
    ProjectId,
    RunId,
    Source,
    TriageHint,
    UNASSIGNED,
    Unknown,
    UnknownReason,
    VerifiedRecovery,
    known,
    unknown,
)
from .inbox_ingest import Inventory


@dataclass(frozen=True)
class MergeReceipt:
    survivor_key: str
    project: ProjectId
    input_keys: tuple[str, ...]
    executions_before: int
    executions_after: int
    disposition: str
    detail: str = ""


@dataclass(frozen=True)
class DispositionReceipt:
    """Private audit of how one identity was classified after reconcile."""
    identity_key: str
    project: ProjectId
    disposition: str  # active|needs_recheck|excluded_recovery|excluded_parked|excluded_rejected|excluded_admin
    triage: str
    detail: str = ""


@dataclass
class ReconciledInventory:
    survivors: list[CanonicalIssue] = field(default_factory=list)
    merge_receipts: list[MergeReceipt] = field(default_factory=list)
    disposition_receipts: list[DispositionReceipt] = field(default_factory=list)
    ambiguities: list = field(default_factory=list)
    coverage: list = field(default_factory=list)
    coverage_complete: bool = True
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    document_ledger: object | None = None
    issue_ledger: object | None = None
    evidence_ledger: object | None = None
    owner_map: dict[str, str] = field(default_factory=dict)
    recovered: list[CanonicalIssue] = field(default_factory=list)
    last_collection_at: datetime | None = None

    def filter_project(self, project: str | None) -> list[CanonicalIssue]:
        """Owner filtering AFTER merge — identity of survivors is invariant."""
        if not project or project in {"", "all", "*"}:
            return list(self.survivors)
        want = str(project)
        return [
            issue for issue in self.survivors
            if str(issue.identity.project) == want
        ]


def _identity_key(issue: CanonicalIssue) -> str:
    return f"{issue.identity.family}:{issue.identity.project}:{issue.identity.key}"


def _run_key(ev: EvidenceEvent) -> str | None:
    if isinstance(ev.run_id, Known):
        return f"run:{ev.run_id.value}"
    return f"evidence:{ev.evidence_id}"


def union_evidence(events: Iterable[EvidenceEvent]) -> tuple[EvidenceEvent, ...]:
    """Union by evidence_id; executions by validated run_id (dedupe)."""
    by_eid: dict[str, EvidenceEvent] = {}
    by_run: dict[str, EvidenceEvent] = {}
    ordered: list[EvidenceEvent] = []
    for ev in events:
        eid = str(ev.evidence_id)
        if eid in by_eid:
            continue
        rk = _run_key(ev)
        if rk and rk.startswith("run:") and rk in by_run:
            # Same run_id — keep first (order-independent via stable sort later)
            continue
        by_eid[eid] = ev
        if rk and rk.startswith("run:"):
            by_run[rk] = ev
        ordered.append(ev)
    # Stable: sort by observed_at then evidence_id so permutation of inputs is invariant
    def sort_key(ev: EvidenceEvent):
        at = ev.observed_at.value.timestamp() if isinstance(ev.observed_at, Known) else 0.0
        return (at, str(ev.evidence_id))
    return tuple(sorted(ordered, key=sort_key))


def _adoption_targets(issue: CanonicalIssue) -> set[str]:
    """Explicit collector refs adopted by a tracker issue."""
    return {
        a.key for a in issue.aliases
        if a.family == "collector" and a.key
    }


def _positive_recovery(issue: CanonicalIssue) -> VerifiedRecovery | None:
    for ev in issue.evidence.events:
        if ev.outcome != Outcome.PASSED:
            continue
        if not isinstance(ev.observed_at, Known):
            continue
        return VerifiedRecovery(
            passed_at=ev.observed_at.value,
            scope=ev.scope,
            evidence_id=ev.evidence_id,
        )
    return None


def _later_failure(issue: CanonicalIssue, recovery: VerifiedRecovery) -> bool:
    for ev in issue.evidence.events:
        if ev.outcome != Outcome.FAILED:
            continue
        if not isinstance(ev.observed_at, Known):
            continue
        if ev.observed_at.value > recovery.passed_at and ev.scope.project == recovery.scope.project:
            return True
    return False


def classify_disposition(issue: CanonicalIssue) -> DispositionReceipt:
    hint = issue.closure.triage_hint
    key = issue.identity.key
    project = issue.identity.project
    if hint == TriageHint.PARKED:
        return DispositionReceipt(key, project, "excluded_parked", hint.value, "parked")
    if hint == TriageHint.REJECTED:
        return DispositionReceipt(key, project, "excluded_rejected", hint.value, "rejected")
    if hint == TriageHint.VERIFIED_RECOVERY:
        recovery = issue.closure.recovery
        if isinstance(recovery, VerifiedRecovery) and not _later_failure(issue, recovery):
            return DispositionReceipt(key, project, "excluded_recovery", hint.value, "verified_recovery")
        return DispositionReceipt(key, project, "active", TriageHint.ACTIVE.value, "reopened_after_recovery")
    if hint == TriageHint.CLOSED_VERIFICATION_MISSING:
        return DispositionReceipt(
            key, project, "needs_recheck", hint.value, "Closed — verification missing",
        )
    # Open declaration
    has_support = any(
        isinstance(ev.observed_at, Known) and ev.outcome in {Outcome.FAILED, Outcome.PASSED, Outcome.OBSERVED}
        for ev in issue.evidence.events
    )
    if not has_support and issue.identity.family == "tracker":
        # stale-only / no dated support → recheck
        if issue.workflow_state in {"verified_fixed", "closed", "done"}:
            return DispositionReceipt(
                key, project, "needs_recheck", TriageHint.CLOSED_VERIFICATION_MISSING.value,
                "Closed — verification missing",
            )
        return DispositionReceipt(key, project, "needs_recheck", TriageHint.NEEDS_RECHECK.value, "stale_or_unsupported")
    return DispositionReceipt(key, project, "active", TriageHint.ACTIVE.value, "open_with_evidence")


def _merge_pair(a: CanonicalIssue, b: CanonicalIssue) -> CanonicalIssue:
    """Merge b into a (a is survivor). Union evidence; keep a's identity."""
    events = union_evidence([*a.evidence.events, *b.evidence.events])
    pairs = frozenset(a.evidence.affected_pairs | b.evidence.affected_pairs)
    breadth = a.evidence.breadth_count
    if isinstance(b.evidence.breadth_count, Known):
        if isinstance(breadth, Known):
            breadth = known(max(int(breadth.value), int(b.evidence.breadth_count.value)), "observed")
        else:
            breadth = b.evidence.breadth_count
    first = a.evidence.first_seen
    if isinstance(a.evidence.first_seen, Unknown) and isinstance(b.evidence.first_seen, Known):
        first = b.evidence.first_seen
    elif isinstance(a.evidence.first_seen, Known) and isinstance(b.evidence.first_seen, Known):
        first = known(min(a.evidence.first_seen.value, b.evidence.first_seen.value), "observed")
    aliases = frozenset(set(a.aliases) | set(b.aliases) | {b.identity})
    impact = a.impact_category if isinstance(a.impact_category, Known) else b.impact_category
    # Authority: ingest already persisted the chosen revision — never re-pick /
    # numeric-fallback here. Prefer a's Known authority; only fill from b when absent.
    if not isinstance(a.authority, Unknown):
        authority = a.authority
        workflow_state = a.workflow_state
        closure = a.closure
    elif not isinstance(b.authority, Unknown):
        authority = b.authority
        workflow_state = b.workflow_state
        closure = b.closure
    else:
        authority = a.authority
        workflow_state = a.workflow_state
        closure = a.closure
    # Closure: verified recovery on the survivor wins over missing
    if closure.triage_hint == TriageHint.CLOSED_VERIFICATION_MISSING:
        if b.closure.triage_hint == TriageHint.VERIFIED_RECOVERY and authority is b.authority:
            closure = b.closure
        elif a.closure.triage_hint == TriageHint.VERIFIED_RECOVERY and authority is a.authority:
            closure = a.closure
    recovery = _positive_recovery(replace(
        a, authority=authority, workflow_state=workflow_state, closure=closure,
        evidence=EvidenceSet(
            events=events, first_seen=first, affected_pairs=pairs,
            breadth_count=breadth,
            complete_failure_history=a.evidence.complete_failure_history or b.evidence.complete_failure_history,
        ),
    ))
    if recovery and closure.declaration == Declaration.CLOSED:
        closure = Closure.from_declaration(Declaration.CLOSED, recovery=recovery)
    return CanonicalIssue(
        identity=a.identity,
        aliases=aliases,
        authority=authority,
        workflow_state=workflow_state,
        closure=closure,
        evidence=EvidenceSet(
            events=events,
            first_seen=first,
            affected_pairs=pairs,
            breadth_count=breadth,
            complete_failure_history=a.evidence.complete_failure_history or b.evidence.complete_failure_history,
        ),
        impact_category=impact,
        provenance=tuple(dict.fromkeys([*a.provenance, *b.provenance])),
        triage_summary=a.triage_summary or b.triage_summary,
        triage_next_step=a.triage_next_step or b.triage_next_step,
    )


def global_inventory(inventory: Inventory) -> ReconciledInventory:
    """Reconcile once. No request filter enters this stage."""
    issues = list(inventory.issues)
    # A reference links evidence only within its owning project; collector
    # keys from different projects may be identical.
    collectors: dict[tuple[ProjectId, str], list[CanonicalIssue]] = {}
    trackers: list[CanonicalIssue] = []
    for issue in issues:
        if issue.identity.family == "collector":
            collectors.setdefault((issue.identity.project, issue.identity.key), []).append(issue)
        else:
            trackers.append(issue)

    absorbed: set[tuple[ProjectId, str]] = set()
    survivors: list[CanonicalIssue] = []
    receipts: list[MergeReceipt] = []

    # Tracker issues adopt collectors via explicit refs
    for tracker in trackers:
        targets = _adoption_targets(tracker)
        merged = tracker
        inputs = [_identity_key(tracker)]
        before = len({_run_key(e) for e in tracker.evidence.events if _run_key(e)})
        for key in sorted(targets):
            identity = (tracker.identity.project, key)
            for col in collectors.get(identity, ()):
                absorbed.add(identity)
                inputs.append(_identity_key(col))
                merged = _merge_pair(merged, col)
        after = len({_run_key(e) for e in merged.evidence.events if _run_key(e)})
        survivors.append(merged)
        if len(inputs) > 1:
            receipts.append(MergeReceipt(
                survivor_key=tracker.identity.key,
                project=tracker.identity.project,
                input_keys=tuple(inputs),
                executions_before=before,
                executions_after=after,
                disposition="adopted_collector",
            ))

    # Remaining collectors that were not absorbed — visible survivors
    for identity, records in sorted(collectors.items()):
        if identity not in absorbed:
            survivors.extend(records)

    # Dedupe exact identity collisions (same family+project+key) via evidence union
    by_id: dict[str, CanonicalIssue] = {}
    for issue in survivors:
        ik = _identity_key(issue)
        if ik not in by_id:
            by_id[ik] = issue
            continue
        before = len(by_id[ik].evidence.events)
        by_id[ik] = _merge_pair(by_id[ik], issue)
        receipts.append(MergeReceipt(
            survivor_key=issue.identity.key,
            project=issue.identity.project,
            input_keys=(ik, ik),
            executions_before=before,
            executions_after=len(by_id[ik].evidence.events),
            disposition="duplicate_union",
        ))
    survivors = list(by_id.values())

    dispositions = [classify_disposition(issue) for issue in survivors]
    # Visible rows: active + needs_recheck (exclusions drop from Inbox list)
    visible = []
    recovered = []
    for issue, disp in zip(survivors, dispositions):
        if disp.disposition == "excluded_recovery":
            recovered.append(issue)
        if disp.disposition.startswith("excluded_"):
            continue
        if disp.detail == "reopened_after_recovery":
            issue = replace(issue, closure=replace(issue.closure, triage_hint=TriageHint.ACTIVE))
        # Annotate triage on closure when needs_recheck from classify
        if disp.disposition == "needs_recheck" and issue.closure.triage_hint == TriageHint.ACTIVE:
            issue = replace(
                issue,
                closure=replace(issue.closure, triage_hint=TriageHint.NEEDS_RECHECK),
            )
        visible.append(issue)

    # One receipt per (survivor, disposition, input set) — multi-revision
    # trackers must not multiply identical adopted_collector / duplicate_union rows.
    unique_receipts: dict[tuple, MergeReceipt] = {}
    for receipt in receipts:
        key = (
            receipt.survivor_key,
            receipt.disposition,
            frozenset(receipt.input_keys),
        )
        unique_receipts.setdefault(key, receipt)
    receipts = list(unique_receipts.values())

    return ReconciledInventory(
        survivors=visible,
        recovered=recovered,
        last_collection_at=inventory.last_collection_at,
        merge_receipts=receipts,
        disposition_receipts=dispositions,
        ambiguities=list(inventory.ambiguities),
        coverage=list(inventory.coverage),
        coverage_complete=inventory.coverage_complete,
        now=inventory.now,
        document_ledger=inventory.document_ledger,
        issue_ledger=inventory.issue_ledger,
        evidence_ledger=inventory.evidence_ledger,
        owner_map=dict(inventory.owner_map),
    )
