"""Automatic Codex usage capture from recent session files (Stop hook).

Walks ~/.codex/sessions for the newest jsonl files (same day bounds as
codex_sessions), reduces each file to official token totals without retaining
message content, and records a labeled task_usage row. Always exits 0.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
import re
import sys
import uuid

from codex_usage import record
try:
    from collector import usage_labels
except ImportError:
    import usage_labels

MAX_FILES = 10
MAX_BYTES = 8 * 1024 * 1024
DATABASE = '~/.local/share/developer-observability/task-usage.sqlite3'
_THREAD = re.compile(r'[0-9a-fA-F-]{36}')
_MODEL = re.compile(r'(?:gpt-[A-Za-z0-9._-]{1,76}|o[0-9][A-Za-z0-9._-]{0,77})')
EFFORTS = frozenset({'none', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'})


def _reduce(path):
    """Return a usage summary for one session file, or None when incomplete."""
    totals = {'input_tokens': 0, 'cached_input_tokens': 0, 'cache_write_input_tokens': 0,
              'output_tokens': 0, 'reasoning_output_tokens': 0}
    completed = failed = usage_turns = 0
    thread_id = model = effort = None
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        with path.open(encoding='utf-8') as handle:
            for line in handle:
                try:
                    item = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(item, dict) or not isinstance(item.get('payload'), dict):
                    continue
                payload = item['payload']
                kind = item.get('type')
                if kind == 'session_meta' and isinstance(payload.get('id'), str) and _THREAD.fullmatch(payload['id']):
                    thread_id = payload['id']
                elif kind == 'turn_context':
                    candidate = payload.get('model')
                    if isinstance(candidate, str) and _MODEL.fullmatch(candidate):
                        model = candidate
                    candidate = payload.get('effort')
                    if isinstance(candidate, str) and candidate in EFFORTS:
                        effort = candidate
                elif kind == 'token_usage_record':
                    usage = payload.get('turn_token_usage')
                    if not isinstance(usage, dict):
                        continue
                    values = [usage.get(k) for k in ('input_tokens', 'cached_input_tokens', 'output_tokens')]
                    if not all(type(v) is int and v >= 0 for v in values) or values[1] > values[0]:
                        continue
                    totals['input_tokens'] += values[0]
                    totals['cached_input_tokens'] += values[1]
                    totals['output_tokens'] += values[2]
                    usage_turns += 1
                elif kind == 'event_msg' and payload.get('type') == 'task_complete':
                    completed += 1
                elif kind == 'event_msg' and payload.get('type') == 'task_aborted':
                    failed += 1
    except (OSError, UnicodeError):
        return None
    if usage_turns < 1 or not thread_id:
        return None
    return {
        'completed_turns': completed or usage_turns,
        'failed_turns': failed,
        'invalid_events': 0,
        'child_spawns': 0,
        'usage': totals,
        'thread_id': thread_id,
        'model': model,
        'effort': effort,
        'acceptance': 'unknown',
        'cost': None,
        'process_exit_code': 0 if failed == 0 else 1,
        'check_status': 'not_run',
    }


def recent_files(root=None, today=None):
    root = Path(root or '~/.codex/sessions').expanduser()
    today = today or datetime.now().astimezone().date()
    files = []
    for offset in range(2):
        directory = root / (today - timedelta(days=offset)).strftime('%Y/%m/%d')
        files.extend(directory.glob('*.jsonl'))
    files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return files[:MAX_FILES]


def sync_recent(database=None, environ=None, root=None):
    environ = environ if environ is not None else os.environ
    labels = usage_labels.resolve(environ=environ, default_kind='coding')
    path = str(Path(database or DATABASE).expanduser())
    recorded = []
    for session in recent_files(root=root):
        summary = _reduce(session)
        if summary is None:
            continue
        summary = usage_labels.attach(summary, labels)
        try:
            task_id = str(uuid.UUID(summary['thread_id']))
        except (ValueError, TypeError, AttributeError):
            continue
        category = labels['kind'] if labels['kind'] in (
            'coding', 'research', 'computer_use', 'writing', 'analysis', 'other', 'unknown',
        ) else 'unknown'
        try:
            record(path, task_id, category, summary, labels=labels)
            recorded.append(task_id)
        except ValueError:
            continue
    return {'status': 'ok', 'recorded': recorded, 'labels': labels}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='developer-observability codex-hook')
    parser.add_argument('--database', default=None)
    args = parser.parse_args(argv)
    try:
        # On-demand OTLP receiver (no KeepAlive LaunchAgent). Safe if already up.
        try:
            runtime = str(Path(__file__).resolve().parents[1])
            if runtime not in sys.path:
                sys.path.insert(0, runtime)
            from ensure_codex_otel import start_receiver_if_needed
            start_receiver_if_needed()
        except Exception:
            pass
        # Install / ensure-hooks owns durable hook registration. Do not call
        # ensure_usage_hooks.ensure() on every Stop (duplication bug in 0.1.46).
        sys.stdin.read(1_000_000)
        sync_recent(database=args.database)
    except Exception:
        pass
    sys.stdout.write('{}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
