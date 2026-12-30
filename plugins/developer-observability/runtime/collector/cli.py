"""`developer-observability collect`: scan local sources and write findings.json (stdlib only)."""
from __future__ import annotations

import argparse
from collections import Counter
import filecmp
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import uuid

RUNTIME = Path(__file__).resolve().parents[1]
if str(RUNTIME) not in sys.path:
    sys.path.insert(0, str(RUNTIME))

from collector.analyze import ACTIVE_WINDOW_H, HOTSPOT_MS, TEST_HOTSPOT_MS, _rank, build  # noqa: E402
from collector import close_lessons  # noqa: E402
from collector.sources import COVERED_PROJECTS, EXCLUDED_PROJECTS, iso, iter_spec, known_sources, parse_ts, ref  # noqa: E402
from collector import retention  # noqa: E402
from collector import bcl_events  # noqa: E402

DEFAULT_OUT = '~/.local/share/developer-observability/collected'
DEFAULT_CONFIG = '~/.config/developer-observability/config.json'


def load_config(path=None):
    path = Path(path or os.environ.get('OBSERVABILITY_CONFIG') or DEFAULT_CONFIG).expanduser()
    try:
        config = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return config if isinstance(config, dict) else {}


def collector_settings(config):
    settings = config.get('collector') if isinstance(config.get('collector'), dict) else {}
    return settings


def out_dir(config, override=None):
    return Path(override or collector_settings(config).get('out') or DEFAULT_OUT).expanduser()


def known_sources_enabled(config, include_known=True):
    """True when auto-discovered HOME sources, including BCL state, should be read."""
    settings = collector_settings(config)
    return bool(include_known) and settings.get('known_sources', True) is not False


def configured_specs(config, include_known=True, *, background=False):
    settings = collector_settings(config)
    specs = [s for s in settings.get('sources', []) if isinstance(s, dict)]
    if known_sources_enabled(config, include_known):
        specs.extend(known_sources(include_project_dirs=not background))
    return [s for s in specs if not background or s.get('type') != 'project_dir']


def _deferred_projects(config, include_known):
    settings = collector_settings(config)
    projects = set()
    if known_sources_enabled(config, include_known):
        projects.update(project for project, _ in COVERED_PROJECTS if project not in EXCLUDED_PROJECTS)
    for spec in settings.get('sources', []):
        if isinstance(spec, dict) and spec.get('type') == 'project_dir' and spec.get('path'):
            projects.add(spec.get('project') or Path(spec['path']).name)
    return projects


def _peak_rss_mb():
    try:
        import resource
    except ImportError:
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 * 1024) if sys.platform == 'darwin' else peak / 1024, 1)


def _write(out, document):
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix='.findings-', suffix='.json', dir=out)
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(document, handle, separators=(',', ':'))
            if handle.tell() > 128_000_000:
                raise ValueError('collector_failed: snapshot too large; narrow collector sources')
        os.chmod(tmp, 0o600)
        os.replace(tmp, out / 'findings.json')
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return out / 'findings.json'


def _retire_snapshot(out, snapshot_id):
    if not isinstance(snapshot_id, str) or not re.fullmatch(r'[0-9a-f]{32}', snapshot_id):
        return
    previous = out / 'snapshots' / snapshot_id
    if previous.is_dir():
        target = out / '.trash' / snapshot_id
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not target.exists():
            os.replace(previous, target)


def _omit_none(value):
    if isinstance(value, dict):
        return {key: compact for key, item in value.items() if (compact := _omit_none(item)) is not None}
    if isinstance(value, list):
        return [_omit_none(item) for item in value]
    return value


def _write_sidecar(out, snapshot_id, kind, ref, document, previous=None):
    """Write one detail sidecar. The path names the snapshot, so the body carries no snapshot_id; an
    unchanged body is hardlinked from the previous snapshot, so a superseded snapshot staged in .trash
    costs only the files that changed (DO-21)."""
    path = out / 'snapshots' / snapshot_id / kind / f'{ref}.json'
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    body = {key: value for key, value in document.items() if key != 'snapshot_id'} if isinstance(document, dict) else document
    fd, tmp = tempfile.mkstemp(prefix=f'.{ref}-', suffix='.json', dir=path.parent)
    with os.fdopen(fd, 'w') as handle:
        json.dump(_omit_none(body), handle, separators=(',', ':'), ensure_ascii=False)
    os.chmod(tmp, 0o600)
    old = out / 'snapshots' / previous / kind / f'{ref}.json' if _is_snapshot_id(previous) else None
    try:
        if old is not None and old.is_file() and not old.is_symlink() \
                and old.stat().st_size == os.stat(tmp).st_size and filecmp.cmp(old, tmp, shallow=False):
            os.unlink(tmp)
            os.link(old, tmp)
    except OSError:
        pass  # keep the freshly written copy
    os.replace(tmp, path)
    return path.relative_to(out).as_posix()


