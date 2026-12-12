"""Task labels on every usage row: kind, project, backlog id.

Labels are derived from explicit arguments, then environment, then cwd/BCL
hints. Missing values become the string unknown so writers never omit the
fields. Callers must pass the returned dict through to storage.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

UNKNOWN = "unknown"
KINDS = frozenset({
    "coding", "research", "computer_use", "writing", "analysis",
    "other", "unknown", "routine", "job", "review", "collect",
})
_BACKLOG = re.compile(r"^(?:[A-Z]{1,8}-\d{1,6}|BCL-\d{1,6}|DO-\d{1,6}|[A-Za-z0-9._-]{1,64})$")
_PROJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,79}$")
_ENV_KIND = ("OBSERVABILITY_TASK_KIND", "DEVELOPER_OBSERVABILITY_TASK_KIND")
_ENV_PROJECT = ("OBSERVABILITY_PROJECT", "DEVELOPER_OBSERVABILITY_PROJECT")
_ENV_BACKLOG = ("OBSERVABILITY_BACKLOG_ID", "DEVELOPER_OBSERVABILITY_BACKLOG_ID",
                "BCL_FINDING_ID", "BCL_ISSUE_ID")


def _clean_kind(value):
    if not isinstance(value, str):
        return None
    text = value.strip().lower().replace("-", "_").replace(" ", "_")
    return text if text in KINDS else None


def _clean_project(value):
    if not isinstance(value, str):
        return None
    text = value.strip().strip("/")
    if not text or len(text) > 80:
        return None
    return text if _PROJECT.fullmatch(text) else None


def _clean_backlog(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text and _BACKLOG.fullmatch(text) else None


def _env_first(names, cleaner, environ):
    for name in names:
        cleaned = cleaner(environ.get(name))
        if cleaned:
            return cleaned
    return None


def _project_from_cwd(cwd):
    if not cwd:
        return None
    try:
        path = Path(cwd).expanduser().resolve()
    except (OSError, RuntimeError):
        return None
    parts = path.parts
    for name in ("apps", "worktrees", "code", "Documents"):
        if name in parts:
            index = parts.index(name)
            if index + 1 < len(parts):
                return _clean_project(parts[index + 1])
    return _clean_project(path.name)


def _backlog_from_cwd(cwd):
    if not cwd:
        return None
    try:
        path = Path(cwd).expanduser().resolve()
    except (OSError, RuntimeError):
        return None
    for part in reversed(path.parts):
        match = re.search(r"\b((?:DO|BCL|APP|ACU)-\d{1,6})\b", part, re.I)
        if match:
            prefix, _, number = match.group(1).partition("-")
            return _clean_backlog(f"{prefix.upper()}-{number}")
        if re.match(r"^(?:DO|BCL|APP|ACU)-\d{1,6}$", part, re.I):
            prefix, _, number = part.partition("-")
            return _clean_backlog(f"{prefix.upper()}-{number}")
    return None


def resolve(kind=None, project=None, backlog_id=None, environ=None, cwd=None, default_kind=None):
    """Return {kind, project, backlog_id} with unknown for any unresolved field."""
    environ = environ if environ is not None else os.environ
    cwd = cwd if cwd is not None else (environ.get("GROK_WORKSPACE_ROOT")
                                       or environ.get("CLAUDE_PROJECT_DIR")
                                       or environ.get("PWD")
                                       or os.getcwd())
    resolved_kind = (_clean_kind(kind)
                     or _env_first(_ENV_KIND, _clean_kind, environ)
                     or _clean_kind(default_kind)
                     or UNKNOWN)
    resolved_project = (_clean_project(project)
                        or _env_first(_ENV_PROJECT, _clean_project, environ)
                        or _project_from_cwd(cwd)
                        or UNKNOWN)
    resolved_backlog = (_clean_backlog(backlog_id)
                        or _env_first(_ENV_BACKLOG, _clean_backlog, environ)
                        or _backlog_from_cwd(cwd)
                        or UNKNOWN)
    return {
        "kind": resolved_kind,
        "project": resolved_project,
        "backlog_id": resolved_backlog,
    }


def complete(labels):
    """True when every label field is present and not unknown."""
    if not isinstance(labels, dict):
        return False
    return all(
        isinstance(labels.get(key), str) and labels.get(key) not in ("", UNKNOWN)
        for key in ("kind", "project", "backlog_id")
    )


def attach(payload, labels):
    """Copy payload and set the three label fields (overwriting prior values)."""
    row = dict(payload)
    row["kind"] = labels["kind"]
    row["project"] = labels["project"]
    row["backlog_id"] = labels["backlog_id"]
    return row
