"""`--no-known` must skip auto-discovered HOME sources, including BCL state."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'bin/developer-observability'
SESSION_MARKERS = (
    'sess-codex-fixture',
    'sess-grok-fixture',
    'sess-cursor-fixture',
    'sess-db-fixture',
    'gpt-fixture-model',
)


def _write_bcl(home):
    events = home / '.agents/state/batched-change-list/fixture-list/events'
    events.mkdir(parents=True)
    now = datetime.now(timezone.utc)
    start = (now - timedelta(minutes=2)).isoformat()
    finish = (now - timedelta(minutes=1)).isoformat()
    rows = [
        {'event': 'start', 'job_id': 'fixture-job', 'agent': 'Codex',
         'session': 'sess-bcl-fixture', 'at': start},
        {'event': 'finish', 'job_id': 'fixture-job', 'agent': 'Codex', 'repo': 'fixture-bcl-repo',
         'session': 'sess-bcl-fixture', 'at': finish,
         'tokens_source': 'stamp', 'tokens': {'input': 11, 'output': 7, 'total': 18}},
    ]
    (events / 'events.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))


def _write_session_usage(home):
    codex = home / '.codex/sessions/2026/12/28'
    codex.mkdir(parents=True)
    (codex / 'rollout-sess-codex-fixture.jsonl').write_text(
        json.dumps({'type': 'session_meta', 'payload': {'id': 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'}}) + '\n'
        + json.dumps({'type': 'turn_context', 'payload': {'model': 'gpt-fixture-model', 'effort': 'high'}}) + '\n'
    )
    grok = home / '.grok/sessions/sess-grok-fixture'
    grok.mkdir(parents=True)
    (grok / 'usage.json').write_text(json.dumps({'sessionId': 'sess-grok-fixture', 'totalTokens': 999}))
    (grok / 'summary.json').write_text(json.dumps({'sessionId': 'sess-grok-fixture'}))
    cursor = home / '.cursor/projects/fixture'
    cursor.mkdir(parents=True)
    (cursor / 'session.json').write_text(json.dumps({'sessionId': 'sess-cursor-fixture'}))
    db_dir = home / '.local/share/developer-observability'
    db_dir.mkdir(parents=True)
    db = sqlite3.connect(db_dir / 'task-usage.sqlite3')
    db.execute('CREATE TABLE task_usage (task_id TEXT, tokens INTEGER)')
    db.execute("INSERT INTO task_usage VALUES ('sess-db-fixture', 4242)")
    db.commit()
    db.close()


def _write_known_samantha(home):
    cache = home / '.cache/macos-cua'
    cache.mkdir(parents=True)
    (cache / 'samantha-activity.jsonl').write_text(json.dumps({
        'kind': 'startup', 'phase': 'ws', 'status': 'error',
        'detail': 'samantha-known-source-marker', 'ts': 1793700000,
    }) + '\n')


class NoKnownScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='devobs-no-known-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / 'home'
        self.home.mkdir()
        _write_bcl(self.home)
        _write_session_usage(self.home)
        _write_known_samantha(self.home)
        self.source = self.tmp / 'explicit.jsonl'
        self.source.write_text(json.dumps({
            'kind': 'startup', 'phase': 'ws', 'status': 'error',
            'detail': 'explicit-source-marker', 'ts': 1793700000,
        }) + '\n')

    def env(self):
        env = {key: value for key, value in os.environ.items()
               if key not in {'BCL_STATE_DIR', 'OBSERVABILITY_CONFIG', 'GROK_HOME', 'OBSERVABILITY_HOME'}}
        env['HOME'] = str(self.home)
        env['OBSERVABILITY_PYTHON'] = sys.executable
        return env

    def collect(self, name, extra):
        out = self.home / name
        cmd = [str(CLI), 'collect', '--json', '--no-prune', '--out', str(out),
               '--config', str(self.home / 'missing-config.json'),
               '--source', f'jsonl:{self.source}:fixture', *extra]
        run = subprocess.run(cmd, env=self.env(), capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        summary = json.loads(run.stdout)
        document = json.loads((out / 'findings.json').read_text())
        blob = run.stdout + json.dumps(document)
        return summary, document, blob

    def test_help_states_exact_no_known_scope(self):
        run = subprocess.run([str(CLI), 'collect', '--help'], env=self.env(),
                             capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        help_text = ' '.join(run.stdout.split())
        self.assertIn('--no-known', help_text)
        self.assertIn('Samantha logs', help_text)
        self.assertIn('origin-ci', help_text)
        self.assertIn('covered project checkouts', help_text)
        self.assertIn('Batched Change List state', help_text)
        self.assertIn('BCL_STATE_DIR', help_text)
        self.assertIn('collector.sources', help_text)

    def test_no_known_excludes_bcl_and_session_usage_from_temp_home(self):
        summary, document, blob = self.collect('out-no-known', ['--no-known'])
        self.assertEqual(summary['bcl_jobs']['jobs'], 0)
        self.assertFalse(summary['bcl_jobs'].get('read'))
        self.assertNotIn('bcl_events', document.get('coverage') or {})
        self.assertNotIn('bcl_events', document.get('collector_stats') or {})
        self.assertNotIn('fixture-bcl-repo', blob)
        self.assertNotIn('samantha-known-source-marker', blob)
        self.assertIn('explicit-source-marker', blob)
        for marker in SESSION_MARKERS:
            self.assertNotIn(marker, blob)

    def test_default_collect_includes_bcl_from_temp_home(self):
        summary, document, blob = self.collect('out-known', [])
        self.assertEqual(summary['bcl_jobs']['jobs'], 1)
        self.assertEqual(summary['bcl_jobs']['tokens'], 18)
        self.assertTrue(summary['bcl_jobs']['read'])
        self.assertEqual((document.get('coverage') or {}).get('bcl_events'), 'fresh')
        self.assertIn('fixture-bcl-repo', blob)
        self.assertIn('samantha-known-source-marker', blob)
        self.assertIn('explicit-source-marker', blob)
        for marker in SESSION_MARKERS:
            self.assertNotIn(marker, blob)


if __name__ == '__main__':
    unittest.main()