def _is_snapshot_id(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{32}', value) is not None


def analysis_settings(config, include_tests=None):
    settings = collector_settings(config)
    def number(key, default):
        value = settings.get(key)
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else default
    return {'include_tests': bool(settings.get('include_tests', False)) if include_tests is None else bool(include_tests),
            'window_h': number('active_window_h', ACTIVE_WINDOW_H),
            'threshold_ms': number('latency_threshold_ms', HOTSPOT_MS),
            'test_threshold_ms': number('test_latency_threshold_ms', TEST_HOTSPOT_MS)}


def _retain_junit_history(current, previous, events, now):
    """Bounded observed history for replaced JUnit reports; absence is never a pass."""
    from math import isfinite

    def identity(row):
        evidence = row.get('latest_evidence') or {}
        return evidence.get('project'), row.get('source'), row.get('junit_check')

    def when(row):
        value = parse_ts(row.get('event_at'))
        return value if value is not None and isfinite(value) else 0

    cutoff = now - 30 * 86400
    old = {identity(row): row for row in previous if row.get('junit_check')
           and (parse_ts(row.get('last_seen')) or 0) >= cutoff}
    fresh = {identity(row): row for row in current if row.get('junit_check')}
    passes = {}
    for e in events:
        if e.get('junit') and e.get('outcome') == 'success' and e.get('run_ref') and e.get('ts'):
            key = (e['project'], e['source'], e['step'])
            passes.setdefault(key, []).append(e)
    for key in old.keys() | fresh.keys():
        prior, finding = old.get(key), fresh.get(key)
        if finding is None:
            finding = dict(prior)
            current.append(finding)
        history = list((prior or {}).get('event_timeline', ())) + list(finding.get('event_timeline', ()))
        timeline = {}
        for row in sorted(history, key=when):
            if when(row) < cutoff:
                continue
            run = (row.get('safe_evidence') or {}).get('run_ref')
            # A copied report with a new mtime is not another execution.
            timeline.setdefault((row.get('outcome'), run or row.get('event_at')), row)
        fails = [row for row in timeline.values() if row['outcome'] == 'failure']
        for e in passes.get(key, ()):
            if not any(when(row) < e['ts'] and (row.get('safe_evidence') or {}).get('run_ref')
                       not in {None, e['run_ref']} for row in fails):
                continue
            at = iso(e['ts'])
            timeline.setdefault(('success', e['run_ref']), {
                'event_id': e['ref'], 'event_at': at, 'event_type': 'test', 'outcome': 'success',
                'safe_evidence': {'run_ref': e['run_ref'], 'tool': e['step']},
            })
        rows = sorted(timeline.values(), key=when, reverse=True)
        if not rows or not fails:
            continue
        last_failure = max(fails, key=when)
        attempts = max((prior or {}).get('failed_attempt_count', 0), len(fails),
                       finding.get('failed_attempt_count', 0))
        finding['failed_attempt_count'] = attempts
        finding['failure_attempt_times'] = [row['event_at'] for row in sorted(fails, key=when)][:64]
        finding['failure_attempt_times_complete'] = len(fails) == attempts
        passing = [row for row in rows if row['outcome'] == 'success']
        finding['event_timeline'] = rows[:20]
        finding['event_timeline_total'] = len(rows)
        finding['event_timeline_truncated'] = len(rows) > 20
        finding['last_seen'] = last_failure['event_at']
        finding['recovery_times'] = [row['event_at'] for row in passing[:20]]
        finding['recovery_times_complete'] = len(passing) <= 20
        finding['confirmed_recovery_count'] = len(passing)
        if passing and when(passing[0]) > when(last_failure):
            finding['status'] = 'recovered'
            finding['fix'] = 'A later run passed the same test.'
            finding.pop('close_blocked', None)
        elif (key not in fresh or finding['status'] == 'recovered') and not finding.get('closed_with_lesson'):
            finding['status'] = 'stale'
    current.sort(key=_rank, reverse=True)
    for rank, row in enumerate(current, 1):
        row['rank'] = rank


def collect(specs, out, now=None, include_tests=False, window_h=ACTIVE_WINDOW_H, threshold_ms=HOTSPOT_MS,
            test_threshold_ms=TEST_HOTSPOT_MS, config=None, home=None, prune_expired=True,
            deferred_projects=None, include_known=True):
    """Write every finding (ranked, never capped) and return counts that match what the read side lists.

    0.1.8: with a config, prune expired plugin-owned files afterwards and add `storage` findings."""
    started = time.perf_counter()
    stats = {}
    # Do not even enumerate protected project directories in launchd.
    if deferred_projects is not None:
        for project in sorted(deferred_projects):
            stats[f'{project}:project checkout (manual scan)'] = {'deferred': True}
        stats['developer-observability:storage (manual scan)'] = {'deferred': True}

    def events():
        for spec in specs:
            yield from iter_spec(spec, stats)
        if include_known:
            yield from bcl_events.iter_events(stats)

    collected = list(events())
    out = Path(out).expanduser()
    try:
        previous = json.loads((out / 'findings.json').read_text())
        previous_snapshot = previous.get('snapshot_id')
    except (OSError, ValueError, AttributeError):
        previous, previous_snapshot = {}, None
    snapshot_id = uuid.uuid4().hex
    writer = lambda kind, ref, detail: _write_sidecar(out, snapshot_id, kind, ref, detail, previous=previous_snapshot)
    document = build(collected, stats, now, include_tests, window_h, threshold_ms, test_threshold_ms,
                     snapshot_id=snapshot_id, sidecar_writer=writer)
    _retain_junit_history(document['findings'], previous.get('findings', []), collected,
                          parse_ts(document['generated_at']))
    close_lessons.merge_into(document['findings'], close_lessons.load(out))
    if deferred_projects is not None:
        current_ids = {row['finding_key'] for row in document['findings']}
        for row in previous.get('findings', []):
            project = (row.get('latest_evidence') or {}).get('project')
            if row.get('finding_key') not in current_ids and (project in deferred_projects or row.get('kind') == 'storage'):
                document['findings'].append({**row, 'manual_refresh_required': True})
        document['findings'].sort(key=_rank, reverse=True)
        for rank, row in enumerate(document['findings'], 1):
            row['rank'] = rank
    event_count = len(collected)
    del collected
    pruned = storage = None
    path = _write(out, document)
    _retire_snapshot(out, previous_snapshot)
    if config is not None:
        if prune_expired:
            pruned = retention.prune(config, out, now=now, home=home)
        storage = retention.report(config, out, home=home)
        document['storage'] = storage
        document['findings'].extend(retention.storage_findings(storage, document['generated_at']))
        for rank, finding in enumerate(document['findings'], 1):
            finding['rank'] = rank
        path = _write(out, document)
    findings = document['findings']
    return {'out': ref(path, 0)[:-2], 'findings': len(findings), 'total': len(findings),
            'active': sum(f['status'] == 'active' for f in findings),
            'by_status': dict(Counter(f['status'] for f in findings)),
            'by_kind': dict(Counter(f['kind'] for f in findings)),
            'by_project': dict(Counter(f['latest_evidence']['project'] for f in findings)),
            'excluded_test_events': sum(item.get('excluded_test', 0) for item in stats.values()),
            'mirrored_events': sum(item.get('mirrors', 0) for item in stats.values()),
            'include_tests': include_tests,
            'events': event_count, 'sources': len(stats),
            'bcl_jobs': stats.get('bcl_events', {'jobs': 0, 'covered': 0, 'coverage': '0/0', 'gaps': [], 'tokens': 0,
                                                 'incomplete': 0, 'failed_starts': 0}),
            'runtime_ms': int((time.perf_counter() - started) * 1000), 'peak_rss_mb': _peak_rss_mb(),
            'generated_at': document['generated_at'],
            **({'pruned': {k: pruned[k] for k in ('moved', 'bytes', 'capped') if k in pruned}}
               if pruned is not None else {}),
            **({'storage_bytes': storage['total_bytes'],
                'storage_over_threshold': [r['path'] for r in storage['paths'] if r['over_threshold']]}
               if storage is not None else {})}


def storage(config, out, dry_run=True, home=None):
    """Storage report plus a prune pass (dry run by default) without collecting."""
    return {'prune': retention.prune(config, out, dry_run=dry_run, home=home),
            'storage': retention.report(config, out, home=home)}


def parse_source(text):
    parts = text.split(':')
    if len(parts) < 3 or not parts[0] or not parts[-1]:
        raise ValueError('use --source TYPE:PATH:PROJECT')
    return {'type': parts[0], 'path': ':'.join(parts[1:-1]), 'project': parts[-1]}


def close_main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='developer-observability close',
                                     description='Close one finding with a required one-line fix or lesson (DO-31).')
    parser.add_argument('--finding', required=True, help='finding_key to close')
    parser.add_argument('--lesson', required=True, help='one-line fix or lesson; multi-line rejected')
    parser.add_argument('--out', help='collected findings directory')
    parser.add_argument('--config', help='read-only; never written')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    config = load_config(args.config)
    try:
        result = close_lessons.close(out_dir(config, args.out), args.finding, args.lesson)
    except ValueError as error:
        print(f'developer-observability close: {error}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result))
    else:
        state = 'closed' if result.get('updated_findings') else 'lesson recorded (finding not in current snapshot)'
        print(f"{state}: {result['finding_key']} — {result['lesson']}")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == 'close':
        return close_main(argv[1:])
    parser = argparse.ArgumentParser(prog='developer-observability collect', description=__doc__)
    parser.add_argument('--out')
    parser.add_argument('--source', action='append', default=[], help='TYPE:PATH:PROJECT; TYPE jsonl|textlog|junit|checklog|git|hygiene|qualification')
    parser.add_argument('--project-dir', action='append', default=[])
    parser.add_argument('--no-known', action='store_true',
                        help='skip auto-discovered known local sources: Samantha logs, origin-ci '
                             'runs, covered project checkouts, and Batched Change List state '
                             '(BCL_STATE_DIR or ~/.agents/state/batched-change-list). Keeps '
                             '--source, --project-dir, and config collector.sources. Does not '
                             'read Codex/Grok/Cursor session-usage stores.')
    parser.add_argument('--background', action='store_true',
                        help='scan background-safe sources; defer checkout and storage scans')
    parser.add_argument('--config', help='read-only; never written')
    parser.add_argument('--include-tests', action='store_true', help='count test-fixture and self-test sessions as real use')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--no-prune', action='store_true', help='skip 0.1.8 retention and storage findings')
    parser.add_argument('--preserve-files', action='store_true',
                        help='report storage findings without pruning plugin-owned files')
    parser.add_argument('--storage', action='store_true', help='report storage and a dry-run prune; no collect')
    parser.add_argument('--prune', action='store_true', help='with --storage: actually move expired files')
    args = parser.parse_args(argv)
    config = load_config(args.config)
    if args.storage:
        print(json.dumps(storage(config, out_dir(config, args.out), dry_run=not args.prune)))
        return 0
    try:
        if args.background and (args.source or args.project_dir):
            raise ValueError('explicit sources require a foreground scan')
        specs = configured_specs(config, not args.no_known, background=args.background) + [
            parse_source(s) for s in args.source
        ]
    except ValueError as error:
        print(f'developer-observability collect: {error}', file=sys.stderr)
        return 2
    specs += [{'type': 'project_dir', 'path': d} for d in args.project_dir]
    summary = collect(specs, out_dir(config, args.out), **analysis_settings(config, True if args.include_tests else None),
                      config=None if (args.no_prune or args.background) else config,
                      prune_expired=not args.preserve_files,
                      deferred_projects=_deferred_projects(config, not args.no_known) if args.background else None,
                      include_known=known_sources_enabled(config, not args.no_known))
    if args.json:
        print(json.dumps(summary))
    else:
        print(f"collected {summary['findings']} findings from {summary['events']} events in "
              f"{summary['runtime_ms']} ms -> {summary['out']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
