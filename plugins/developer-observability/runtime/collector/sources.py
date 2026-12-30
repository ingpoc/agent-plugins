"""Source adapters. Each yields normalized events; nothing here stores raw lines, audio or transcripts."""
from __future__ import annotations

from contextlib import contextmanager
import errno
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from datetime import datetime, timezone
import xml.etree.ElementTree as ET

from .scrub import DENY_KEYS, TEXT_KINDS, scrub, scrub_detail
from . import ci_evidence

# Real step durations, in priority order. `step_ms` is a gap since the previous row, so it only
# counts for successful rows that are not an end, close, failure or idle phase (see END_PHASE).
DURATION_KEYS = ('speech_to_playback_ms', 'latency_ms', 'duration_ms', 'took_ms', 'backend_ms')
END_PHASE = re.compile(r'(close|closed|exit|done|error|fail|gave_up|updated|reconnect|stop|idle|expired)')
ERROR_STATUS = {'fail', 'failed', 'error', 'err'}
# Kinds that re-display errors already logged elsewhere (the island HUD): counted as mirrors, not failures.
MIRROR_KINDS = {'island_error_raw'}
# Row metadata: never part of a tool call's argument fingerprint.
ARG_META = {'ts', 'time', 'timestamp', 'kind', 'event', 'type', 'name', 'session_id', 'session', 'tool', 'phase',
            'step', 'stage', 'status', 'ok', 'source', 'call_id', 'response_id', 'item_id', 'delegation_id', 'id',
            'elapsed_ms', 'step_ms', 'provider', 'version', 'purpose', 'schema'}
# Environment conditions, not code failures: their own category.
CAUSES = (('no input device', 'no_input_device'),)
# Test fixtures: canned replies answered within a few ms, and explicit self-test sessions.
CANNED_REPLIES = {'RIGHT', 'WRONG'}
INSTANT_MS = 2
TEST_PURPOSES = {'self_test', 'test', 'fixture'}
SKIP_DIRS = {'.git', 'node_modules', '.build', '__pycache__', '.venv'}
_ISO = re.compile(r'^\[?(\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:?\d\d)?)')
_LOG_ERROR = re.compile(r'(?i)\b(error|exception|traceback|fatal|failed|failure)\b')
# Test-runner pass marks: the line reports a passing test, whatever its name or assertion text says.
# node/mocha/vitest/swift-testing tick, TAP `ok N`, jest `PASS`, go `--- PASS:`, pytest `PASSED`,
# unittest `... ok` and XCTest `Test Case ... passed`.
_PASS_LINE = re.compile(r'^\s*(?:[\u2714\u2713\u221a]\s|ok\s+\d+\b|PASS\s|--- PASS:|Test Case \'.+\' passed\b'
                        r'|\S+::\S+\s+PASSED\b|.+\s\.\.\.\s+ok\s*$)')
_PYTEST_PROGRESS = re.compile(r'^(.+?::.+?)\s+(?:FAILED|ERROR)(?:\s+\[[^\]]+\])?$')
_PYTEST_FAILURE = re.compile(r'^(?:FAILED|ERROR)\s+(.+?::.+?)(?:\s+-\s+(.*))?$')
_PYTEST_SUMMARY = re.compile(r'^\d+\s+(?:failed|passed|errors?|skipped|xfailed|xpassed|deselected)\b.*$', re.I)
_PHASE = re.compile(r'\bphase=(\S+)')
_WORD = re.compile(r'\b([a-z_]+):')
_NAMED_MS = re.compile(r'\b(\w+?)_ms=(\d+(?:\.\d+)?)')
_PLAIN_MS = re.compile(r'(\d+(?:\.\d+)?)\s?ms\b')
_CHECK_FAILED = re.compile(r'^failed: test (.+?) \(exit (\d+)\)')
_XCTEST = re.compile(r'error: -\[([\w.]+) (\w+)\] : (.*)')
_CHECK_TEST = re.compile(r'^test (.+?) \(([\d.]+)s, exit (\d+)\)')
GIT_EXPECTED_PATHS = ('docs/triage/',)
_TASK_REF = re.compile(r'[A-Za-z0-9_.:/-]{1,128}\Z')
_CHECK_ID = re.compile(r'(?i)^(?:run_id|check_id)=([A-Za-z0-9_.:-]{1,128})$')
_TASK_FIELDS = {
    'request': ('request', 'task_request'), 'typed_text': ('typed_text',), 'error_message': ('error_message',),
    'typed_text_redacted_reason': ('typed_text_redacted_reason',),
    'typed_text_length': ('typed_text_length', 'typed_text_chars'),
    'query_terms': ('query_terms', 'ledger_query_terms'),
    'invalid_query_terms': ('invalid_query_terms',), 'selected_id': ('selected_id', 'ledger_selected_id'),
    'action': ('action',), 'target': ('target',), 'expected_target': ('expected_target', 'expected'),
    'found_target': ('found_target', 'found'), 'url': ('url',), 'lease': ('lease',),
    'cancel': ('cancel',), 'cancel_ack': ('cancel_ack',), 'cancel_state': ('cancel_state',),
    'target_run_ref': ('target_run_ref',), 'queued_action': ('queued_action',),
    'queued_action_suppressed': ('queued_action_suppressed',),
    'expected_outcome': ('expected_outcome', 'outcome_expected'),
    'hint': ('hint',), 'verified': ('verified',), 'completion': ('completion',),
    'match_count': ('match_count',), 'near_miss_count': ('near_miss_count',),
    'matching_targets': ('matching_targets',), 'near_miss_targets': ('near_miss_targets',),
    'app': ('app',), 'window': ('window',),
}
_NESTED_TASK_KEYS = {'app', 'window', 'name', 'title', 'role', 'id', 'status', 'state', 'active',
                     'released', 'requested', 'acknowledged', 'suppressed', 'started', 'count', 'url',
                     'target', 'expected', 'found', 'match_count', 'near_miss_count'}


def _task_value(value, limit=1024):
    if isinstance(value, str):
        return scrub(value, limit, preserve_emails=True) or ''
    if value is None or type(value) in (bool, int, float):
        return value
    if isinstance(value, (list, tuple)):
        return [_task_value(item, 240) for item in value[:20]
                if isinstance(item, (str, bool, int, float, dict, list, tuple))]
    if isinstance(value, dict):
        return {key: (_run_ref(item) if key.endswith('_run_ref') and isinstance(item, str)
                      else _task_value(item, 240)) for key, item in list(value.items())[:20]
                if isinstance(key, str) and (key in _NESTED_TASK_KEYS or key.endswith('_run_ref'))
                and isinstance(item, (str, bool, int, float, list, tuple, dict, type(None)))}
    return None


def _task_id(value):
    return value if isinstance(value, str) and _TASK_REF.fullmatch(value) else None


def _test_step_ref(value):
    if step_ref := _task_id(value):
        return step_ref
    return f'test-{hashlib.sha256(value.encode()).hexdigest()[:24]}' if isinstance(value, str) and value else None


def _run_ref(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9a-fA-F]{24}', value):
        return value.lower()
    return hashlib.sha256(value.encode()).hexdigest()[:24] if isinstance(value, str) and 0 < len(value) <= 512 else None


