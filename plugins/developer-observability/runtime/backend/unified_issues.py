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
    sort: str = "priority",
    view: str = "open",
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
    if view not in {"open", "recovered"}:
        raise ValueError("invalid_view: expected open or recovered")
    cadence = CadencePolicy()
    if limit is None and format == "full" and view == "open":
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

    if sort not in {"priority", "latest"}:
        raise ValueError("invalid_sort: expected priority or latest")
    page = build_snapshot_page(
        ranked,
        reconciled,
        now=now,
        project=project,
        limit=int(limit if limit is not None else 40),
        cursor=cursor,
        format=format,
        sort=sort,
        recovered_view=view == "recovered",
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
    """Unified evidence lookup by exact public ID (+ optional snapshot match)."""
    ranked, reconciled, now = _rank_bundle(
        state_dir=state_dir,
        findings_path=findings_path,
        config_path=config_path,
        now=now,
        project=project,
    )
    material = snap.snapshot_material(ranked, reconciled, now=now, project=project)
    current = snap.compute_snapshot_id(material)
    # Exact snapshot_id equality only — never accept an `inbox-` / prefix sibling.
    if snapshot_id is not None and str(snapshot_id) != str(current):
        if not project:
            raise ValueError("snapshot_changed: inbox snapshot changed; restart evidence lookup")
        global_ranked = rank_inventory(reconciled.survivors, now)
        global_id = snap.compute_snapshot_id(
            snap.snapshot_material(global_ranked, reconciled, now=now)
        )
        if str(snapshot_id) != str(global_id):
            raise ValueError("snapshot_changed: inbox snapshot changed; restart evidence lookup")
        current = global_id
    row = resolve_public_id(ranked, issue_id, project=project)
    recovered = row is None
    if recovered:
        row = resolve_public_id(rank_inventory(reconciled.recovered, now), issue_id, project=project)
    if row is None:
        raise ValueError("issue_not_found: no inbox issue with that public id")
    body = project_evidence(row, limit=limit)
    if recovered:
        body["state"] = "Recovered"
    body["snapshot_id"] = current
    return body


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
