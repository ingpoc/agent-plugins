"""Canonical ownership and rollover authority for Inbox ingest (PR 1).

- Exact alias registry (never filename stems / titles / list_id as owners).
- Job directories matched via BCL writer's sha256(resolved tracker path).
- Rollover graph uses content write chronology only (no mtime fallback).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .inbox_domain import (
    AmbiguityReceipt,
    Known,
    ProjectId,
    TrackerId,
    TrackerRevision,
    UNASSIGNED,
    Unknown,
    UnknownReason,
    aware_utc,
    known,
    unknown,
)

_GENERIC_SLUG_TAILS = {"app", "apps", "plugin", "plugins", "service", "services", "repo"}
_DEFAULT_CONFIG = Path.home() / ".config" / "developer-observability" / "config.json"
# Configured mapping required by design Appendix B / Mini layout
_BUILTIN_OWNER_MAP = {
    "ingpoc--like-minded-app": "likeminded",
    "like-minded-app": "likeminded",
    "likeminded": "likeminded",
}


def tracker_path_hash(list_path: str | Path) -> str:
    """Identical to BCL writer: sha256(str(Path(list_path).resolve()).encode()).hexdigest()."""
    return hashlib.sha256(str(Path(list_path).resolve()).encode("utf-8")).hexdigest()


def parse_instant(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return aware_utc(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return aware_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return None


def _slug_variants(value: str) -> set[str]:
    raw = str(value or "").strip().lower()
    if not raw:
        return set()
    tokens = [token for token in re.split(r"[^a-z0-9]+", raw) if token]
    variants = {raw, "".join(tokens)}
    trimmed = list(tokens)
    while trimmed and trimmed[-1] in _GENERIC_SLUG_TAILS:
        trimmed.pop()
        if trimmed:
            variants.add("-".join(trimmed))
            variants.add("".join(trimmed))
    return variants


def configured_owner_map(config_path: Path | None = None) -> dict[str, str]:
    """Exact alias registry: folder/repo → canonical project id.

    Explicit ``config_path`` always wins. ``OBSERVABILITY_CONFIG`` is only the
    fallback when the caller did not pass a path — otherwise a stale env from a
    prior request/test steals ownership and bands go wrong for the live build.
    """
    mapping = dict(_BUILTIN_OWNER_MAP)
    if config_path is not None:
        path = Path(config_path).expanduser()
    else:
        raw = os.environ.get("OBSERVABILITY_CONFIG")
        path = Path(raw).expanduser() if raw else _DEFAULT_CONFIG
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        payload = {}
    projects = payload.get("projects") if isinstance(payload, dict) else None
    if isinstance(projects, dict):
        for key, value in projects.items():
            if not isinstance(key, str) or not key.strip():
                continue
            canon = key.strip()
            mapping[canon] = canon
            mapping[canon.lower()] = canon
            if isinstance(value, dict):
                label = value.get("label")
                if isinstance(label, str) and label.strip():
                    mapping[label.strip()] = canon
                    mapping[label.strip().lower()] = canon
                for alias in value.get("aliases") or []:
                    if isinstance(alias, str) and alias.strip():
                        mapping[alias.strip()] = canon
                        mapping[alias.strip().lower()] = canon
                # Real Mini config indexes per-project owners (e.g. owner:samantha).
                for owner in value.get("owners") or []:
                    if isinstance(owner, str) and owner.strip():
                        mapping[owner.strip()] = canon
                        mapping[owner.strip().lower()] = canon
                        if owner.startswith("owner:") and len(owner) > 6:
                            tail = owner[6:].strip()
                            if tail:
                                mapping[tail] = canon
                                mapping[tail.lower()] = canon
    return mapping


def tracker_aliases(path: Path, data: dict) -> set[str]:
    """Ownership aliases only — filenames, free-form titles and list_id are not owners."""
    tracking = data.get("tracking") if isinstance(data.get("tracking"), dict) else {}
    aliases = {path.parent.name}
    if "--" in path.parent.name:
        aliases.add(path.parent.name.split("--", 1)[1])
    repo = tracking.get("repo")
    worktree = tracking.get("worktree")
    if not repo and isinstance(worktree, dict):
        repo = worktree.get("repo") or worktree.get("name")
    if isinstance(repo, str) and repo.strip():
        aliases.add(repo.strip())
        aliases.add(Path(repo.rstrip("/")).name)
    if isinstance(worktree, str) and worktree.strip():
        aliases.add(Path(worktree.rstrip("/")).name)
    if tracking.get("project_id"):
        aliases.add(str(tracking["project_id"]))
    if tracking.get("project"):
        aliases.add(str(tracking["project"]))
    return {alias for alias in aliases if alias}


def resolve_owner(path: Path, data: dict, owner_map: dict[str, str] | None = None) -> ProjectId | None:
    """Return canonical ProjectId or None when ownership is contradictory/unknown."""
    owner_map = owner_map if owner_map is not None else configured_owner_map()
    tracking = data.get("tracking") if isinstance(data.get("tracking"), dict) else {}
    candidates: list[str] = []
    explicit = tracking.get("project_id") or tracking.get("project")
    if isinstance(explicit, str) and explicit.strip():
        candidates.append(explicit.strip())
    for alias in tracker_aliases(path, data):
        candidates.append(alias)
        mapped = owner_map.get(alias) or owner_map.get(alias.lower())
        if mapped:
            candidates.append(mapped)
        # folder --repo form
        if "--" in alias:
            candidates.append(alias.split("--", 1)[1])
    resolved: set[str] = set()
    for cand in candidates:
        mapped = owner_map.get(cand) or owner_map.get(cand.lower())
        if mapped:
            resolved.add(mapped)
        else:
            # Prefer folder slug after -- when no map hit
            if "--" in cand:
                resolved.add(cand.split("--", 1)[1])
            elif cand:
                # Only accept if it looks like a known project slug (no free-form titles)
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", cand):
                    resolved.add(cand)
    # Contradictory explicit owners → rejection (caller emits receipt)
    explicit_mapped = []
    for key in ("project_id", "project"):
        value = tracking.get(key)
        if isinstance(value, str) and value.strip():
            explicit_mapped.append(owner_map.get(value.strip()) or owner_map.get(value.strip().lower()) or value.strip())
    if len(set(explicit_mapped)) > 1:
        return None
    if len(resolved) == 1:
        return ProjectId(next(iter(resolved)))
    if len(resolved) > 1:
        # Prefer mapped builtin / configured ids over raw folder names
        preferred = [r for r in resolved if r in owner_map.values() or r in _BUILTIN_OWNER_MAP.values()]
        if len(set(preferred)) == 1:
            return ProjectId(preferred[0])
        return None
    return None


def extract_written_at(tracking: dict) -> Known[datetime] | Unknown:
    """Content write stamp only — never file mtime or workflow.updated_at."""
    if not isinstance(tracking, dict):
        return unknown(UnknownReason.ABSENT)
    for key in ("last_written_at", "written_at"):
        at = parse_instant(tracking.get(key))
        if at is not None:
            return known(at, "declared")
    return unknown(UnknownReason.ABSENT)


def build_tracker_revision(
    path: Path,
    data: dict,
    *,
    project: ProjectId,
    owner_map: dict[str, str] | None = None,
    path_hash: str | None = None,
) -> TrackerRevision:
    tracking = data.get("tracking") if isinstance(data.get("tracking"), dict) else {}
    tracker_id = TrackerId(str(path.stem))
    written = extract_written_at(tracking)
    predecessor: Known[TrackerId] | Unknown = unknown(UnknownReason.ABSENT)
    rollover = tracking.get("rollover") if isinstance(tracking.get("rollover"), dict) else {}
    # Prefer explicit predecessor path_hash; fall back to source_pr stem for legacy.
    pred_hash = rollover.get("source_path_hash") or tracking.get("predecessor_path_hash")
    source_pr = rollover.get("source_pr")
    if pred_hash is not None and str(pred_hash).strip():
        predecessor = known(TrackerId(str(pred_hash).strip()), "declared")
    elif source_pr is not None and str(source_pr).strip():
        predecessor = known(TrackerId(str(source_pr).lstrip("#")), "declared")
    carried = tracking.get("unresolved_ids") if isinstance(tracking.get("unresolved_ids"), list) else []
    carried_ids = frozenset(str(item) for item in carried if item)
    merged = bool(tracking.get("merged"))
    revision = str(tracking.get("revision") or path.name)
    return TrackerRevision(
        project=project,
        tracker_id=tracker_id,
        written_at=written,
        predecessor=predecessor,
        carried_ids=carried_ids,
        merged=merged,
        revision=revision,
        path_hash=path_hash if path_hash is not None else tracker_path_hash(path),
    )


@dataclass
class RolloverNode:
    revision: TrackerRevision
    finding_ids: frozenset[str]
    path: Path


@dataclass
class AuthoritySelection:
    chosen: RolloverNode | None
    ambiguities: list[AmbiguityReceipt] = field(default_factory=list)
    superseded: list[str] = field(default_factory=list)


def _authority_key(node: RolloverNode) -> tuple:
    """Write chronology primary; live (non-merged) boost; stable string id last.

    Numeric PR id is never an authority tiebreak (design §3.4): missing chronology
    yields an ambiguity receipt instead of preferring a higher number.
    """
    written = node.revision.written_at
    written_ts = written.value.timestamp() if isinstance(written, Known) else 0.0
    has_write = 1 if isinstance(written, Known) else 0
    live_boost = 0 if node.revision.merged else 1
    return (has_write, written_ts, live_boost, str(node.revision.tracker_id))


def select_authoritative(
    nodes: list[RolloverNode],
    *,
    issue_id: str,
    project: ProjectId,
) -> AuthoritySelection:
    """Pick authoritative tracker for one issue id among candidates that contain it."""
    eligible = [node for node in nodes if issue_id in node.finding_ids]
    if not eligible:
        return AuthoritySelection(chosen=None)
    # Identity is path_hash — two aliases may share a stem (e.g. 120.json) without
    # collapsing into one candidate. Predecessor edges prefer path_hash, then stem.
    by_hash = {node.revision.path_hash: node for node in eligible}
    by_stem: dict[str, list[RolloverNode]] = {}
    for node in eligible:
        by_stem.setdefault(str(node.revision.tracker_id), []).append(node)
    superseded: set[str] = set()  # path_hashes
    for node in eligible:
        pred = node.revision.predecessor
        if isinstance(pred, Known):
            pred_key = str(pred.value)
            targets: list[RolloverNode] = []
            if pred_key in by_hash:
                targets = [by_hash[pred_key]]
            else:
                targets = list(by_stem.get(pred_key, []))
            for cand in targets:
                # Only supersede when the predecessor edge points at a distinct path.
                if cand.revision.path_hash != node.revision.path_hash:
                    superseded.add(cand.revision.path_hash)
    heads = [node for node in eligible if node.revision.path_hash not in superseded]
    if not heads:
        heads = list(eligible)
    dated = [node for node in heads if isinstance(node.revision.written_at, Known)]
    undated = [node for node in heads if not isinstance(node.revision.written_at, Known)]
    ambiguities: list[AmbiguityReceipt] = []
    # Competing heads with no write chronology → ambiguity (not numeric id / stem)
    if len(heads) > 1 and len(dated) == 0:
        ambiguities.append(AmbiguityReceipt(
            identity_key=issue_id,
            project=project,
            code="missing_write_chronology",
            detail="competing heads without last_written_at",
            candidates=tuple(sorted(n.revision.path_hash for n in heads)),
        ))
    elif len(heads) > 1 and len(dated) >= 1 and len(undated) >= 1:
        # Mix of dated/undated heads: chronology incomplete
        ambiguities.append(AmbiguityReceipt(
            identity_key=issue_id,
            project=project,
            code="incomplete_write_chronology",
            detail="competing heads; some lack last_written_at",
            candidates=tuple(sorted(n.revision.path_hash for n in heads)),
        ))
    # Write chronology primary — never prefer shared file stem over later written_at.
    heads_sorted = sorted(heads, key=_authority_key)
    chosen = heads_sorted[-1]
    return AuthoritySelection(
        chosen=chosen,
        ambiguities=ambiguities,
        superseded=sorted(superseded),
    )


def job_matches_tracker(
    job: dict,
    *,
    tracker_path: Path,
    tracker_project: ProjectId,
    path_hash: str,
) -> bool:
    """Join jobs via hashed tracker path; reject contradictory ownership annotations."""
    if not isinstance(job, dict):
        return False
    # Directory name for events is the path hash under BCL state
    job_dir = job.get("_job_dir") or job.get("list_key") or job.get("tracker_hash")
    if job_dir and str(job_dir) == path_hash:
        return _owners_consistent(job, tracker_project)
    # Explicit path hash field
    if job.get("path_hash") and str(job.get("path_hash")) == path_hash:
        return _owners_consistent(job, tracker_project)
    return False


def _owners_consistent(job: dict, tracker_project: ProjectId) -> bool:
    owners = []
    for key in ("project", "project_id", "owner"):
        value = job.get(key)
        if isinstance(value, str) and value.strip():
            owners.append(value.strip())
    if not owners:
        # repo is working-directory basename — not definitive ownership alone
        return True
    mapped = configured_owner_map()
    normalized = {mapped.get(o) or mapped.get(o.lower()) or o for o in owners}
    if len(normalized) > 1:
        return False
    only = next(iter(normalized))
    return only == tracker_project or only in _slug_variants(str(tracker_project))


def build_path_hash_index(tracker_paths: list[Path]) -> dict[str, Path]:
    """Map BCL job directory name → tracker path."""
    return {tracker_path_hash(path): path for path in tracker_paths}
