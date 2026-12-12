"""Persist one-line close lessons across collects (DO-31). Never invents lessons."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .analyze import apply_close, close_lesson_text, gate_recovered_status, require_close_lesson

STORE_NAME = 'close-lessons.json'


def store_path(out) -> Path:
    return Path(out).expanduser() / STORE_NAME


def load(out) -> dict:
    path = store_path(out)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    lessons = data.get('lessons') if isinstance(data, dict) else None
    if not isinstance(lessons, dict):
        return {}
    cleaned = {}
    for key, row in lessons.items():
        if not isinstance(key, str) or not key:
            continue
        text = row.get('lesson') if isinstance(row, dict) else row
        try:
            cleaned[key] = require_close_lesson(text)
        except ValueError:
            continue
    return cleaned


def save(out, lessons: dict) -> Path:
    path = store_path(out)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    body = {'lessons': {key: {'lesson': value} for key, value in sorted(lessons.items())}}
    fd, tmp = tempfile.mkstemp(prefix='.close-lessons-', suffix='.json', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(body, handle, indent=2)
            handle.write('\n')
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def merge_into(findings, lessons: dict):
    """Attach stored lessons and re-gate recovered status. Does not invent text."""
    for finding in findings:
        key = finding.get('finding_key')
        blocked = finding.get('close_blocked') == 'missing_lesson'
        recent = finding.get('status') == 'active' or blocked
        if isinstance(key, str) and key in lessons:
            finding['lesson'] = lessons[key]
            if not close_lesson_text({'fix': finding.get('fix')}):
                finding['fix'] = lessons[key]
            if blocked or finding.get('status') == 'recovered':
                finding['status'] = 'recovered'
                finding.pop('close_blocked', None)
                continue
        gate_recovered_status(finding, recent=recent)
    return findings


def close(out, finding_key: str, lesson: str, *, now_iso: str | None = None):
    """Record a lesson and close the matching finding in findings.json when present."""
    text = require_close_lesson(lesson)
    lessons = load(out)
    lessons[finding_key] = text
    save(out, lessons)
    path = Path(out).expanduser() / 'findings.json'
    try:
        document = json.loads(path.read_text())
    except (OSError, ValueError):
        return {'finding_key': finding_key, 'lesson': text, 'updated_findings': False}
    rows = document.get('findings')
    if not isinstance(rows, list):
        return {'finding_key': finding_key, 'lesson': text, 'updated_findings': False}
    updated = False
    for finding in rows:
        if finding.get('finding_key') == finding_key:
            apply_close(finding, text)
            if now_iso:
                finding['closed_at'] = now_iso
            updated = True
            break
    if not updated:
        return {'finding_key': finding_key, 'lesson': text, 'updated_findings': False}
    fd, tmp = tempfile.mkstemp(prefix='.findings-', suffix='.json', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(document, handle, separators=(',', ':'))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return {'finding_key': finding_key, 'lesson': text, 'updated_findings': True, 'status': 'recovered'}
