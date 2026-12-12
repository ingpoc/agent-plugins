"""DO-31: closing a finding requires a one-line fix or lesson; covered projects exclude ORN."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'runtime'))
from collector.analyze import apply_close, close_lesson_text, gate_recovered_status, require_close_lesson  # noqa: E402
from collector import close_lessons  # noqa: E402
from collector.sources import COVERED_PROJECTS, EXCLUDED_PROJECTS, covered_project_dirs, known_sources  # noqa: E402
from collector.cli import close_main  # noqa: E402
import configure  # noqa: E402


class CloseLessonBehaviorTests(unittest.TestCase):
    def test_recovered_without_lesson_stays_open(self):
        finding = {'finding_key': 'col-a', 'status': 'recovered', 'headline': 'x'}
        gated = gate_recovered_status(dict(finding), recent=True)
        self.assertEqual(gated['status'], 'active')
        self.assertEqual(gated['close_blocked'], 'missing_lesson')
        gated = gate_recovered_status(dict(finding), recent=False)
        self.assertEqual(gated['status'], 'stale')

    def test_recovered_with_generated_fix_stays_recovered(self):
        finding = {'finding_key': 'col-b', 'status': 'recovered',
                   'fix': 'Profile and shorten the named test or split it (p95 90000 ms over 6 runs).'}
        self.assertEqual(gate_recovered_status(dict(finding))['status'], 'recovered')
        self.assertTrue(close_lesson_text(finding))

    def test_close_rejects_empty_and_multiline(self):
        for bad in ('', '  ', 'line1\nline2', 'a\rb'):
            with self.assertRaises(ValueError) as ctx:
                require_close_lesson(bad)
            self.assertIn('close_requires_lesson', str(ctx.exception))

    def test_close_with_one_line_lesson_marks_recovered(self):
        finding = {'finding_key': 'col-c', 'status': 'active'}
        apply_close(finding, '  Restart the mic preflight after granting input access.  ')
        self.assertEqual(finding['status'], 'recovered')
        self.assertEqual(finding['lesson'], 'Restart the mic preflight after granting input access.')
        self.assertEqual(finding['fix'], finding['lesson'])

    def test_close_cli_persists_lesson_and_updates_snapshot(self):
        tmp = Path(tempfile.mkdtemp(prefix='devobs-close-'))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        out = tmp / 'collected'
        out.mkdir()
        finding = {'finding_key': 'col-d', 'status': 'stale', 'headline': 'boom',
                   'latest_evidence': {'project': 'samantha'}}
        (out / 'findings.json').write_text(json.dumps({'findings': [finding], 'snapshot_id': 'x'}))
        code = close_main(['--finding', 'col-d', '--lesson', 'Fix the root mic permission',
                           '--out', str(out), '--json'])
        self.assertEqual(code, 0)
        stored = close_lessons.load(out)
        self.assertEqual(stored['col-d'], 'Fix the root mic permission')
        row = json.loads((out / 'findings.json').read_text())['findings'][0]
        self.assertEqual(row['status'], 'recovered')
        self.assertEqual(row['lesson'], 'Fix the root mic permission')
        # Empty lesson rejected
        self.assertEqual(close_main(['--finding', 'col-d', '--lesson', '', '--out', str(out)]), 2)

    def test_merge_applies_stored_lesson_without_fabricating(self):
        findings = [
            {'finding_key': 'col-e', 'status': 'recovered', 'close_blocked': 'missing_lesson'},
            {'finding_key': 'col-f', 'status': 'recovered'},
        ]
        close_lessons.merge_into(findings, {'col-e': 'Known fix: reset the audio device.'})
        self.assertEqual(findings[0]['status'], 'recovered')
        self.assertEqual(findings[0]['lesson'], 'Known fix: reset the audio device.')
        self.assertEqual(findings[1]['status'], 'stale')
        self.assertIsNone(findings[1].get('lesson'))


class CoveredProjectTests(unittest.TestCase):
    def test_default_config_covers_three_apps_and_excludes_orn(self):
        projects = configure.default_config()['projects']
        self.assertEqual(set(projects), {'brandgpt', 'hisab-pune', 'aadhaarchain'})
        self.assertTrue(EXCLUDED_PROJECTS.isdisjoint(projects))
        self.assertEqual({row[0] for row in COVERED_PROJECTS}, set(projects))

    def test_known_sources_include_covered_dirs_not_orn(self):
        home = Path(tempfile.mkdtemp(prefix='devobs-cover-'))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        apps = home / 'Documents/remote-claude/active/apps'
        for name in ('BrandGPT', 'hisab-pune', 'AadhaarChainWorkspace', 'open-resource-network'):
            (apps / name).mkdir(parents=True)
        (home / '.agents').mkdir()
        (home / '.agents/machine.toml').write_text(
            'checkout_root = "~/Documents/remote-claude/active/apps"\n')
        with patch.dict(os.environ, {'HOME': str(home)}):
            dirs = covered_project_dirs(home)
            specs = known_sources(home)
        ids = {row['project'] for row in dirs}
        self.assertEqual(ids, {'brandgpt', 'hisab-pune', 'aadhaarchain'})
        self.assertNotIn('open-resource-network', ids)
        self.assertTrue(all(Path(row['path']).is_dir() for row in dirs))
        self.assertTrue(any(s.get('project') == 'brandgpt' for s in specs))
        self.assertFalse(any(s.get('project') == 'open-resource-network' for s in specs))


if __name__ == '__main__':
    unittest.main()
