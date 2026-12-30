"""Typed canonical Inbox records — invalid states unrepresentable.

PR 1 of the Inbox root-cause rebuild. Ranking and public DTOs arrive later;
this module owns identity, evidence, closure and rejection shapes only.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Generic, Literal, NewType, TypeVar

T = TypeVar("T")

ProjectId = NewType("ProjectId", str)
RunId = NewType("RunId", str)
EvidenceId = NewType("EvidenceId", str)
TrackerId = NewType("TrackerId", str)

UNASSIGNED = ProjectId("unassigned")


class UnknownReason(Enum):
    ABSENT = "absent"
    LEGACY = "legacy_gap"
    INCOMPLETE = "incomplete"
    AMBIGUOUS = "ambiguous"
    INVALID = "invalid"


@dataclass(frozen=True)
class Unknown:
    reason: UnknownReason = UnknownReason.ABSENT


@dataclass(frozen=True)
class Known(Generic[T]):
    value: T
    proof: Literal["declared", "observed", "derived_high"]


class Source(Enum):
    TRACKER = "tracker"
    COLLECTOR = "collector"
    JOB = "job"
    CI = "ci"


class Outcome(Enum):
    FAILED = "failed"
    PASSED = "passed"
    INCONCLUSIVE = "inconclusive"
    OBSERVED = "observed"
    THRESHOLD = "threshold"
    ADMINISTRATIVE = "administrative"
    PENDING = "pending"
    UNKNOWN = "unknown"


class Declaration(Enum):
    OPEN = "open"
    CLOSED = "declared_closed"
    PARKED = "parked"
    REJECTED = "rejected"


class TriageHint(Enum):
    """Ingest-level triage facts (ranking applies them in PR 2)."""
    ACTIVE = "active"
    NEEDS_RECHECK = "needs_recheck"
    CLOSED_VERIFICATION_MISSING = "closed_verification_missing"
    VERIFIED_RECOVERY = "verified_recovery"
    PARKED = "parked"
    REJECTED = "rejected"


class CoverageStatus(Enum):
    MISSING = "missing"
    SKIPPED = "skipped"
    IO_ERROR = "io_error"
    UNAVAILABLE = "unavailable"
    STALE = "stale"
    DELAYED = "delayed"
    DEFERRED = "deferred"
    HEALTHY_IDLE = "healthy_idle"
    COLLECTED = "collected"
    FRESH = "fresh"
    QUIET = "quiet"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class IssueIdentity:
    project: ProjectId
    family: Literal["tracker", "collector"]
    key: str

    def __post_init__(self):
        if not self.key or not str(self.key).strip():
            raise ValueError("issue_identity_requires_key")
        if not self.project:
            raise ValueError("issue_identity_requires_project")


@dataclass(frozen=True)
class Scope:
    project: ProjectId
    harness: Known[str] | Unknown = field(default_factory=Unknown)
    workflow: Known[str] | Unknown = field(default_factory=Unknown)
    check: Known[str] | Unknown = field(default_factory=Unknown)
    step: Known[str] | Unknown = field(default_factory=Unknown)


@dataclass(frozen=True)
class Provenance:
    source: Source
    document_revision: str
    record_locator: str
    method: Literal["declared", "observed", "exact_join"]


@dataclass(frozen=True)
class EvidenceEvent:
    evidence_id: EvidenceId
    run_id: Known[RunId] | Unknown
    observed_at: Known[datetime] | Unknown
    scope: Scope
    outcome: Outcome
    source: Source
    provenance: tuple[Provenance, ...] = ()


@dataclass(frozen=True)
class TrackerRevision:
    project: ProjectId
    tracker_id: TrackerId
    written_at: Known[datetime] | Unknown
    predecessor: Known[TrackerId] | Unknown
    carried_ids: frozenset[str]
    merged: bool
    revision: str
    path_hash: str  # sha256 of resolved tracker path (BCL writer)


@dataclass(frozen=True)
class VerifiedRecovery:
    passed_at: datetime
    scope: Scope
    evidence_id: EvidenceId

    def __post_init__(self):
        if self.passed_at.tzinfo is None:
            raise ValueError("verified_recovery_requires_aware_datetime")


@dataclass(frozen=True)
class Closure:
    declaration: Declaration
    rationale: Known[str] | Unknown
    recovery: VerifiedRecovery | Unknown
    triage_hint: TriageHint

    @staticmethod
    def from_declaration(
        declaration: Declaration,
        *,
        rationale: Known[str] | Unknown | None = None,
        recovery: VerifiedRecovery | Unknown | None = None,
    ) -> "Closure":
        """Build closure with ingest-level triage. No positive proof → recheck."""
        rationale = rationale if rationale is not None else Unknown(UnknownReason.ABSENT)
        recovery = recovery if recovery is not None else Unknown(UnknownReason.ABSENT)
        if declaration == Declaration.PARKED:
            hint = TriageHint.PARKED
        elif declaration == Declaration.REJECTED:
            hint = TriageHint.REJECTED
        elif declaration == Declaration.CLOSED:
            if isinstance(recovery, VerifiedRecovery):
                hint = TriageHint.VERIFIED_RECOVERY
            else:
                hint = TriageHint.CLOSED_VERIFICATION_MISSING
        else:
            hint = TriageHint.ACTIVE
        return Closure(
            declaration=declaration,
            rationale=rationale,
            recovery=recovery,
            triage_hint=hint,
        )


@dataclass(frozen=True)
class Rejection:
    source: Source
    revision: str
    locator: str
    code: str


@dataclass(frozen=True)
class EvidenceSet:
    events: tuple[EvidenceEvent, ...]
    first_seen: Known[datetime] | Unknown
    affected_pairs: frozenset[tuple[ProjectId, str]]
    breadth_count: Known[int] | Unknown
    complete_failure_history: bool


@dataclass(frozen=True)
class CanonicalIssue:
    identity: IssueIdentity
    aliases: frozenset[IssueIdentity]
    authority: TrackerRevision | Unknown
    workflow_state: str
    closure: Closure
    evidence: EvidenceSet
    impact_category: Known[str] | Unknown
    provenance: tuple[Provenance, ...]
    triage_summary: str = ""
    triage_next_step: str = ""


@dataclass(frozen=True)
class DocumentReceipt:
    path: str
    disposition: Literal[
        "accepted", "invalid", "unreadable", "policy_excluded", "sync_cache", "scratch"
    ]
    revision: str | None
    record_count: int | None  # None when unreadable → coverage_complete=false
    detail: str = ""


@dataclass(frozen=True)
class Ledger:
    """One conservation ledger; every input locator gets exactly one disposition."""
    name: str
    discovered: int = 0
    accepted: int = 0
    rejected: int = 0
    excluded: int = 0
    dispositions: tuple[tuple[str, str], ...] = ()  # (locator, disposition)

    @property
    def balanced(self) -> bool:
        return self.discovered == self.accepted + self.rejected + self.excluded


@dataclass(frozen=True)
class CoverageHealth:
    source: str
    status: CoverageStatus
    missing: int = 0
    skipped: int = 0
    io_errors: int = 0
    dropped_rows: int = 0
    last_event_at: str | None = None
    heartbeat_at: str | None = None
    age_seconds: int | None = None


@dataclass(frozen=True)
class AmbiguityReceipt:
    identity_key: str
    project: ProjectId
    code: str
    detail: str
    candidates: tuple[str, ...] = ()


def aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def known(value: T, proof: Literal["declared", "observed", "derived_high"] = "observed") -> Known[T]:
    return Known(value=value, proof=proof)


def unknown(reason: UnknownReason = UnknownReason.ABSENT) -> Unknown:
    return Unknown(reason=reason)