def _task_fields(obj):
    fields = {}
    for output, keys in _TASK_FIELDS.items():
        key = next((key for key in keys if key in obj), None)
        if key is None:
            continue
        value = _task_value(obj[key], 4096 if output in ('request', 'typed_text', 'url') else 1024)
        if value is not None:
            fields[output] = value
    if fields.get('typed_text_redacted_reason') and isinstance(fields.get('typed_text_length'), int):
        fields['typed_text'] = f"redacted ({fields['typed_text_redacted_reason']}, {fields['typed_text_length']} chars)"
    arguments = obj.get('arguments')
    if isinstance(arguments, dict):
        allowed = {key for keys in _TASK_FIELDS.values() for key in keys}
        fields['arguments'] = {key: (_run_ref(value) if key.endswith('_run_ref') and isinstance(value, str)
                                     else _task_value(value)) for key, value in list(arguments.items())[:20]
                               if (key in allowed or isinstance(key, str) and key.endswith('_run_ref'))
                               and _task_value(value) is not None}
    for key, value in obj.items():
        if isinstance(key, str) and key.endswith('_run_ref') and isinstance(value, str):
            fields[key] = _run_ref(value)
    if 'error_type' in obj and isinstance(obj['error_type'], str):
        fields['error_type'] = scrub(obj['error_type'], 120)
    return fields


_HOME = str(Path.home())


def ref(path, line) -> str:
    text = str(path)
    if text.startswith(_HOME):
        text = '~' + text[len(_HOME):]
    return f'{text}:{line}'


def iso(ts):
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def parse_ts(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e12 else float(value)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _first_str(obj, keys):
    for key in keys:
        if isinstance(obj.get(key), str) and obj[key]:
            return obj[key]
    return None


def _stat(stats, source):
    return stats.setdefault(source, {'events': 0, 'errors': 0, 'durations': 0, 'skipped': 0,
                                     'last_event_at': None, 'read': False, 'missing': False})


def _event(stats, *, project, source, kind, step, error, ts, duration_ms, message, where, session=None,
           metric=None, condition=None, mirror=False, test=False, version=None, alias=False, turn=None,
           args=None, layout=None, session_attribution=None, version_attribution=None, ledger_operation=None,
           ledger_error_category=None, ledger_result_status=None, ledger_decision_count=None, ledger_scope_kind=None, ledger_rule_supplied=None,
           task_outcome=None, task_check_id=None, task_evidence_class=None, task_tools=None, check_scope=None,
           call_ref=None, response_ref=None, run_ref=None, error_details=None, ledger_result_detail=None,
           outcome=None, ledger_detail_truncated=None, input_availability=None, input_device=None,
           input_rate=None, input_recovery=None, input_selection=None, mirror_ref=None, build=None,
           ledger_rule=None, ledger_selected_count=None, ledger_selected_id=None, ledger_supersedes=None,
           ledger_decision_id=None, ledger_revision=None, step_ref=None, retry_of_step_ref=None,
           retry_of_run_ref=None, mirror_of=None, caused_by=None, task_data=None, error_type=None,
           exception_type=None, classification=None, input_tokens=None, output_tokens=None, total_tokens=None):
    item = _stat(stats, source)
    item['events'] += 1
    item['errors'] += bool(error)
    item['durations'] += duration_ms is not None
    item['mirrors'] = item.get('mirrors', 0) + bool(mirror)
    item['test_events'] = item.get('test_events', 0) + bool(test)
    if ts is not None and (item['last_event_at'] is None or iso(ts) > item['last_event_at']):
        item['last_event_at'] = iso(ts)
    event = {'project': project, 'source': source, 'kind': kind, 'step': step, 'error': bool(error),
             'ts': ts, 'duration_ms': duration_ms, 'metric': metric, 'message': message, 'ref': where,
             'session': session, 'condition': condition, 'mirror': bool(mirror), 'test': bool(test),
             'version': version, 'alias': bool(alias),
             'session_attribution': session_attribution, 'version_attribution': version_attribution,
             'outcome': outcome}
    optional = {'turn': turn, 'args': args, 'layout': layout,
                'ledger_operation': ledger_operation, 'ledger_error_category': ledger_error_category,
                'ledger_result_status': ledger_result_status, 'ledger_decision_count': ledger_decision_count,
                'ledger_scope_kind': ledger_scope_kind, 'ledger_rule_supplied': ledger_rule_supplied,
                'task_outcome': task_outcome, 'task_check_id': task_check_id,
                'task_evidence_class': task_evidence_class, 'task_tools': task_tools, 'check_scope': check_scope,
                'call_ref': call_ref, 'response_ref': response_ref, 'run_ref': run_ref,
                'error_type': error_type, 'exception_type': exception_type, 'classification': classification,
                'input_tokens': input_tokens, 'output_tokens': output_tokens,
                'total_tokens': total_tokens,
                'error_details': error_details, 'ledger_result_detail': ledger_result_detail,
                'ledger_detail_truncated': ledger_detail_truncated, 'input_availability': input_availability,
                'input_device': input_device, 'input_rate': input_rate, 'input_recovery': input_recovery,
                'input_selection': input_selection, 'mirror_ref': mirror_ref, 'build': build,
                'ledger_rule': ledger_rule, 'ledger_selected_count': ledger_selected_count,
                'ledger_selected_id': ledger_selected_id, 'ledger_supersedes': ledger_supersedes,
                'ledger_decision_id': ledger_decision_id, 'ledger_revision': ledger_revision,
                'step_ref': step_ref, 'retry_of_step_ref': retry_of_step_ref,
                'retry_of_run_ref': retry_of_run_ref, 'mirror_of': mirror_of}
    for key, value in optional.items():
        if value is not None:
            event[key] = value
    if caused_by:
        event['caused_by'] = caused_by
    if task_data:
        event['task_data'] = task_data
    return event


def _normalize(value):
    """Case- and whitespace-insensitive call arguments; structure is preserved."""
    if isinstance(value, str):
        return ' '.join(value.split()).lower()
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items()}
    return value


