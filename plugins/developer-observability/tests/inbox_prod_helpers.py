"""Shared production-path helpers for Inbox rebuild tests (seeded from WIP)."""
from __future__ import annotations

import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]


def write_tracker(
    root: Path,
    project: str,
    name: str,
    *,
    findings: list,
    written: str | None = None,
    list_id: str | None = None,
    extra_tracking: dict | None = None,
    mtime: float | None = None,
) -> Path:
    folder = root / project
    folder.mkdir(parents=True, exist_ok=True)
    tracking = {
        "list_id": list_id or name,
        "project": project.split("--")[-1] if project.startswith("ingpoc--") else project,
        "plan": {
            "groups": [{
                "id": "g1",
                "status": "open",
                "finding_ids": [f["id"] for f in findings if isinstance(f, dict) and f.get("id")],
            }],
        },
    }
    if written:
        tracking["last_written_at"] = written
    if extra_tracking:
        tracking.update(extra_tracking)
    path = folder / f"{name}.json"
    path.write_text(json.dumps({
        "title": f"{project} {name}",
        "tracking": tracking,
        "findings": findings,
    }))
    events = folder / "events.jsonl"
    if not events.exists():
        events.write_text("")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def write_findings(root: Path, findings: list, *, generated_at: str | None = None,
                   coverage_gaps: list | None = None,
                   coverage_details: dict | None = None,
                   collector_stats: dict | None = None,
                   name: str = "findings.json") -> Path:
    path = root / name
    doc = {
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "findings": findings,
        "coverage_gaps": coverage_gaps or [],
    }
    if coverage_details is not None:
        doc["coverage_details"] = coverage_details
    if collector_stats is not None:
        doc["collector_stats"] = collector_stats
    path.write_text(json.dumps(doc))
    return path


@contextmanager
def production_state(findings: list | None = None, trackers: Iterable[dict] | None = None,
                     findings_extra: dict | None = None):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for spec in trackers or ():
            write_tracker(
                root,
                spec["project"],
                spec["name"],
                findings=spec["findings"],
                written=spec.get("written"),
                list_id=spec.get("list_id"),
                extra_tracking=spec.get("extra_tracking"),
                mtime=spec.get("mtime"),
            )
        extra = findings_extra or {}
        findings_path = write_findings(
            root, findings or [],
            coverage_gaps=extra.get("coverage_gaps"),
            coverage_details=extra.get("coverage_details"),
            collector_stats=extra.get("collector_stats"),
        )
        previous = {k: os.environ.get(k) for k in ("BCL_STATE_DIR", "DEVOBS_STATE_DIR", "DEVOBS_FINDINGS_JSON")}
        os.environ["BCL_STATE_DIR"] = str(root)
        os.environ["DEVOBS_STATE_DIR"] = str(root)
        os.environ["DEVOBS_FINDINGS_JSON"] = str(findings_path)
        try:
            yield root, findings_path
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
