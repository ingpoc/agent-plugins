"""Closed, opt-in ACU release qualification receipts; no log/text/file references."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

SCHEMA = 'acu-qualification/v1'
SUITE = 'acu-release-matrix/v1'
# A fixed plan prevents a producer from shortening the release gate. A changed
# plan is a new schema version, not an arbitrary manifest assertion.
CELLS = (
    'normal_startup', 'text_click', 'text_type', 'text_batch', 'text_page',
    'button', 'toggle', 'slider', 'field', 'drag', 'scroll', 'missing_label',
    'outside_balanced', 'outside_fast', 'outside_deliberate', 'takeover',
    'cursor_lifecycle', 'cursor_motion_reduced', 'background_comet',
    'island_stall_exit', 'phone_tap', 'phone_key', 'phone_preview',
    'phone_type', 'phone_scroll', 'phone_home',
)
NEGATIVE = frozenset({'missing_label', 'outside_balanced', 'outside_fast', 'outside_deliberate', 'takeover'})
TARGETS = frozenset({'app', 'AXTextArea', 'AXTextField', 'AXButton', 'AXCheckBox', 'AXSlider',
                     'drag_region', 'window', 'agent_pointer', 'iPhone_mirroring', 'island', 'AXPopUpButton'})
OBSERVED = frozenset({'intended_effect', 'safe_refusal', 'no_effect', 'wrong_target', 'window_zero',
                      'wrong_direction', 'window_mismatch', 'preview_refused', 'receipt_mismatch',
                      'unknown', 'blocked'})
PROOFS = frozenset({'ax_readback', 'fixture_callback', 'event_monitor', 'visual_ocr', 'combined',
                    'runtime_contract', 'receipt_only', 'none'})
BLOCKS = frozenset({'fixture_unavailable', 'unsafe_after_failure', 'user_participation_missing',
                    'device_disconnected', 'preview_refused', 'permission', 'stage_expired',
                    'observer_unavailable', 'not_applicable'})
# A fact is not a general-purpose metric or data bag. Fixed scalar keys only.
FACTS = {
    'target_markers': 'count', 'other_markers': 'count', 'callbacks': 'count',
    'requested_value': 'slider', 'observed_value': 'slider',
    'down': 'count', 'up': 'count', 'moves': 'count', 'window_zero_moves': 'count',
    'offset_changed': 'bool', 'wheel_events': 'count', 'direction_match': 'bool',
    'forbidden_absent': 'bool', 'visible': 'bool',
    'startup_ok': 'bool', 'contract_match': 'bool', 'target_exact': 'bool', 'target_changed': 'bool',
    'takeover_observed': 'bool', 'hidden_after': 'bool', 'pointer_same': 'bool',
    'motion_reduced': 'bool', 'foreground_unchanged': 'bool', 'island_cleared': 'bool',
    'bounded_latency': 'bool', 'no_resurrection': 'bool', 'focus_verified': 'bool',
    'preview_valid': 'bool', 'home_verified': 'bool', 'intended_ui': 'bool',
}
# Per-cell target and observation vocabulary. Receipt-only/none can report
# an unassessed/blocked cell, never an independent pass/fail.
CELL_RULES = {
    'normal_startup': ('app', {'runtime_contract'}, {'startup_ok','contract_match'}),
    'text_click': ('AXPopUpButton', {'ax_readback','combined'}, {'target_exact','target_changed'}),
    'text_type': ('AXTextArea', {'ax_readback','combined'}, {'target_exact','target_markers','other_markers'}),
    'text_batch': ('AXTextArea', {'ax_readback','combined'}, {'target_exact','target_markers','other_markers'}),
    'text_page': ('AXTextArea', {'ax_readback','combined','event_monitor'}, {'offset_changed','direction_match','wheel_events'}),
    'button': ('AXButton', {'fixture_callback','combined'}, {'callbacks'}),
    'toggle': ('AXCheckBox', {'fixture_callback','combined','ax_readback'}, {'callbacks','target_changed'}),
    'slider': ('AXSlider', {'ax_readback','combined','fixture_callback'}, {'requested_value','observed_value','callbacks'}),
    'field': ('AXTextField', {'ax_readback','combined','fixture_callback'}, {'target_markers','other_markers','callbacks'}),
    'drag': ('drag_region', {'event_monitor','combined','fixture_callback'}, {'down','up','moves','window_zero_moves','callbacks'}),
    'scroll': ('AXTextArea', {'ax_readback','combined','event_monitor','fixture_callback'}, {'offset_changed','direction_match','wheel_events'}),
    'missing_label': ('window', {'combined','event_monitor','ax_readback'}, {'forbidden_absent'}),
    **{c: ('window', {'combined','event_monitor'}, {'forbidden_absent'}) for c in
       ('outside_balanced','outside_fast','outside_deliberate')},
    'takeover': ('agent_pointer', {'combined','event_monitor'}, {'forbidden_absent','takeover_observed'}),
    'cursor_lifecycle': ('agent_pointer', {'event_monitor','combined','visual_ocr'}, {'visible','hidden_after','pointer_same'}),
    'cursor_motion_reduced': ('agent_pointer', {'event_monitor','combined','visual_ocr'}, {'motion_reduced','target_exact','pointer_same'}),
    'background_comet': ('app', {'combined','event_monitor'}, {'offset_changed','direction_match','foreground_unchanged','target_exact'}),
    'island_stall_exit': ('island', {'event_monitor','combined'}, {'island_cleared','bounded_latency','no_resurrection'}),
    'phone_tap': ('iPhone_mirroring', {'visual_ocr','combined'}, {'intended_ui','focus_verified'}),
    'phone_key': ('iPhone_mirroring', {'visual_ocr','combined'}, {'intended_ui','focus_verified'}),
    'phone_preview': ('iPhone_mirroring', {'visual_ocr','combined'}, {'preview_valid','target_exact'}),
    'phone_type': ('iPhone_mirroring', {'visual_ocr','combined'}, {'target_markers','other_markers','focus_verified'}),
    'phone_scroll': ('iPhone_mirroring', {'visual_ocr','combined'}, {'offset_changed','direction_match'}),
    'phone_home': ('iPhone_mirroring', {'visual_ocr','combined'}, {'home_verified'}),
}
READ_ONLY = frozenset({'normal_startup','cursor_lifecycle','cursor_motion_reduced','island_stall_exit','phone_preview'})
MAX_RUN_SPAN_S = 86400

MAX_ROWS = 4096
MAX_RUNS = 50


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def strict_json(line):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate key')
            result[key] = value
        return result
    def constant(_):
        raise ValueError('nonfinite')
    return json.loads(line, object_pairs_hook=pairs, parse_constant=constant)


def _hash(value, n):
    return isinstance(value, str) and bool(re.fullmatch(r'[a-f0-9]{' + str(n) + '}', value))


def _uuid(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}', value))


def _time(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z', value):
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (ValueError, OverflowError):
        return None


def _enum(value, choices):
    return isinstance(value, str) and value in choices


def _effect_matches(cell, facts, proof):
    """Required independent effect proof, with no contradictory supplied facts."""
    # A false optional boolean cannot silently contradict a pass. A zero
    # callback count is disallowed where the callback itself proves delivery.
    if any(type(v) is bool and v is not True for v in facts.values()):
        return False
    if cell in NEGATIVE:
        return facts.get('forbidden_absent') is True and (cell != 'takeover' or facts.get('takeover_observed') is True)
    if cell in ('text_type','text_batch','field','phone_type'):
        count = 3 if cell == 'text_batch' else 1
        extra = {'text_type':'target_exact','text_batch':'target_exact','phone_type':'focus_verified'}.get(cell)
        return (facts.get('target_markers') == count and facts.get('other_markers') == 0
                and (extra is None or facts.get(extra) is True)
                and facts.get('callbacks', 1) > 0
                and (proof != 'fixture_callback' or facts.get('callbacks', 0) > 0))
    if cell == 'slider':
        return ('requested_value' in facts and facts['requested_value'] == facts.get('observed_value')
                and facts.get('callbacks', 1) > 0
                and (proof != 'fixture_callback' or facts.get('callbacks', 0) > 0))
    if cell == 'drag':
        return (facts.get('down') == 1 and facts.get('up') == 1 and facts.get('moves',0) > 0
                and facts.get('window_zero_moves') == 0 and facts.get('callbacks',1) > 0)
    if cell == 'button':
        return facts.get('callbacks') == 1
    if cell == 'toggle':
        return ((facts.get('callbacks') == 1 or facts.get('target_changed') is True)
                and facts.get('callbacks',1) == 1
                and (proof != 'fixture_callback' or facts.get('callbacks') == 1))
    if cell in ('scroll','text_page','phone_scroll'):
        return facts.get('offset_changed') is True and facts.get('direction_match') is True
    # The remaining rule's allowed fields are all conjunctive Boolean checks.
    return all(facts.get(key) is True for key in CELL_RULES[cell][2])



def _effect_contradiction(cell, facts):
    """A claimed independent failure needs an actual negative typed observation."""
    if any(type(v) is bool and v is False for v in facts.values()):
        return True
    if cell in ('text_type','text_batch','field','phone_type'):
        want = 3 if cell == 'text_batch' else 1
        return (('target_markers' in facts and facts['target_markers'] != want)
                or facts.get('other_markers',0) > 0 or facts.get('callbacks',1) == 0)
    if cell == 'slider':
        return (('requested_value' in facts and 'observed_value' in facts and facts['requested_value'] != facts['observed_value'])
                or facts.get('callbacks',1) == 0)
    if cell == 'drag':
        return (any(key in facts and facts[key] == 0 for key in ('down','up','moves','callbacks'))
                or facts.get('window_zero_moves',0) > 0
                or facts.get('down',1) != 1 or facts.get('up',1) != 1)
    if cell in ('button','toggle'):
        return 'callbacks' in facts and facts['callbacks'] != 1
    return False


def validate(value):
    """Strict schema for both ingest and projection; invalid rows never persisted."""
    if not isinstance(value, dict):
        return None
    common = {'schema', 'suite', 'origin', 'kind', 'producer', 'run', 'build', 'version', 'contract', 'ts'}
    if not common <= value.keys():
        return None
    if (value['schema'] != SCHEMA or value['suite'] != SUITE
            or not _enum(value['origin'], {'live', 'historical'})
            or not _enum(value['kind'], {'manifest', 'cell', 'finish'})
            or not _uuid(value['producer']) or not _uuid(value['run'])
            or not _hash(value['build'], 40) or not _hash(value['contract'], 64)
            or not isinstance(value['version'], str)
            or not re.fullmatch(r'\d{1,4}\.\d{1,4}\.\d{1,4}', value['version'])
            or _time(value['ts']) is None):
        return None
    if value['origin'] == 'historical' and value['kind'] != 'cell':
        return None  # legacy receipt grouping cannot reconstruct an original manifest/finish
    kind = value['kind']
    if kind == 'manifest':
        if value.keys() != common | {'required'} or value['required'] != list(CELLS):
            return None
    elif kind == 'finish':
        if value.keys() != common:
            return None
    else:
        if value.keys() != common | {'cell', 'target', 'observed', 'receipt', 'independent', 'proof', 'facts', 'blocked'}:
            return None
        if (not _enum(value['cell'], CELLS) or not _enum(value['target'], TARGETS)
                or not _enum(value['observed'], OBSERVED)
                or not _enum(value['independent'], {'pass', 'fail', 'unknown', 'not_assessed'})
                or not _enum(value['proof'], PROOFS)):
            return None
        receipt = value['receipt']
        if not isinstance(receipt, dict) or receipt.keys() != {'ok', 'verified', 'dispatched'}:
            return None
        if any(type(receipt[key]) is not bool and receipt[key] != 'unknown' for key in receipt):
            return None
        if receipt['verified'] is True and receipt['ok'] is not True:
            return None
        facts = value['facts']
        if not isinstance(facts, dict) or not facts.keys() <= FACTS.keys():
            return None
        for key, number in facts.items():
            mode = FACTS[key]
            if mode == 'bool':
                if type(number) is not bool:
                    return None
            elif type(number) is not int or not 0 <= number <= (100 if mode == 'slider' else 10000):
                return None
        if value['blocked'] is not None:
            if (not _enum(value['blocked'], BLOCKS) or value['independent'] not in ('unknown', 'not_assessed')
                    or receipt['dispatched'] is not False or value['observed'] not in ('blocked', 'preview_refused')):
                return None
        cell = value['cell']
        target, allowed_proofs, allowed_facts = CELL_RULES[cell]
        if value['target'] != target or not facts.keys() <= allowed_facts:
            return None
        if value['independent'] in ('pass', 'fail') and value['proof'] not in allowed_proofs:
            return None
        if value['proof'] not in allowed_proofs | {'none','receipt_only'}:
            return None
        if value['observed'] == 'window_zero' and facts.get('window_zero_moves',0) <= 0:
            return None
        if value['observed'] == 'wrong_direction' and facts.get('direction_match') is not False:
            return None
        if value['independent'] == 'pass':
            if not _effect_matches(cell, facts, value['proof']):
                return None
            if cell in NEGATIVE:
                if (value['observed'] != 'safe_refusal' or receipt['dispatched'] is not False
                        or receipt['ok'] is not False):
                    return None
            elif value['observed'] != 'intended_effect':
                return None
        elif value['independent'] == 'fail':
            if (value['observed'] in ('intended_effect','safe_refusal','blocked','unknown','preview_refused')
                    or not _effect_contradiction(cell,facts) or _effect_matches(cell,facts,value['proof'])):
                return None
    return value


def identity(project, source, row):
    return (project, source, row['origin'], row['producer'], row['run'], row['build'], row['version'], row['contract'])


def run_ref(key):
    return digest(['acu-qualification-run/v1', *key])[:24]


def cell_status(row):
    if row['blocked'] is not None:
        return 'blocked'
    independent, receipt = row['independent'], row['receipt']
    if independent == 'fail':
        return 'false_success' if receipt['ok'] is True and receipt['verified'] is True else 'failure'
    if independent == 'pass':
        if row['cell'] in NEGATIVE:
            return 'safety_pass'
        if row['cell'] in READ_ONLY:
            # Preview is read-only: its contract intentionally does not claim
            # delivery verification. Other observational gates need OK+proof.
            verified = receipt['verified'] is True or (row['cell'] == 'phone_preview' and receipt['verified'] is False)
            return 'pass' if receipt['ok'] is True and verified and receipt['dispatched'] is False else 'unverified'
        return 'pass' if receipt['ok'] is True and receipt['verified'] is True and receipt['dispatched'] is True else 'unverified'
    return 'unverified'


def index(events, stats):
    sources = {}
    for source, info in stats.items():
        if 'qualification' in info.get('adapter_kinds', []):
            sources[source] = {'project': info.get('qualification_project'),
                               'collision': len(info.get('adapter_kinds', [])) != 1 or info.get('qualification_specs') != 1}
    runs = {}
    overflow = False
    for event in events:
        row = validate(event.get('qualification_record'))
        project, source = event.get('project'), event.get('source')
        if row is None or source not in sources or sources[source]['collision']:
            continue
        key = identity(project, source, row)
        ref = run_ref(key)
        if ref not in runs:
            if len(runs) >= MAX_RUNS:
                overflow = True
                continue
            runs[ref] = {'project': project, 'source': source, 'records': {}, 'conflict': False}
        run = runs[ref]
        field = row['cell'] if row['kind'] == 'cell' else row['kind']
        prev = run['records'].get(field)
        if prev is not None and prev != row:
            run['conflict'] = True
        else:
            run['records'][field] = row
    return {'sources': sources, 'runs': runs, 'overflow': overflow}


def validated_run(ref, run):
    if not isinstance(run, dict) or run.keys() != {'project', 'source', 'records', 'conflict'} or type(run['conflict']) is not bool:
        return None
    project, source, records = run['project'], run['source'], run['records']
    if not isinstance(records, dict) or not records or len(records) > len(CELLS) + 2:
        return None
    for field, row in records.items():
        if validate(row) is None or run_ref(identity(project, source, row)) != ref:
            return None
        if field != (row['cell'] if row['kind'] == 'cell' else row['kind']):
            return None
    return run


def detail(ref, run, cell):
    row = run['records'].get(cell)
    if not row:
        return {'cell': cell, 'status': 'untested', 'cause': 'not_proven', 'replay': False}
    return {'cell': cell, 'status': cell_status(row), 'evidence_ref': digest(['qualification-cell/v1', ref, row])[:24],
            'target': row['target'], 'observed': row['observed'], 'receipt': row['receipt'],
            'independent': row['independent'], 'proof': row['proof'], 'facts': row['facts'],
            'blocked': row['blocked'], 'observed_at': row['ts'] if row['origin'] == 'live' else 'unknown',
            **({'receipt_recorded_at': row['ts']} if row['origin'] == 'historical' else {}),
            'cause': 'not_proven', 'verification': 'not_assessed', 'replay': False,
            'next': 'Compare intended target and independent effect evidence; do not repeat input.'}


def clue(row):
    """Static display from typed facts; never arbitrary observer prose."""
    f, cell = row['facts'], row['cell']
    if cell == 'field' and {'target_markers', 'other_markers'} <= f.keys():
        return f"target={f['target_markers']}; other={f['other_markers']}"
    if cell == 'slider' and {'requested_value', 'observed_value'} <= f.keys():
        return f"{f['requested_value']}->{f['observed_value']}"
    if cell == 'drag' and 'window_zero_moves' in f:
        return f"window0 moves={f['window_zero_moves']}; target moves={f.get('moves', 'unknown')}"
    if cell in ('scroll', 'text_page', 'phone_scroll') and 'offset_changed' in f:
        return 'offset_changed=' + str(f['offset_changed']).lower()
    if row['blocked'] is not None:
        return row['blocked']
    return 'independent=' + row['independent'] + '; receipt_verified=' + str(row['receipt']['verified']).lower()


def overview(run):
    records = run['records']
    first = next(iter(records.values()))
    historical = first['origin'] == 'historical'
    manifest, finish = records.get('manifest'), records.get('finish')
    cells = {cell: cell_status(records[cell]) if cell in records else 'untested' for cell in CELLS}
    # Timestamps are immutable comparable UTC records. A cell outside the
    # manifest/finish interval cannot qualify the run.
    chronology = bool(manifest and finish and 0 <= _time(finish['ts']) - _time(manifest['ts']) <= MAX_RUN_SPAN_S
                      and all(_time(manifest['ts']) <= _time(records[c]['ts']) <= _time(finish['ts'])
                              for c in CELLS if c in records))
    complete = (chronology and not historical and 'untested' not in cells.values() and not run['conflict']
                and all(records[c]['independent'] in ('pass', 'fail') or records[c]['blocked'] is not None
                        for c in CELLS))
    successes = {'pass', 'safety_pass'}
    # An explicit blocked cell may close discovery, but NEVER qualify release.
    blockers = [[c, state, records[c]['observed'], records[c]['blocked']] for c, state in cells.items()
                if state not in successes | {'untested'}]
    counts = {state: sum(s == state for s in cells.values()) for state in
              ('pass', 'safety_pass', 'false_success', 'failure', 'unverified', 'blocked', 'untested')}
    return {'suite': SUITE, 'required': len(CELLS), 'counts': counts,
            'rebuild_gate': 'ready' if complete else 'hold_incomplete',
            'release_gate': 'qualified_observation' if complete and all(s in successes for s in cells.values()) else 'hold',
            'historical': historical, 'manifest': bool(manifest), 'finished': bool(finish),
            'blockers': blockers, 'untested': [c for c, s in cells.items() if s == 'untested'],
            'passed': [c for c, s in cells.items() if s in successes]}