def _args_fingerprint(obj):
    """A short, stable hash of the call's arguments; row metadata and denied keys never count."""
    payload = {key: value for key, value in obj.items() if key not in ARG_META and key not in DENY_KEYS}
    if not payload:
        return None
    normalized = _normalize(payload)
    return hashlib.sha256(json.dumps(normalized, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _coord(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _rect(value):
    if not isinstance(value, dict):
        return None
    x, y, w, h = (_coord(value.get(key)) for key in ('x', 'y', 'w', 'h'))
    if None in (x, y, w, h):
        return None
    return {'id': str(value.get('id', '')), 'x': x, 'y': y, 'w': w, 'h': h}


def _layout(obj):
    """Island HUD geometry (schema 1); None means the row cannot be trusted and is a parse failure."""
    raw_screen, raw_island, raw_overlays = obj.get('screen'), obj.get('island'), obj.get('overlays')
    screen, island = _rect(raw_screen), _rect(raw_island)
    if screen is None or island is None or not isinstance(raw_overlays, list):
        return None
    island['visible'] = bool(raw_island.get('visible'))
    overlays = []
    for raw in raw_overlays:
        rect = _rect(raw)
        if rect is None or not isinstance(raw.get('kind'), str):
            return None
        rect['kind'] = raw['kind'][:40]
        rect['visible'] = bool(raw.get('visible'))
        rect['expected_inside_island'] = bool(raw.get('expected_inside_island'))
        overlays.append(rect)
    trigger = obj.get('trigger') if isinstance(obj.get('trigger'), str) else ''
    result = {'trigger': trigger[:20], 'screen': screen, 'island': island, 'overlays': overlays}
    transition = obj.get('transition_id')
    if isinstance(transition, str) and re.fullmatch(r'[0-9a-fA-F-]{36}', transition):
        result['transition_ref'] = hashlib.sha256(transition.encode()).hexdigest()[:24]
        if obj.get('transition_phase') in ('start', 'change', 'settled'):
            result['transition_phase'] = obj['transition_phase']
        if isinstance(obj.get('transition_trigger'), str):
            result['transition_trigger'] = scrub(obj['transition_trigger'])[:40]
    return result


@contextmanager
def _open_regular(path):
    """Never wait for a writer on a FIFO, including after a concurrent rotation."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, 'not a regular file', str(path))
        with os.fdopen(fd, 'rb', closefd=False) as handle:
            yield handle, info
    finally:
        os.close(fd)


def _lines(path, max_bytes):
    path = Path(path)
    with _open_regular(path) as (handle, info):
        if path.suffix == '.gz':
            # Rotated Samantha logs have a bounded uncompressed size.
            with gzip.GzipFile(fileobj=handle, mode='rb') as zipped:
                for number, raw in enumerate(zipped, 1):
                    yield number, raw.decode('utf-8', errors='replace')
            return
        if info.st_size > max_bytes:
            handle.seek(info.st_size - max_bytes)
            handle.readline()
        for number, raw in enumerate(handle, 1):
            yield number, raw.decode('utf-8', errors='replace')


def _cause(*texts):
    for text in texts:
        low = str(text or '').lower()
        for needle, cause in CAUSES:
            if needle in low:
                return cause
    return None


def _jsonl_rows(path, max_bytes, stats, source):
    for number, line in _lines(path, max_bytes):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            obj = None
        if not isinstance(obj, dict):
            stats[source]['skipped'] += 1
            continue
        yield number, obj


def _session_flags_update(info, obj):
    session = obj.get('session_id') or obj.get('session')
    if not isinstance(session, str) or not session:
        return
    entry = info.setdefault(session, {'versions': set(), 'purpose_test': False,
                                      'canned': False, 'instant': False})
    if isinstance(obj.get('version'), str) and obj['version']:
        entry['versions'].add(obj['version'][:40])
    if obj.get('purpose') in TEST_PURPOSES:
        entry['purpose_test'] = True
    # Replies are compared against two canned words only; their text is never stored.
    if obj.get('kind') == 'assistant_reply' and obj.get('text') in CANNED_REPLIES:
        entry['canned'] = True
    step = _number(obj.get('step_ms'))
    if obj.get('phase') == 'response_done' and step is not None and step <= INSTANT_MS:
        entry['instant'] = True


def _sessions(path, max_bytes):
    """Collect flags only from explicitly identified sessions; conflicting versions stay unknown."""
    info = {}
    for _line, obj in _jsonl_rows(path, max_bytes, {None: {'skipped': 0}}, None):
        _session_flags_update(info, obj)
    return info


def _apply_session_flags(event, info, stats, source):
    flags = info.get(event.get('session'), {})
    if event.get('version_attribution') != 'event':
        versions = flags.get('versions', set())
        if len(versions) == 1:
            event['version'] = next(iter(versions))
            event['version_attribution'] = 'session_inferred'
    test = bool(flags.get('purpose_test') or (flags.get('canned') and flags.get('instant')))
    if test and not event.get('test'):
        event['test'] = True
        item = stats.get(source)
        if item is not None:
            item['test_events'] = item.get('test_events', 0) + 1


def iter_jsonl(path, project, source, stats, max_bytes=64_000_000):
    _stat(stats, source)
    produced, info = [], {}
    # Display source names can share a basename, but recovery cannot cross files.
    file_identity = str(Path(path).resolve())
    for number, obj in _jsonl_rows(path, max_bytes, stats, source):
        _session_flags_update(info, obj)
        own = obj.get('session_id') or obj.get('session')
        current = own if isinstance(own, str) and own else None
        direct_version = obj.get('version')
        if isinstance(direct_version, str) and direct_version:
            version, version_attribution = direct_version[:40], 'event'
        else:
            version, version_attribution = None, 'unknown'
        test = False
        error_details = scrub_detail(obj.get('error_details'))
        ledger_result_detail = scrub_detail(obj.get('ledger_result_detail'))
        obj = {key: value for key, value in obj.items() if key not in DENY_KEYS}
        kind = _first_str(obj, ('kind', 'event', 'type', 'name')) or 'event'
        step = 'task_outcome' if kind == 'task_outcome' else (_first_str(obj, ('phase', 'tool', 'step', 'stage')) or '')
        status = str(obj.get('status', '')).lower()
        err = obj.get('error')
        error = (status in ERROR_STATUS or 'error' in kind or 'fail' in kind or bool(isinstance(err, (str, dict)) and err)
                 or bool(obj.get('error_type'))
                 or obj.get('ok') is False)
        if kind == 'tool_error' and str(obj.get('error_type', '')).startswith('needs_confirm'):
            kind, error = 'tool_needs_confirmation', False
        mirror = kind in MIRROR_KINDS
        error = error and not mirror
        text = err.get('message') if isinstance(err, dict) else None
        error_type = obj.get('error_type')
        if not isinstance(error_type, str) and isinstance(err, dict):
            error_type = _first_str(err, ('type', 'name'))
        error_type = scrub(error_type, 120) if isinstance(error_type, str) else None
        exception_type = (scrub(obj.get('exception_type'), 120) or None
                          if isinstance(obj.get('exception_type'), str) else None)
        classification = (scrub(obj.get('classification'), 80) or None
                          if isinstance(obj.get('classification'), str) else None)
        token_counts = {key: obj[key] for key in ('input_tokens', 'output_tokens', 'total_tokens')
                        if type(obj.get(key)) is int and 0 <= obj[key] <= 2**53 - 1}
        raw_message = text if isinstance(text, str) else _first_str(obj, ('error', 'error_message', 'detail', 'message', 'reason', 'msg'))
        cause = obj.get('cause') if isinstance(obj.get('cause'), str) else _cause(obj.get('detail'), obj.get('error'))
        condition = cause if cause and (error or status == 'skip') else None
        metric = next((key for key in DURATION_KEYS if _number(obj.get(key)) is not None), None)
        duration = obj[metric] if metric else None
        if duration is None and _number(obj.get('duration_s')) is not None:
            duration, metric = obj['duration_s'] * 1000, 'duration_s'
        if (duration is None and _number(obj.get('step_ms')) is not None and not error and status in ('ok', '')
                and not END_PHASE.search(step or kind)):
            duration, metric = obj['step_ms'], 'step_ms'
        ts = next((parse_ts(obj[key]) for key in ('ts', 'time', 'timestamp') if key in obj), None)
        message = '' if kind in TEXT_KINDS else scrub(raw_message)
        if condition:
            message, error = f'cause: {condition}', True
        turn_id = obj.get('turn_id')
        turn = str(turn_id)[:40] if ((isinstance(turn_id, int) and not isinstance(turn_id, bool))
                                    or (isinstance(turn_id, str) and turn_id)) else None
        args = _args_fingerprint(obj) if kind == 'tool_start' or kind.endswith('_call') else None
        layout = None
        if kind == 'island_layout':
            layout = _layout(obj)
            if layout is None:
                stats[source]['skipped'] += 1
                continue
            if status:
                layout['hud_status'] = status[:40]
            # Island HUD status (idle/listening/error/...) is presentation, not a collector failure.
            error = False
            condition = None
        operation = obj.get('ledger_operation') if step == 'ledger_task' or 'ledger' in kind.lower() else None
        operation = operation if operation in ('lookup', 'capture', 'recall', 'preference', 'unknown') else None
        scope_kind = obj.get('ledger_scope_kind') if step == 'ledger_task' else None
        scope_kind = scope_kind if scope_kind in ('missing', 'fleet', 'browser', 'tool', 'project', 'invalid') else None
        rule_supplied = obj.get('ledger_rule_supplied') if step == 'ledger_task' else None
        rule_supplied = rule_supplied if type(rule_supplied) is bool else None
        category = obj.get('ledger_error_category') if step == 'ledger_task' else None
        category = category if category in ('invalid_argument', 'invalid_query_terms', 'unavailable', 'outcome_unknown', 'other') else None
        ledger_status = obj.get('ledger_result_status') if step == 'ledger_task' or 'ledger' in kind.lower() else None
        ledger_status = ledger_status[:32] if isinstance(ledger_status, str) else None
        decision_count = obj.get('ledger_decision_count') if step == 'ledger_task' or 'ledger' in kind.lower() else None
        decision_count = decision_count if type(decision_count) is int and 0 <= decision_count <= 3 else None
        task_outcome = obj.get('outcome') if kind == 'task_outcome' else None
        task_outcome = {'success': 'success', 'failure': 'failure', 'cancelled': 'cancelled',
                        'unknown': 'unknown'}.get(task_outcome, task_outcome if task_outcome in
                                                   ('verified_success', 'verified_incomplete', 'unverified') else None)
        task_check_id = obj.get('check_id') if kind == 'task_outcome' else None
        task_check_id = task_check_id[:48] if isinstance(task_check_id, str) and re.fullmatch(r'[a-z][a-z0-9]*(?:_[a-z0-9]+)*', task_check_id) else None
        check_scope = obj.get('check_scope') if (kind == 'dependency_check' and step == 'api_test_dependencies'
                                                 and status in ('ok', 'failed') and current) else None
        check_scope = (hashlib.sha256((file_identity + '\0' + check_scope).encode()).hexdigest()
                       if isinstance(check_scope, str) and re.fullmatch(r'[a-f0-9]{64}', check_scope) else None)
        task_evidence_class = obj.get('evidence_class') if kind == 'task_outcome' else None
        task_evidence_class = task_evidence_class if task_evidence_class in ('app_readback', 'browser_inventory', 'local_login', 'combined', 'tool_reported') else None
        task_tools = obj.get('tools') if kind == 'task_outcome' else None
        task_tools = sorted({tool for tool in task_tools if isinstance(tool, str) and tool in ('cua_act', 'comet_act', 'system_volume')})[:3] if isinstance(task_tools, list) else None
        def opaque_id(key):
            value = obj.get(key)
            return hashlib.sha256(value.encode()).hexdigest()[:24] if isinstance(value, str) and 0 < len(value) <= 128 else None
        # Installed build identity recorded on the row by the producer (OBS-06); version-only rows
        # keep it unknown rather than guessing from the session.
        build = obj.get('build')
        build = build[:40] if isinstance(build, str) and re.fullmatch(r'[A-Za-z0-9_.+\-]{1,40}', build) else None
        ledger_rule = obj.get('ledger_rule')
        ledger_rule = ledger_rule[:64] if isinstance(ledger_rule, str) and re.fullmatch(r'[a-z0-9_]{1,64}', ledger_rule) else None
        selected_count = obj.get('ledger_selected_count')
        selected_count = selected_count if type(selected_count) is int and 0 <= selected_count <= 3 else None
        supersedes = obj.get('supersedes') if isinstance(obj.get('supersedes'), str) else None
        refs = obj.get('caused_by')
        caused_by = [_task_id(value) for value in refs] if isinstance(refs, list) else []
        caused_by = [value for value in caused_by if value]
        produced.append(_event(stats, project=project, source=source, kind=kind, step=step, error=error, ts=ts,
                     duration_ms=duration, metric=metric, message=message, where=ref(path, number), session=current,
                     condition=condition, mirror=mirror, test=test, version=version, turn=turn,
                     args=args, layout=layout, session_attribution='event' if current else 'unknown',
                     version_attribution=version_attribution, ledger_operation=operation,
                     ledger_scope_kind=scope_kind, ledger_rule_supplied=rule_supplied,
                     ledger_error_category=category, ledger_result_status=ledger_status,
                     ledger_decision_count=decision_count, task_outcome=task_outcome,
                     task_check_id=task_check_id, task_evidence_class=task_evidence_class,
                     check_scope=check_scope,
                     task_tools=task_tools, error_details=error_details or None,
                     ledger_result_detail=ledger_result_detail or None,
                     ledger_detail_truncated=obj.get('ledger_detail_truncated') if type(obj.get('ledger_detail_truncated')) is bool else None,
                     input_availability=obj.get('input_availability') if obj.get('input_availability') in ('available','unavailable','unknown') else None,
                     input_device=scrub(obj.get('input_device'))[:120] if isinstance(obj.get('input_device'), str) else None,
                     input_rate=obj.get('input_rate') if type(obj.get('input_rate')) in (int,float) and 0 < obj['input_rate'] <= 768000 else None,
                     input_recovery=obj.get('input_recovery') if obj.get('input_recovery') in ('recovered','not_observed','unknown') else None,
                     input_selection=obj.get('input_selection') if obj.get('input_selection') == 'system_default_snapshot' else None,
                     call_ref=opaque_id('call_id'), response_ref=opaque_id('response_id'), run_ref=_run_ref(obj.get('run_id')),
                     error_type=error_type, exception_type=exception_type, classification=classification,
                     input_tokens=token_counts.get('input_tokens'),
                     output_tokens=token_counts.get('output_tokens'), total_tokens=token_counts.get('total_tokens'),
                     mirror_ref=opaque_id('mirror_id'), build=build,
                     ledger_rule=ledger_rule, ledger_selected_count=selected_count,
                     ledger_selected_id=opaque_id('ledger_selected_id'), ledger_supersedes=opaque_id('supersedes')
                     if 'supersedes' in obj else opaque_id('ledger_supersedes'),
                     ledger_decision_id=opaque_id('ledger_decision_id') or opaque_id('decision_id'),
                     ledger_revision=obj.get('revision') if type(obj.get('revision')) is int and 0 <= obj['revision'] <= 100000 else None,
                     step_ref=_task_id(obj.get('step_ref')) or opaque_id('call_id'),
                     retry_of_step_ref=_task_id(obj.get('retry_of_step_ref')),
                     retry_of_run_ref=_run_ref(obj.get('retry_of_run_ref')),
                     mirror_of=_task_id(obj.get('mirror_of')), caused_by=caused_by,
                     task_data=_task_fields(obj),
                     outcome='failure' if error else ('success' if obj.get('ok') is True or status == 'ok' else 'unknown')))
    realtime_errors = [event for event in produced if event['kind'] == 'realtime_error'
                       and event.get('exception_type') and event.get('session') and event.get('ts') is not None]
    for event in produced:
        if event['kind'] != 'startup' or event['step'] != 'realtime_ws_error' or not event.get('session') or event.get('ts') is None:
            continue
        nearby = [error for error in realtime_errors if error['session'] == event['session']
                  and abs(error['ts'] - event['ts']) <= 1.0]
        if nearby:
            error = min(nearby, key=lambda candidate: abs(candidate['ts'] - event['ts']))
            for field in ('exception_type', 'classification'):
                if not event.get(field) and error.get(field):
                    event[field] = error[field]
    for event in produced:
        _apply_session_flags(event, info, stats, source)
        yield event


_SESSION = re.compile(r'\bsession_id=(\w+)')
_ERROR_TEXT = (re.compile(r"'message': '([^']*)'"), re.compile(r'\berror=(.+)$'), re.compile(r'(?i)\berror: (.+)$'))


def _known_phases(path, max_bytes):
    phases = set()
    for _line, text in _lines(path, max_bytes):
        if 'phase=' in text and (match := _PHASE.search(text)) and len(match.group(1)) >= 6:
            phases.add(match.group(1).lower())
    return sorted(phases, key=len, reverse=True)


def _prose_phase(line, phases):
    """'mic preflight failed: …' names the mic_preflight phase in words; return that phase, longest first."""
    words = '_' + re.sub(r'[^a-z0-9]+', '_', line.lower()) + '_'
    return next((phase for phase in phases if f'_{phase}_' in words), None)


def _pytest_test_name(node_id):
    path, *parts = node_id.split('::')
    if path.endswith('.py'):
        path = path[:-3]
    return '.'.join((path.removeprefix('./').replace('/', '.'), *parts))


def iter_textlog(path, project, source, stats, max_bytes=64_000_000):
    _stat(stats, source)
    phases = _known_phases(path, max_bytes)
    pytest_cases = {}
    # Lines without their own timestamp or session inherit the previous one (else the file's mtime).
    last_ts, session, run_id = None, None, None
    mtime = Path(path).stat().st_mtime
    for number, line in _lines(path, max_bytes):
        line = line.rstrip('\r\n')
        match = _ISO.match(line)
        stamp = parse_ts(match.group(1)) if match else None
        last_ts = stamp if stamp is not None else last_ts
        ts = last_ts if last_ts is not None else mtime
        if marker := _CHECK_ID.fullmatch(line):
            run_id = marker.group(1)
            continue
        if _PYTEST_SUMMARY.fullmatch(line.strip(' =')):
            continue
        if test := _PYTEST_FAILURE.fullmatch(line):
            node_id = test.group(1)
            name = _pytest_test_name(node_id)
            case = (name, _run_ref(run_id))
            if case not in pytest_cases or pytest_cases[case][2] is None:
                pytest_cases[case] = (number, ts, scrub(test.group(2) or f'pytest reported failed test {node_id}'), node_id)
            continue
        if test := _PYTEST_PROGRESS.fullmatch(line):
            node_id = test.group(1)
            name = _pytest_test_name(node_id)
            pytest_cases.setdefault((name, _run_ref(run_id)), (number, ts, None, node_id))
            continue
        body = line[match.end():].lstrip(' ]\t') if match else line
        error = bool(_LOG_ERROR.search(line)) and 'status=ok' not in line and not _PASS_LINE.match(body)
        own = _SESSION.search(line)
        if own:
            session = own.group(1)
        phase = _PHASE.search(line)
        word = _WORD.search(line)
        named = None if phase or not error else _prose_phase(line, phases)
        step = phase.group(1) if phase else named or (word.group(1) if word else 'log')
        duration = metric = None
        for name, value in _NAMED_MS.findall(line):
            if name == 'elapsed' or (name == 'step' and (error or END_PHASE.search(step))):
                continue
            duration, metric = float(value), f'{name}_ms'
            break
        if duration is None and not _NAMED_MS.search(line):
            plain = _PLAIN_MS.search(line)
            duration, metric = (float(plain.group(1)), 'ms') if plain else (None, None)
        if not error and duration is None:
            continue
        text = next((m.group(1) for pattern in _ERROR_TEXT if (m := pattern.search(line))), line) if error else ''
        cause = _cause(line) if error else None
        message = f'cause: {cause}' if cause else scrub(text)
        yield _event(stats, project=project, source=source, kind='log_error' if error else 'log', step=step,
                     error=error, ts=ts, duration_ms=duration, metric=metric, message=message, where=ref(path, number),
                     session=session, condition=cause, alias=named is not None,
                     session_attribution='event' if own else ('previous_line_inferred' if session else 'unknown'),
                     version_attribution='unknown',
                     mirror_ref=hashlib.sha256(m.group(1).encode()).hexdigest()[:24] if (m := re.search(r'\bmirror_id=([0-9a-f]{32})\b', line)) else None)
    for (name, run_ref), (number, ts, message, node_id) in pytest_cases.items():
        event = _event(stats, project=project, source=source, kind='test', step=name, error=True,
                       ts=ts, duration_ms=None, message=message or f'pytest reported failed test {node_id}; failure summary missing',
                       where=ref(path, number), run_ref=run_ref, outcome='failure')
        event['pytest_test_id'] = name
        yield event


def iter_junit(path, project, source, stats):
    _stat(stats, source)
    try:
        with _open_regular(path) as (handle, _):
            root = ET.parse(handle).getroot()
    except ET.ParseError:
        stats[source]['skipped'] += 1
        return
    ts = Path(path).stat().st_mtime
    suite_end = {}

    def record_suite_end(node, inherited=None):
        if node.tag == 'testsuite':
            started = parse_ts(node.get('timestamp'))
            try:
                duration = float(node.get('time'))
            except (TypeError, ValueError):
                duration = None
            if started is not None and duration is not None and duration >= 0:
                inherited = started + duration
        if node.tag == 'testcase':
            suite_end[id(node)] = inherited
        else:
            for child in node:
                record_suite_end(child, inherited)

    record_suite_end(root)
    run_id = root.get('run_id') or root.get('check_id') or next(
        (prop.get('value') for prop in root.iter('property') if prop.get('name') in ('run_id', 'check_id')), None)
    for case in root.iter('testcase'):
        bad = case.find('failure')
        if bad is None:
            bad = case.find('error')
        try:
            duration = float(case.get('time')) * 1000 if case.get('time') else None
        except ValueError:
            duration = None
        message = scrub((bad.get('message') or bad.text or '') if bad is not None else '')
        error_type = bad.get('type') if bad is not None else None
        case_name = f"{case.get('classname', '')}.{case.get('name', '')}".strip('.')
        event = _event(stats, project=project, source=source, kind='test',
                       step=case_name, error=bad is not None, ts=ts,
                       duration_ms=duration, metric='test_ms', message=message, where=ref(path, 0),
                       run_ref=_run_ref(run_id), step_ref=_test_step_ref(case.get('step_ref') or case.get('id') or case_name),
                       task_data={'error_type': scrub(error_type, 120)} if error_type else {},
                       outcome=('failure' if bad is not None else
                                'skipped' if case.find('skipped') is not None else 'success'))
        event['junit'] = True
        event['run_end_at'] = suite_end.get(id(case))
        yield event


def iter_checklog(run_dir, project, source, stats):
    _stat(stats, source)
    log = Path(run_dir) / 'check.log'
    if not log.is_file():
        stats[source]['skipped'] += 1
        stats[source]['missing'] = True
        return
    log_info = log.stat()
    ts = log_info.st_mtime
    summary_path = Path(run_dir) / 'summary.json'
    summary_info = None
    try:
        with _open_regular(summary_path) as (handle, summary_info):
            contents = handle.read(65537)
            summary = json.loads(contents) if len(contents) <= 65536 else None
    except (OSError, ValueError, TypeError):
        summary = None
    identity = ci_evidence.identity(summary, project, source)
    # Parse once, retaining only bounded event records, not raw log lines.
    rows, assertions, failed_phases, phase_counts = [], {}, set(), {}
    phase_outcomes, detail_markers = {}, {}
    python_details, python_detail_counts = {}, {}
    python_prior_exits, python_final_exits = {}, {}
    python_detail_ends, python_awaiting_terminal, python_post_detail_bad = {}, set(), set()
    python_current, python_lines, python_bad = None, [], False

    def finish_python_detail():
        nonlocal python_current, python_lines, python_bad
        if python_current is not None:
            python_details[python_current] = (None if python_bad else
                                              ci_evidence.python_assertion(python_current, python_lines))
            if python_lines:
                python_detail_ends[python_current] = python_lines[-1][0]
            python_awaiting_terminal.add(python_current)
        python_current, python_lines, python_bad = None, [], False

    malformed_phase_status = False
    overflowed_assertions = set()
    phase = None
    in_detail = False
    conflict = log_info.st_size > 64_000_000
    for number, raw in _lines(log, 64_000_000):
        if len(rows) + len(assertions) + len(phase_outcomes) >= 10_000:
            conflict = True
            stats[source]['skipped'] += 1
            break
        line = raw.strip()
        if python_current is not None:
            boundary = (line == 'failed-detail:' or line.startswith(('--- test ', 'failed: test ',
                        'check: ran ', '$ ', 'exit ', 'integration: ', 'check ok', 'test ')))
            if boundary:
                finish_python_detail()
            elif re.fullmatch(r'(pr|head|attempt|run_id|check_id)=(.*)', line, re.I):
                # Preserve existing conflicting run marker checks, but a
                # purported unittest block with such a marker is not exact.
                python_bad = True
            else:
                if len(python_lines) >= 40 or len(raw) > 4096:
                    python_bad = True
                elif not python_bad:
                    python_lines.append((number, raw))
                continue
        if in_detail and re.match(r'^(?:FAIL:|ERROR:|FAILED\b)', line):
            # An unexpected failure outside a finished exact block cannot be
            # silently hidden by subsequently mirroring its phase summary.
            python_post_detail_bad.update(python_awaiting_terminal)
        if marker := re.fullmatch(r'(pr|head|attempt|run_id|check_id)=(.*)', line, re.I):
            key, value = marker[1].lower(), marker[2]
            if identity and key != 'check_id':
                expected = summary.get('attempt' if key == 'run_id' else key)
                conflict |= (value.lower() != str(expected).lower() if key == 'head' else value != str(expected))
            continue
        if line == 'failed-detail:':
            in_detail, phase = True, None
            continue
        if line.startswith(('check: ran ', '$ ', 'exit ', 'integration: ', 'check ok')):
            phase = None
            continue
        if detail := re.fullmatch(r'--- test (.+?) ---', line):
            phase = detail[1] if in_detail else None
            if phase is not None:
                phase_outcomes.setdefault(phase, set()).add('failure')
                detail_markers.setdefault(phase, number)
                if ci_evidence.python_phase(phase):
                    python_detail_counts[phase] = python_detail_counts.get(phase, 0) + 1
                    python_current = phase
            continue
        if line.startswith('failed: test '):
            phase = None
            for match in re.finditer(r'(?:^failed: |, )test (.+?) \(exit (\d+)\)', line):
                label = match[1]
                # "failed ... exit 0" is itself a contradictory receipt.
                malformed_phase_status |= (not re.fullmatch(r'[1-9][0-9]{0,2}', match[2]) or
                                           int(match[2]) > 255)
                phase_outcomes.setdefault(label, set()).add('failure')
                failed_phases.add(label)
                if ci_evidence.python_phase(label):
                    python_final_exits.setdefault(label, []).append((match[2], number))
                    python_awaiting_terminal.discard(label)
                rows.append(('check_failed', label, True, None, scrub(f'failed: test {label} (exit {match[2]})'), number))
            continue
        if match := _CHECK_TEST.fullmatch(line):
            label, duration, code = match.groups()
            try:
                duration_ms = float(duration) * 1000
            except ValueError:
                phase = None
                continue
            if not math.isfinite(duration_ms):
                phase = None
                continue
            valid_code = re.fullmatch(r'0|[1-9][0-9]{0,2}', code) is not None and int(code) <= 255
            malformed_phase_status |= not valid_code
            error = code != '0'
            if valid_code:
                phase_outcomes.setdefault(label, set()).add('failure' if error else 'success')
            phase_counts[label] = phase_counts.get(label, 0) + 1
            if ci_evidence.python_phase(label):
                python_prior_exits.setdefault(label, []).append((code, number))
            phase = label if error else None
            if error:
                failed_phases.add(label)
            rows.append(('check_test', label, error, duration_ms, '', number))
            continue
        if match := _XCTEST.search(line):
            name = f'{match[1]}.{match[2]}'
            proof = ci_evidence.assertion(line, name, match[3], phase, number)
            key = (phase, name)
            group = assertions.setdefault(key, [])
            if proof['location'] == ci_evidence.UNKNOWN:
                # Without a source line, echoes versus distinct assertions are unknown.
                overflowed_assertions.add(key)
            if not any((p['fingerprint'], p['location']) == (proof['fingerprint'], proof['location']) for p in group):
                # Same assertion at a distinct source line is distinct evidence.
                # Mirror echoes retain the same source file:line + fingerprint.
                if len(group) < 16:
                    group.append(proof)
                else:
                    overflowed_assertions.add(key)
            continue
        # Sequential runner labels are not bounded exit receipts; never infer
        # an assertion belongs to a previous parallel job.
        if line.startswith('test '):
            phase = None
    finish_python_detail()
    # Python receipts are deliberately stricter than legacy XCTest parsing.
    # Exactly one failed-detail block and matching ordinary + terminal nonzero
    # exits; any second/missing/malformed/unparsed test leaves the phase generic.
    if identity and summary.get('conclusion') == 'failure':
        for label, proof in python_details.items():
            prior, final = python_prior_exits.get(label, []), python_final_exits.get(label, [])
            if (proof is not None and python_detail_counts[label] == 1 and len(prior) == len(final) == 1
                    and prior[0][0] == final[0][0] and re.fullmatch(r'[1-9][0-9]{0,2}', prior[0][0])
                    and int(prior[0][0]) <= 255 and label not in python_post_detail_bad
                    and prior[0][1] < detail_markers[label] < python_detail_ends.get(label, -1) < final[0][1]
                    and not any(phase == label for phase, _ in assertions)):
                assertions[(label, proof['test'])] = [proof]
    represented = {row[1] for row in rows} | {label for label, _ in assertions}
    for label, number in detail_markers.items():
        if label not in represented:
            rows.append(('check_failed', label, True, None, 'Failed-detail block has no retained assertion or exit.', number))
    end_info = log.stat()
    if summary_info is not None:
        try:
            end_summary = summary_path.stat()
            conflict |= (summary_info.st_dev, summary_info.st_ino, summary_info.st_size,
                         summary_info.st_mtime_ns) != (end_summary.st_dev, end_summary.st_ino,
                                                       end_summary.st_size, end_summary.st_mtime_ns)
        except OSError:
            conflict = True
    conflict |= (log_info.st_dev, log_info.st_ino, log_info.st_size, log_info.st_mtime_ns) != (
        end_info.st_dev, end_info.st_ino, end_info.st_size, end_info.st_mtime_ns)
    phase_conflict = malformed_phase_status or any(len(outcomes) > 1 for outcomes in phase_outcomes.values())
    has_failure = bool(assertions) or any(row[2] for row in rows) or any(
        'failure' in outcomes for outcomes in phase_outcomes.values())
    declared = summary.get('conclusion') if isinstance(summary, dict) and identity else None
    declared = declared if declared in ('success', 'failure') else None
    contradiction = declared == 'success' and has_failure
    conflict |= contradiction or phase_conflict
    # Retain the validated composite solely as a conflict marker. It cannot
    # establish a run or cause, but another copy must not launder this one.
    conflicted_identity = identity if conflict else None
    if conflict:
        identity = None
    run_id = ci_evidence.run_ref(identity)
    outcome = ('verified_incomplete' if identity and declared == 'failure' else
               'verified_success' if identity and declared == 'success' and rows else None)
    request = f'CI PR #{identity["pr"]} @ {identity["head"][:12]}' if identity else None

    def emit(kind, step, error, duration, message, where, proof=None, mirror=False,
             job_phase=None, job_outcome=None):
        # Preserve ordinary exact test/job labels; unsafe or oversized labels
        # remain linkable by a bounded opaque identifier, never raw text.
        safe_step = step if isinstance(step, str) and scrub(step, 256) == step else (
            'ci-step-' + ci_evidence.digest(['origin-ci-step/v1', step])[:10])
        event = _event(stats, project=project, source=source, kind=kind, step=safe_step, error=error,
                       ts=ts, duration_ms=duration, metric='test_ms' if kind == 'check_test' else None,
                       message=message, where=where, run_ref=run_id,
                       step_ref=_test_step_ref(safe_step) if run_id else None, mirror=mirror,
                       task_data={**({'request': request} if request else {}),
                                  **({'error_type': 'test_failure'} if error and kind == 'check_test' else {})},
                       build=identity['head'] if identity else None, task_outcome=outcome,
                       outcome='failure' if error else 'success')
        event['ci_check'] = True
        if identity:
            event['ci_identity'] = identity
        else:
            event['ci_identity_gap'] = ('conflicting_phase_receipts' if phase_conflict else
                                        'conflicting_summary_log' if contradiction else
                                        'conflicting_identity' if conflict else 'missing_or_invalid_identity')
        if conflicted_identity:
            event['ci_conflict_identity'] = conflicted_identity
        if declared:
            event['ci_declared_conclusion'] = declared
        if proof:
            event['ci_proof'] = proof
        if identity and isinstance(job_phase, str) and job_outcome in ('success', 'failure'):
            # Opaque phase identity, not a new raw log-derived text field.
            event['ci_job_phase_ref'] = ci_evidence.digest(['origin-ci-phase/v1', job_phase])
            event['ci_job_outcome'] = job_outcome
        return event

    if conflicted_identity and not rows and not assertions:
        yield emit('ci_identity_conflict', 'checklog', True, None,
                   'Conflicting checklog identity or summary.', ref(summary_path, 0))
    if identity and not rows and not assertions and declared:
        # Even an empty/rotated log retains its declared conclusion solely for
        # same-tuple conflict detection, not a named passing execution.
        yield emit('ci_run_receipt', 'checklog', False, None, '', ref(summary_path, 0))
    if identity and isinstance(summary.get('phases'), dict):
        for phase_name, duration in summary['phases'].items():
            if isinstance(phase_name, str) and type(duration) in (int, float) and 0 <= duration <= 864000000:
                yield emit('ci_phase', phase_name, False, duration, '', ref(Path(run_dir) / 'summary.json', 0))
    linked = set()
    for (phase, name), group in assertions.items():
        if not group:
            continue
        proven = bool(identity and phase in failed_phases and phase_counts.get(phase, 0) <= 1
                      and isinstance(phase, str) and scrub(phase, 256) == phase and name == group[0]['test'])
        chosen = next((p for p in group if p['expected'] != ci_evidence.UNKNOWN and p['got'] != ci_evidence.UNKNOWN),
                      group[0])
        proof = ({**chosen, 'assertion_count': len(group) if (phase, name) not in overflowed_assertions else None,
                  'assertion_refs': [{'file': p['location'], 'log_line': p['log_line'],
                                      'fingerprint': p['fingerprint']} for p in group]}
                 if proven else None)
        if proven:
            linked.add(phase)
        event = emit('test', name, True, None, chosen['observed'], ref(log, chosen['log_line']), proof,
                     job_phase=phase, job_outcome='failure' if phase in phase_outcomes else None)
        if not proven:
            event['ci_phase_gap'] = 'unproven_job_boundary'
        yield event
    seen_summaries = set()
    for kind, label, error, duration, message, number in rows:
        key = (kind, label, error)
        if kind == 'check_failed' and key in seen_summaries:
            continue
        seen_summaries.add(key)
        yield emit(kind, label, error, duration, message, ref(log, number),
                   mirror=error and label in linked, job_phase=label,
                   job_outcome='failure' if error else 'success')


def _git(repo, *args):
    try:
        result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def _git_bytes(repo, *args):
    try:
        result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=False,
                                timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def iter_git(repo, project, source, stats):
    _stat(stats, source)
    now = time.time()
    status = _git(repo, 'status', '--porcelain')
    if status is None:
        stats[source]['skipped'] += 1
        return
    dirty = len([line for line in status.splitlines() if line.strip()])
    if dirty:
        yield _event(stats, project=project, source=source, kind='git_state', step='dirty_worktree', error=True, ts=now,
                     duration_ms=None, message=f'{dirty} uncommitted file(s)', where=ref(repo, 0))
    commits = _git(repo, 'rev-list', '@{u}..HEAD')
    unexpected = 0
    if commits is not None:
        for commit in commits.splitlines():
            changed = _git_bytes(repo, 'diff-tree', '--root', '--no-commit-id', '--name-only', '-r', '-m', '-z', commit)
            paths = [os.fsdecode(path) for path in changed.split(b'\0') if path] if changed is not None else []
            if changed is None or not paths or any(
                    not path.startswith(GIT_EXPECTED_PATHS) for path in paths):
                unexpected += 1
    if unexpected:
        yield _event(stats, project=project, source=source, kind='git_state', step='unpushed_commits', error=True, ts=now,
                     duration_ms=None, message=f'{unexpected} local-only commit(s)', where=ref(repo, 0))


def iter_hygiene(json_path, project, source, stats):
    _stat(stats, source)
    try:
        data = json.loads(Path(json_path).read_text())
    except (OSError, ValueError):
        stats[source]['skipped'] += 1
        return
    items = (data.get('checks') or data.get('results') or []) if isinstance(data, dict) else data
    ts = Path(json_path).stat().st_mtime
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        state = str(item.get('status') or item.get('state') or '').upper()
        if state == 'FAIL':
            yield _event(stats, project=project, source=source, kind='hygiene', step=str(item.get('name') or item.get('id')),
                         error=True, ts=ts, duration_ms=None,
                         message=scrub(item.get('detail') or item.get('summary') or ''), where=ref(json_path, 0))


def _walk(root, depth=4):
    root = Path(root)
    for current, dirs, files in os.walk(root):
        rel = Path(current).relative_to(root)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS) if len(rel.parts) < depth else []
        for name in sorted(files):
            yield Path(current) / name


def _is_junit(path):
    try:
        with _open_regular(path) as (handle, _):
            for _event_name, element in ET.iterparse(handle, events=('start',)):
                return element.tag in ('testsuite', 'testsuites')
    except ET.ParseError:
        return False
    return False


def discover_project(directory, stats, project=None):
    directory = Path(directory).expanduser()
    resolved = str(directory.resolve())
    project = project or directory.name
    for path in _walk(directory):
        rel = path.relative_to(directory).as_posix()
        source = f'{project}:{rel}'
        kind = {'.jsonl': 'jsonl', '.log': 'textlog', '.xml': 'junit'}.get(path.suffix)
        if kind is None:
            continue
        try:
            if kind != 'junit' or _is_junit(path):
                yield from iter_spec({'type': kind, 'path': path, 'project': project, 'source': source}, stats)
        except FileNotFoundError:
            _stat(stats, source)['missing'] = True
            _io_error(stats, source)
        except OSError:
            _io_error(stats, source)
        if source in stats:
            stats[source]['read'] = not bool(stats[source].get('io_errors') or stats[source].get('missing')
                                             or stats[source].get('skipped'))
            stats[source]['project_dir'] = resolved
    if (directory / '.git').exists():
        source = f'{project}:git'
        yield from iter_git(directory, project, source, stats)
        if source in stats:
            stats[source]['read'] = not bool(stats[source].get('io_errors') or stats[source].get('missing')
                                             or stats[source].get('skipped'))
            stats[source]['project_dir'] = resolved


ROTATED_KEEP = 5


def rotated_logs(path):
    """Existing rotated copies of ``path``, oldest first: ``stem.5.ext.gz`` … ``stem.1.ext.gz``."""
    path = Path(path)
    stem, ext = path.stem, path.suffix
    out = []
    for i in range(ROTATED_KEEP, 0, -1):
        for name in (f'{stem}.{i}{ext}.gz', f'{stem}.{i}{ext}'):
            candidate = path.with_name(name)
            if candidate.is_file():
                out.append(candidate)
    return out


# Explicit project coverage (DO-31). Open Resource Network is intentionally omitted.
COVERED_PROJECTS = (
    ('brandgpt', ('BrandGPT', 'brandgpt')),
    ('hisab-pune', ('hisab-pune',)),
    ('aadhaarchain', ('AadhaarChainWorkspace', 'aadhaarchain', 'aadhaarchain-ondc')),
)
EXCLUDED_PROJECTS = frozenset({'open-resource-network', 'orn'})


def _checkout_root(home=None):
    home = Path(home or Path.home())
    machine = home / '.agents/machine.toml'
    try:
        text = machine.read_text()
    except OSError:
        text = ''
    match = re.search(r'checkout_root\s*=\s*[\'"]([^\'"]+)[\'"]', text)
    raw = match.group(1) if match else str(home / 'Documents/remote-claude/active/apps')
    return Path(raw.replace('~', str(home), 1)).expanduser()


def covered_project_dirs(home=None):
    """Existing checkout dirs for brandgpt, hisab-pune, aadhaarchain. Never includes ORN."""
    root = _checkout_root(home)
    found = []
    for project_id, names in COVERED_PROJECTS:
        if project_id in EXCLUDED_PROJECTS:
            continue
        for name in names:
            path = root / name
            if path.is_dir():
                found.append({'type': 'project_dir', 'path': str(path), 'project': project_id})
                break
    return found


def known_sources(home=None, *, include_project_dirs=True):
    home = Path(home or Path.home())
    specs = []
    for name, kind in (('samantha-activity.jsonl', 'jsonl'), ('voice.log', 'textlog')):
        path = home / '.cache/macos-cua' / name
        # Rotated copies first, oldest to newest (agent-computer-use 0.2.86 keeps .1 … .5, gzipped; a plain
        # .N is a copy a crash left before its gzip), then the live file. One source id for all of them.
        for rotated in rotated_logs(path):
            specs.append({'type': kind, 'path': str(rotated), 'project': 'samantha', 'source': f'samantha:{name}'})
        if path.is_file():
            specs.append({'type': kind, 'path': str(path), 'project': 'samantha'})
    runs = home / 'Library/Logs/agent-plugins-origin-ci/runs'
    if runs.is_dir():
        newest = sorted((p for p in runs.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)[:20]
        specs.extend({'type': 'checklog', 'path': str(p), 'project': 'agent-plugins', 'source': 'agent-plugins:origin-ci'}
                     for p in newest)
    if include_project_dirs:
        specs.extend(covered_project_dirs(home))
    return specs


@contextmanager
def _open_private_qualification(path):
    """Explicit source permission and pinned private regular file."""
    parent = Path(path).parent
    dfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        before_dir = os.fstat(dfd)
        if before_dir.st_uid != os.getuid() or stat.S_IMODE(before_dir.st_mode) != 0o700:
            raise OSError(errno.EACCES, 'qualification directory not private')
        fd = os.open(Path(path).name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=dfd)
        try:
            before = os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                    or stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1):
                raise OSError(errno.EACCES, 'qualification source not private')
            with os.fdopen(fd, 'rb', closefd=False) as handle:
                yield handle, before
            after = os.stat(Path(path).name, dir_fd=dfd, follow_symlinks=False)
            after_dir = parent.lstat()
            if ((before.st_dev, before.st_ino, before.st_mode, before.st_uid, before.st_nlink,
                 before.st_size, before.st_mtime_ns) !=
                (after.st_dev, after.st_ino, after.st_mode, after.st_uid, after.st_nlink,
                 after.st_size, after.st_mtime_ns)
                or (before_dir.st_dev, before_dir.st_ino, before_dir.st_mode, before_dir.st_uid) !=
                (after_dir.st_dev, after_dir.st_ino, after_dir.st_mode, after_dir.st_uid)):
                raise OSError(errno.EACCES, 'qualification source changed during read')
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def iter_qualification(path, project, source, stats):
    """Explicit bounded schema only, never generic JSONL authority."""
    from . import qualification
    item = _stat(stats, source)
    if (not isinstance(project, str) or not re.fullmatch(r'[a-z0-9_-]{1,30}', project)
            or not isinstance(source, str)
            or not re.fullmatch(re.escape(project) + r':acu-qualification(?:-[a-z0-9]{1,8})?', source)
            or len(source) > 40):
        item['skipped'] += 1
        return
    # No trusted records leave the adapter until final owner/mode/inode
    # checks pass. Bounded input cap keeps buffering finite.
    validated = []
    with _open_private_qualification(path) as (handle, before):
        if before.st_size > 8_000_000:
            item['skipped'] += 1
            return
        for i in range(qualification.MAX_ROWS + 1):
            raw = handle.readline(8193)
            if not raw:
                break
            if i == qualification.MAX_ROWS or len(raw) > 8192 or not raw.endswith(b'\n'):
                item['skipped'] += 1
                break
            try:
                row = qualification.validate(qualification.strict_json(raw.decode('utf-8')))
            except (ValueError, UnicodeError, RecursionError, TypeError):
                row = None
            if row is None:
                item['skipped'] += 1
                continue
            ts = qualification._time(row['ts']) if row['origin'] == 'live' else None
            if ts is not None and ts > time.time() + 5:
                item['skipped'] += 1
                continue
            step = row.get('cell') or row['kind']
            validated.append((step, ts, row))
    for step, ts, row in validated:
        event = _event(stats, project=project, source=source, kind='qualification_record', step=step,
                       error=False, ts=ts, duration_ms=None, message='',
                       where='qualification:' + qualification.digest(row)[:24])
        event['qualification_record'] = row
        yield event


ADAPTERS = {'jsonl': iter_jsonl, 'textlog': iter_textlog, 'junit': iter_junit, 'checklog': iter_checklog,
            'git': iter_git, 'hygiene': iter_hygiene, 'qualification': iter_qualification}


def _io_error(stats, source):
    item = _stat(stats, source)
    item['io_errors'] = item.get('io_errors', 0) + 1


def iter_spec(spec, stats):
    kind, path, project = spec.get('type'), Path(str(spec.get('path', ''))).expanduser(), spec.get('project')
    if kind == 'project_dir':
        yield from discover_project(path, stats, project)
        return
    if kind not in ADAPTERS or not project:
        raise ValueError(f'invalid source spec type {kind!r}')
    source = spec.get('source') or (f'{project}:acu-qualification' if kind == 'qualification' else f'{project}:{path.name}')
    item = _stat(stats, source)
    kinds = item.setdefault('adapter_kinds', [])
    if kind not in kinds:
        kinds.append(kind)
    if kind == 'qualification':
        item['qualification_project'] = project
        item['qualification_specs'] = item.get('qualification_specs', 0) + 1
    item['path'] = str(path)
    item['type'] = kind
    if kind == 'jsonl' and spec.get('on_demand') is True:
        item['on_demand'] = True
    stale_after = spec.get('stale_after_s', 86400)
    item['stale_after_s'] = stale_after if isinstance(stale_after, (int, float)) and not isinstance(stale_after, bool) and stale_after > 0 else 86400
    try:
        mode = path.stat().st_mode
        expected = stat.S_ISDIR if kind == 'checklog' else stat.S_ISREG
        if not expected(mode):
            raise OSError(errno.EINVAL, 'unexpected source type', str(path))
        yield from ADAPTERS[kind](path, project, source, stats)
        item['read'] = not bool(item.get('io_errors') or item.get('missing') or item.get('skipped'))
    except FileNotFoundError:
        item['missing'] = True
        _io_error(stats, source)
    except OSError:
        _io_error(stats, source)
