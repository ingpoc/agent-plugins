"""Pure Inbox ranking over CanonicalIssue (PR 2–3).

Formula (design §3.5 / retained U:204-229 arithmetic):
  Priority = round((40I + 25R + 15G + 10A + 10B) × F)

Bands (authoritative): Critical≥25, High≥20, Medium≥15, else Low.
Derived once via band_for_score(score) and carried on the public row /
snapshot — UI must not recompute. Calibrated to the live Mini score
distribution (scores typically 6–32 when F is stale/unknown).

No request filters, no generated timestamps as freshness, no secondary source reads.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

from .inbox_domain import (
    CanonicalIssue,
    Known,
    Outcome,
    TriageHint,
    Unknown,
)

# v2: score is the PRIMARY sort key; needs_recheck preference applies only on
# exact score ties (never as a pre-score tier). Band remains f(score).
RANKING_VERSION = "inbox-priority-v2"

# Resolved eligibility for ranking (after reconcile dispositions):
# - actionable: disposition ``active`` — open with dated evidence; needs_recheck=False
# - needs_recheck: closed_verification_missing / needs_recheck triage — still listed
# - resolved/excluded: verified_recovery (no reopen), parked, rejected, admin —
#   dropped before rank_inventory; never appear in the ranked page
ACTIONABLE_DISPOSITION = "active"
NEEDS_RECHECK_DISPOSITION = "needs_recheck"
RESOLVED_EXCLUDED_DISPOSITIONS = frozenset({
    "excluded_recovery",
    "excluded_parked",
    "excluded_rejected",
    "excluded_admin",
})


def is_actionable_ranked(row: "RankedIssue") -> bool:
    """Visible row that is open/active (not a needs_recheck verification debt)."""
    return not bool(row.needs_recheck)


def is_needs_recheck_ranked(row: "RankedIssue") -> bool:
    return bool(row.needs_recheck)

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

DELAYED_AFTER = timedelta(hours=6)
STALE_AFTER = timedelta(hours=24)

# Band cutoffs — derived once from integer score (band = f(score) only).
# Critical≥25 / High≥20 / Medium≥15: calibrated to live Mini (n=584, scores
# 6–32, median 13; F mostly stale/unknown). Critical≈top 1%, High≈next ~2%,
# Medium≈next ~12%. Golden score 79 is Critical.
BAND_CRITICAL = 25
BAND_HIGH = 20
BAND_MEDIUM = 15

_FAIL = frozenset({Outcome.FAILED})
_PASS = frozenset({Outcome.PASSED})


@dataclass(frozen=True)
class CadencePolicy:
    delayed_after: timedelta = DELAYED_AFTER
    stale_after: timedelta = STALE_AFTER


@dataclass(frozen=True)
class RankedIssue:
    issue: CanonicalIssue
    score: int
    band: str
    raw: float
    components: dict
    triage: str
    latest_support_at: datetime | None
    why: str
    ranking_version: str = RANKING_VERSION
    confirmed_current_critical: bool = False
    needs_recheck: bool = False


def impact_I(issue: CanonicalIssue) -> tuple[float, str]:
    category = ""
    if isinstance(issue.impact_category, Known):
        category = str(issue.impact_category.value).strip().lower()
    explicit = {
        "critical_workflow_failure": (I_CRITICAL_WORKFLOW, "critical_workflow_failure"),
        "critical_workflow": (I_CRITICAL_WORKFLOW, "critical_workflow_failure"),
        "release_blocker": (I_RELEASE_BLOCKER, "release_blocker"),
        "functional_failure": (I_FUNCTIONAL, "functional_failure"),
        "measurable_degradation": (I_DEGRADATION, "measurable_degradation"),
        "inconvenience": (I_INCONVENIENCE, "inconvenience"),
        "unknown_impact": (I_UNKNOWN, "unknown_impact"),
        "unknown": (I_UNKNOWN, "unknown_impact"),
    }
    if category in explicit:
        return explicit[category]
    # Corroborated operational failure from evidence
    failed = any(ev.outcome in _FAIL for ev in issue.evidence.events)
    if failed and "critical" in category:
        return I_CRITICAL_WORKFLOW, "critical_workflow_failure"
    if failed:
        return I_FUNCTIONAL, "functional_failure"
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


def freshness_F(
    latest_support_at: datetime | None,
    now: datetime,
    cadence: CadencePolicy,
) -> tuple[float, str]:
    """Only dated EvidenceEvent.observed_at supplies freshness — never generated time."""
    if latest_support_at is None:
        return F_UNKNOWN, "unknown"
    age = now - latest_support_at
    if age <= cadence.delayed_after:
        return F_CURRENT, "current"
    if age <= cadence.stale_after:
        return F_DELAYED, "delayed"
    return F_STALE, "stale"


def band_for_score(score: int) -> str:
    """Single derivation of severity band from integer priority score."""
    score = int(score)
    if score >= BAND_CRITICAL:
        return "Critical"
    if score >= BAND_HIGH:
        return "High"
    if score >= BAND_MEDIUM:
        return "Medium"
    return "Low"


def score_priority(*, I, R, G, A, B, F, i_label: str | None = None) -> dict:
    raw = (40 * I + 25 * R + 15 * G + 10 * A + 10 * B) * F
    score = int(round(raw))
    band = band_for_score(score)
    return {
        "score": score,
        "band": band,
        "raw": raw,
        "components": {
            "I": I, "R": R, "G": G, "A": A, "B": B, "F": F,
            "weights": {"I": 40, "R": 25, "G": 15, "A": 10, "B": 10},
            "labels": {"I": i_label},
        },
        "ranking_version": RANKING_VERSION,
        "why": (
            f"I={I:.2f} R={R:.2f} G={G:.2f} A={A:.2f} B={B:.2f} F={F:.2f} "
            f"→ round((40I+25R+15G+10A+10B)×F)={score} ({band})"
        ),
    }


def golden_score_example() -> dict:
    """I=.8 R=log2(8)/4=.75 G=1 A=10/30 B=1 F=1 → 79."""
    return score_priority(
        I=I_RELEASE_BLOCKER,
        R=recurrence_R(7)[0],
        G=1.0,
        A=age_A(10)[0],
        B=breadth_B(4)[0],
        F=F_CURRENT,
        i_label="release_blocker",
    )


def _failed_run_ids(issue: CanonicalIssue, now: datetime) -> set[str] | None:
    """Distinct known run_id with FAILED in the last 30 days. Unknown history → None."""
    window = now - timedelta(days=30)
    ids: set[str] = set()
    saw_dated_fail = False
    incomplete = False
    for ev in issue.evidence.events:
        if ev.outcome not in _FAIL:
            continue
        if isinstance(ev.observed_at, Unknown):
            incomplete = True
            continue
        at = ev.observed_at.value
        if at < window or at > now:
            continue
        saw_dated_fail = True
        if isinstance(ev.run_id, Known):
            ids.add(str(ev.run_id.value))
        else:
            incomplete = True
    if not saw_dated_fail and not ids:
        if incomplete or not issue.evidence.complete_failure_history:
            return None
        return set()
    return ids


def _is_regression(issue: CanonicalIssue) -> bool | None:
    """Dated verified pass followed strictly later by failed execution with compatible scope."""
    passes = []
    fails = []
    for ev in issue.evidence.events:
        if not isinstance(ev.observed_at, Known):
            continue
        if ev.outcome in _PASS:
            passes.append(ev)
        elif ev.outcome in _FAIL:
            fails.append(ev)
    if not passes or not fails:
        return False if (passes or fails) else None
    for p in passes:
        for f in fails:
            if f.observed_at.value > p.observed_at.value:
                # Require equal project; harness/workflow compatibility when both known
                if f.scope.project != p.scope.project:
                    continue
                return True
    return False


def _latest_support(issue: CanonicalIssue) -> datetime | None:
    latest = None
    for ev in issue.evidence.events:
        if not isinstance(ev.observed_at, Known):
            continue
        # Administrative / threshold alone cannot supply freshness
        if ev.outcome in {Outcome.ADMINISTRATIVE, Outcome.THRESHOLD}:
            continue
        at = ev.observed_at.value
        if latest is None or at > latest:
            latest = at
    return latest


def _first_unresolved_days(issue: CanonicalIssue, now: datetime) -> float | None:
    first = issue.evidence.first_seen
    if isinstance(first, Known):
        return max(0.0, (now - first.value).total_seconds() / 86400.0)
    dated = [ev.observed_at.value for ev in issue.evidence.events if isinstance(ev.observed_at, Known)]
    if not dated:
        return None
    return max(0.0, (now - min(dated)).total_seconds() / 86400.0)


def _breadth(issue: CanonicalIssue) -> int | None:
    if issue.evidence.affected_pairs:
        return len(issue.evidence.affected_pairs)
    if isinstance(issue.evidence.breadth_count, Known):
        return int(issue.evidence.breadth_count.value)
    return None


def rank_issue(
    issue: CanonicalIssue,
    now: datetime,
    cadence: CadencePolicy | None = None,
) -> RankedIssue:
    cadence = cadence or CadencePolicy()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    I, i_label = impact_I(issue)
    failed_ids = _failed_run_ids(issue, now)
    R, _ = recurrence_R(None if failed_ids is None else len(failed_ids))
    G, _ = regression_G(_is_regression(issue))
    A, _ = age_A(_first_unresolved_days(issue, now))
    B, _ = breadth_B(_breadth(issue))
    latest = _latest_support(issue)
    F, _ = freshness_F(latest, now, cadence)
    scored = score_priority(I=I, R=R, G=G, A=A, B=B, F=F, i_label=i_label)
    hint = issue.closure.triage_hint
    needs_recheck = hint in {
        TriageHint.NEEDS_RECHECK,
        TriageHint.CLOSED_VERIFICATION_MISSING,
    }
    confirmed = (
        I >= I_CRITICAL_WORKFLOW
        and F >= F_CURRENT
        and any(ev.outcome in _FAIL for ev in issue.evidence.events)
    )
    triage = hint.value
    return RankedIssue(
        issue=issue,
        score=scored["score"],
        band=scored["band"],
        raw=scored["raw"],
        components=scored["components"],
        triage=triage,
        latest_support_at=latest,
        why=scored["why"],
        confirmed_current_critical=confirmed,
        needs_recheck=needs_recheck,
    )


def rank_inventory(
    issues: Iterable[CanonicalIssue],
    now: datetime,
    cadence: CadencePolicy | None = None,
) -> list[RankedIssue]:
    """Rank survivors into a total order for hero + pages.

    Tie-break chain (documented, deterministic):
      1. ``-score`` — PRIMARY. Band = ``band_for_score(score)``; UI never re-ranks.
      2. needs_recheck preferred (0 before 1) — ONLY when scores are equal.
      3. confirmed_current_critical preferred (0 before 1) — exact ties only.
      4. ``-latest_support_at`` (newer first; missing → 0.0).
      5. ``project:key`` lexicographic — stable final key.

    Pre-v2 bug: keys (2)/(3) sat *before* score, so every needs_recheck row
    outranked Critical actives (live Mini hero = Low/Medium recheck).
    """
    ranked = [rank_issue(issue, now, cadence) for issue in issues]

    def key(row: RankedIssue):
        support = row.latest_support_at.timestamp() if row.latest_support_at else 0.0
        return (
            -row.score,
            0 if row.needs_recheck else 1,
            0 if row.confirmed_current_critical else 1,
            -support,
            f"{row.issue.identity.project}:{row.issue.identity.key}",
        )
    return sorted(ranked, key=key)
