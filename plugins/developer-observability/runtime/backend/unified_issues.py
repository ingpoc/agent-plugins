"""Inbox production orchestration facade (PR 2–3).

Pipeline: load_inventory → global_inventory → rank_inventory → public projection.
Scoring adapters `finding_to_record` / `bcl_to_record` remain deleted.
Snapshot + compact/public DTOs live in inbox_snapshot / inbox_public (PR 3).
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from .inbox_ingest import SourcePaths, load_inventory
from .inbox_public import (
    build_snapshot_page,
    project_evidence,
    project_full_row,
    resolve_public_id,
)
from .inbox_ranking import (
    RANKING_VERSION,
    CadencePolicy,
    RankedIssue,
    golden_score_example,
    rank_inventory,
    score_priority,
)
from .inbox_reconcile import ReconciledInventory, global_inventory
from . import inbox_snapshot as snap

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


def _rank_bundle(
    *,
    state_dir: Path | str | None = None,
    findings_path: Path | str | None = None,
    config_path: Path | str | None = None,
    now: datetime | None = None,
    project: str | None = None,
) -> tuple[list[RankedIssue], ReconciledInventory, datetime]:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    paths = _default_paths(state_dir, findings_path, config_path)
    inventory = load_inventory(paths, now=now)
    reconciled = global_inventory(inventory)
    scoped = reconciled.filter_project(project)
    ranked = rank_inventory(scoped, now=now)
    return ranked, reconciled, now


def build_inbox(
    *,
    state_dir: Path | str | None = None,
    findings_path: Path | str | None = None,
    config_path: Path | str | None = None,
    now: datetime | None = None,
    project: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
    format: str = "full",
) -> dict:
    """Production Inbox entry: ingest → reconcile → rank → public projection.

    Transports pass an explicit ``limit`` (compact or full page). When ``limit``
    is omitted, return the full ranked inventory (PR 2 test / audit surface)
    plus a stable ``snapshot_id``.
    """
    ranked, reconciled, now = _rank_bundle(
        state_dir=state_dir,
        findings_path=findings_path,
        config_path=config_path,
        now=now,
        project=project,
    )
    cadence = CadencePolicy()
    if limit is None and format == "full":
        material = snap.snapshot_material(
            ranked, reconciled, now=now, cadence=cadence, project=project,
        )
        snapshot_id = snap.compute_snapshot_id(material)
        rows = [project_full_row(r, now=now, cadence=cadence) for r in ranked]
        # PR 2 rows also exposed component floats for ranking assertions.
        for row, ranked_row in zip(rows, ranked):
            row["components"] = {
                "I": ranked_row.components["I"],
                "R": ranked_row.components["R"],
                "G": ranked_row.components["G"],
                "A": ranked_row.components["A"],
                "B": ranked_row.components["B"],
                "F": ranked_row.components["F"],
            }
        return {
            "kind": "inbox_inventory",
            "format": "full",
            "schema": SCHEMA_VERSION,
            "schema_version": SCHEMA_VERSION,
            "ranking_version": RANKING_VERSION,
            "snapshot_id": snapshot_id,
            "now": now.isoformat(),
            "coverage_complete": reconciled.coverage_complete,
            "coverage": [
                {
                    "source": c.source,
                    "status": c.status.value if hasattr(c.status, "value") else c.status,
                }
                for c in reconciled.coverage
            ],
            "counts": {
                "survivors": len(reconciled.survivors),
                "scoped": len(ranked),
                "ranked": len(ranked),
                "dispositions": len(reconciled.disposition_receipts),
                "merges": len(reconciled.merge_receipts),
                "rows": len(ranked),
            },
            "disposition_counts": _count_dispositions(reconciled),
            "rows": rows,
            "golden_79": golden_score_example()["score"],
            "_ranked": ranked,
            "_reconciled": reconciled,
            "_now": now,
        }

    page = build_snapshot_page(
        ranked,
        reconciled,
        now=now,
        project=project,
        limit=int(limit if limit is not None else 40),
        cursor=cursor,
        format=format,
    )
    if format == "compact":
        structured = page["structured"]
        return {
            **structured,
            "text": page["text"],
            "bytes": page["bytes"],
            "json": page["json"],
            "golden_79": golden_score_example()["score"],
            "_ranked": ranked,
            "_reconciled": reconciled,
            "_now": now,
        }
    return {
        **page,
        # Closed wire already carries schema_version=inbox-snapshot/v1.
        "golden_79": golden_score_example()["score"],
        "disposition_counts": _count_dispositions(reconciled),
        "_ranked": ranked,
        "_reconciled": reconciled,
        "_now": now,
    }


def build_inbox_evidence(
    issue_id: str,
    *,
    state_dir: Path | str | None = None,
    findings_path: Path | str | None = None,
    config_path: Path | str | None = None,
    now: datetime | None = None,
    project: str | None = None,
    snapshot_id: str | None = None,
    limit: int = 10,
) -> dict:
    """Unified evidence lookup by exact public ID (+ optional snapshot match).

    A global listing's snapshot_id remains valid for project-scoped inspection:
    binding uses the original listing scope (``scope_project`` in material).
    """
    # Try the requested project scope first; if a snapshot_id was minted globally,
    # also accept the unscoped rebuild so inspect does not spuriously snapshot_changed.
    scopes: list[str | None] = [project]
    if project is not None:
        scopes.append(None)
    last_error = None
    clock = now
    for scope in scopes:
        ranked, reconciled, clock = _rank_bundle(
            state_dir=state_dir,
            findings_path=findings_path,
            config_path=config_path,
            now=clock,
            project=scope,
        )
        material = snap.snapshot_material(ranked, reconciled, now=clock, project=scope)
        current = snap.compute_snapshot_id(material)
        if snapshot_id is not None and str(snapshot_id) != str(current):
            last_error = "snapshot_changed"
            continue
        row = resolve_public_id(ranked, issue_id, project=project)
        if row is None and scope is None and project is not None:
            # Global snapshot: resolve within global ranked, optionally project-filtered.
            row = resolve_public_id(ranked, issue_id, project=None)
            if row is not None and str(row.issue.identity.project) != str(project):
                row = None
        if row is None:
            last_error = "issue_not_found"
            continue
        body = project_evidence(row, limit=limit)
        body["snapshot_id"] = current
        return body
    if last_error == "snapshot_changed":
        raise ValueError("snapshot_changed: inbox snapshot changed; restart evidence lookup")
    raise ValueError("issue_not_found: no inbox issue with that public id")


def _count_dispositions(reconciled: ReconciledInventory) -> dict[str, int]:
    counts: dict[str, int] = {}
    for receipt in reconciled.disposition_receipts:
        counts[receipt.disposition] = counts.get(receipt.disposition, 0) + 1
    return counts


def __getattr__(name: str):
    if name in {"finding_to_record", "bcl_to_record"}:
        raise AttributeError(
            f"{name} deleted in Inbox rebuild PR 2; use build_inbox / CanonicalIssue ranking"
        )
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
