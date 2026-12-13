"""Inbox production orchestration facade (PR 2).

Pipeline: load_inventory → global_inventory → rank_inventory.
Scoring adapters `finding_to_record` / `bcl_to_record`, component maxima,
historical reference scanners, generated-time freshness and pre-merge
filtering are deleted — they are not defined here and must not be reintroduced.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from .inbox_ingest import SourcePaths, load_inventory
from .inbox_ranking import (
    CadencePolicy,
    RankedIssue,
    golden_score_example,
    rank_inventory,
    score_priority,
)
from .inbox_reconcile import ReconciledInventory, global_inventory

RANKING_VERSION = "inbox-priority-v1"
SCHEMA_VERSION = "unified-issue/v2"


def _default_paths(
    state_dir: Path | str | None = None,
    findings_path: Path | str | None = None,
    config_path: Path | str | None = None,
) -> SourcePaths:
    if state_dir is None:
        state_dir = os.environ.get(
            "BCL_STATE_DIR", str(Path.home() / ".agents/state/batched-change-list")
        )
    if findings_path is None:
        findings_path = os.environ.get("DEVOBS_FINDINGS_JSON")
        if not findings_path:
            candidate = Path.home() / ".local/share/developer-observability/collected/findings.json"
            findings_path = candidate if candidate.exists() else None
    if config_path is None:
        env = os.environ.get("OBSERVABILITY_CONFIG")
        config_path = env if env else None
    return SourcePaths(
        state_dir=Path(state_dir).expanduser(),
        findings_path=Path(findings_path).expanduser() if findings_path else None,
        config_path=Path(config_path).expanduser() if config_path else None,
    )


def build_inbox(
    *,
    state_dir: Path | str | None = None,
    findings_path: Path | str | None = None,
    config_path: Path | str | None = None,
    now: datetime | None = None,
    project: str | None = None,
) -> dict:
    """Production Inbox entry: ingest → reconcile → rank. Filter after merge."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    paths = _default_paths(state_dir, findings_path, config_path)
    inventory = load_inventory(paths, now=now)
    reconciled = global_inventory(inventory)
    scoped = reconciled.filter_project(project)
    ranked = rank_inventory(scoped, now=now)
    return {
        "schema": SCHEMA_VERSION,
        "ranking_version": RANKING_VERSION,
        "now": now.isoformat(),
        "coverage_complete": reconciled.coverage_complete,
        "coverage": [
            {"source": c.source, "status": c.status.value if hasattr(c.status, "value") else c.status}
            for c in reconciled.coverage
        ],
        "counts": {
            "survivors": len(reconciled.survivors),
            "scoped": len(scoped),
            "ranked": len(ranked),
            "dispositions": len(reconciled.disposition_receipts),
            "merges": len(reconciled.merge_receipts),
        },
        "disposition_counts": _count_dispositions(reconciled),
        "rows": [_public_row(row) for row in ranked],
        "golden_79": golden_score_example()["score"],
        # Private audit payloads stay off the public wire; tests may read reconciled directly.
        "_reconciled": reconciled,
        "_inventory": inventory,
    }


def _count_dispositions(reconciled: ReconciledInventory) -> dict[str, int]:
    counts: dict[str, int] = {}
    for receipt in reconciled.disposition_receipts:
        counts[receipt.disposition] = counts.get(receipt.disposition, 0) + 1
    return counts


def _public_row(row: RankedIssue) -> dict:
    issue = row.issue
    return {
        "id": issue.identity.key,
        "project": str(issue.identity.project),
        "family": issue.identity.family,
        "score": row.score,
        "band": row.band,
        "triage": row.triage,
        "why": row.why,
        "latest_support_at": row.latest_support_at.isoformat() if row.latest_support_at else None,
        "needs_recheck": row.needs_recheck,
        "confirmed_current_critical": row.confirmed_current_critical,
        "workflow_state": issue.workflow_state,
        "components": {
            "I": row.components["I"],
            "R": row.components["R"],
            "G": row.components["G"],
            "A": row.components["A"],
            "B": row.components["B"],
            "F": row.components["F"],
        },
    }


# Explicit tombstones: these names must not exist as scoring adapters.
def __getattr__(name: str):
    if name in {"finding_to_record", "bcl_to_record"}:
        raise AttributeError(
            f"{name} deleted in Inbox rebuild PR 2; use build_inbox / CanonicalIssue ranking"
        )
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
