"""Allowlist redaction for Inbox corpus fixtures (one boundary)."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

# Allowlisted keys whose string values may pass through (non-secret structural fields)
_ALLOW_KEYS = frozenset({
    "id", "status", "state", "outcome", "verdict", "kind", "event", "phase",
    "round", "exit_code", "finding_ids", "ids", "group_id", "job_id", "schema_version",
    "source", "family", "triage_hint", "declaration", "coverage", "missing", "skipped",
    "io_errors", "dropped_rows", "stale_after_s", "read", "read_in_collect",
    "failure_attempt_times_complete", "event_timeline_truncated", "merged",
    "list_id", "project", "project_id", "repo", "tracking", "findings", "plan",
    "groups", "rollover", "source_pr", "unresolved_ids", "verification_evidence",
    "verification_history", "verification_run", "checks", "last_written_at", "written_at",
    "created_at", "first_seen", "at", "timestamp", "finished_at", "started_at",
    "collector_stats", "coverage_details", "coverage_gaps", "generated_at",
    "finding_key", "headline", "title", "impact_category", "carried_from",
    "main_sha", "pull_requests", "number", "commit_sha", "url", "body",
})

_SECRET = re.compile(
    r"(?i)\b(sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{8,}|Bearer\s+\S+|"
    r"/Users/[^/\s\"']+|/home/[^/\s\"']+|~\/[^\s\"']+|"
    r"private-text[-_]\S+|SENTINEL_SECRET_PATH_\S*|SENTINEL_[A-Za-z0-9_]*)"
)


def opaque_id(value: str, *, prefix: str = "fx") -> str:
    digest = hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{digest}"


def redact_value(key: str, value: Any) -> Any:
    """Strict structural allowlist: non-allowlisted strings with secrets/markers become opaque."""
    if isinstance(value, dict):
        return {k: redact_value(k, v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(key, item) for item in value]
    if isinstance(value, str):
        # Non-allowlisted strings never retain arbitrary content (F6 sibling).
        if key not in _ALLOW_KEYS:
            if (
                value.startswith(("/", "~"))
                or _SECRET.search(value)
                or "private-text" in value.lower()
                or "SENTINEL_" in value
                or len(value) > 24
            ):
                return opaque_id(value, prefix="txt")
            # Short non-allowlisted tokens still go opaque — no free-form retention.
            return opaque_id(value, prefix="txt") if value.strip() else value
        if _SECRET.search(value):
            return _SECRET.sub(lambda m: opaque_id(m.group(0), prefix="sec"), value)
        if "private-text" in value.lower() or "SENTINEL_" in value:
            return opaque_id(value, prefix="txt")
        return value
    return value


def redact_document(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: redact_value(k, v) for k, v in data.items()}
    if isinstance(data, list):
        return [redact_document(item) for item in data]
    return data


def assert_no_secrets(data: Any, *, path: str = "$") -> None:
    blob = json.dumps(data)
    if "/Users/" in blob or "/home/" in blob or "sk-" in blob.lower():
        raise AssertionError(f"secret_or_home_path_in_fixture:{path}")
    if re.search(r"Bearer\s+\S+", blob, flags=re.I):
        raise AssertionError(f"bearer_token_in_fixture:{path}")
    if re.search(r"(?i)private-text[-_]|SENTINEL_SECRET_PATH_|SENTINEL_", blob):
        raise AssertionError(f"private_text_marker_in_fixture:{path}")


def write_redacted(path: Path, data: Any) -> None:
    redacted = redact_document(data)
    assert_no_secrets(redacted, path=str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(redacted, indent=2, sort_keys=True) + "\n")
