"""One install step writes a portable default config once and never overwrites it."""
import json
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'runtime'))
import configure  # noqa: E402


class InstallTests(unittest.TestCase):
    def run_py(self, script, *args, home):
        env = {**os.environ, 'HOME': str(home)}
        env.pop('OBSERVABILITY_CONFIG', None)
        return subprocess.run([sys.executable, str(ROOT / 'runtime' / script), *args], env=env,
                              capture_output=True, text=True, check=False)

    def test_default_config_written_once_without_absolute_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / '.config/developer-observability/config.json'
            env_home = {**os.environ, 'HOME': str(home), 'DEVOBS_SKIP_LAUNCHCTL': '1'}
            env_home.pop('OBSERVABILITY_CONFIG', None)
            first = subprocess.run(
                [sys.executable, str(ROOT / 'runtime' / 'install.py'), '--skip-deps', '--config', str(cfg)],
                env=env_home, capture_output=True, text=True, check=False)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn('Wrote default config', first.stdout)
            self.assertIn('Installed twice-hourly collect schedule', first.stdout)
            self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(cfg.parent.stat().st_mode), 0o700)
            text = cfg.read_text()
            self.assertNotIn(str(home), text)
            data = json.loads(text)
            self.assertEqual((data['runtime'], data['decider_script'], data['discover_projects']),
                             (configure.DEFAULT_DATA, None, True))
            self.assertEqual(set(data['projects']), set(configure.DEFAULT_PROJECTS))
            self.assertNotIn('open-resource-network', data['projects'])
            for key in ('brandgpt', 'hisab-pune', 'aadhaarchain'):
                self.assertIn(key, data['projects'])
            self.assertTrue((home / '.local/share/developer-observability/data').is_dir())
            plist = home / 'Library/LaunchAgents/com.ingpoc.developer-observability.collect.plist'
            self.assertTrue(plist.is_file(), first.stdout)
            body = plist.read_bytes()
            self.assertIn(b'com.ingpoc.developer-observability.collect', body)
            self.assertIn(b'collect', body)
            job = plistlib.loads(body)
            self.assertEqual(job['StartCalendarInterval'], [{'Minute': 10}, {'Minute': 40}])
            self.assertIn('--background', job['ProgramArguments'])
            second = subprocess.run(
                [sys.executable, str(ROOT / 'runtime' / 'install.py'), '--skip-deps', '--config', str(cfg)],
                env=env_home, capture_output=True, text=True, check=False)
            self.assertIn('Kept existing config', second.stdout)
            self.assertEqual(cfg.read_text(), text)
            refused = self.run_py('configure.py', '--config', str(cfg), home=home)
            self.assertEqual(refused.returncode, 1)
            self.assertEqual(cfg.read_text(), text)

    def test_skip_schedule_leaves_no_launch_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / '.config/developer-observability/config.json'
            env_home = {**os.environ, 'HOME': str(home), 'DEVOBS_SKIP_LAUNCHCTL': '1'}
            env_home.pop('OBSERVABILITY_CONFIG', None)
            run = subprocess.run(
                [sys.executable, str(ROOT / 'runtime' / 'install.py'), '--skip-deps', '--skip-schedule',
                 '--config', str(cfg)],
                env=env_home, capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertNotIn('Installed twice-hourly collect schedule', run.stdout)
            self.assertFalse((home / 'Library/LaunchAgents/com.ingpoc.developer-observability.collect.plist').exists())

    def test_print_writes_nothing_and_projects_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'c.json'
            shown = self.run_py('configure.py', '--print', '--config', str(cfg), '--project', 'web,labels=web|site',
                                home=Path(tmp))
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertEqual(json.loads(shown.stdout)['projects']['web']['labels'], ['web', 'site'])
            self.assertFalse(cfg.exists())
        self.assertEqual(configure.parse_project('web,label=Web,labels=web|site'),
                         ('web', {'label': 'Web', 'labels': ['web', 'site'], 'owners': []}))
        for bad in ('Bad Id', 'ok,color=red'):
            with self.assertRaises(ValueError):
                configure.parse_project(bad)

    def test_register_log_extends_config_once_and_preserves_owner_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / 'collector.json'
            meta = {'label': 'Example App', 'owners': ['owner:sample'], 'labels': ['alias']}
            self.assertTrue(configure.write_config(cfg, {'projects': {'sample': meta}, 'other': 5,
                                                         'collector': {'known_sources': False}}))
            src = home / 'app logs' / 'new.jsonl'
            cmd = [str(ROOT / 'bin' / 'developer-observability'), 'register-log', 'sample', str(src),
                   '--config', str(cfg)]
            env = {**os.environ, 'HOME': str(home), 'OBSERVABILITY_PYTHON': sys.executable}
            one = subprocess.run(cmd, env=env, capture_output=True, text=True)
            self.assertEqual(one.returncode, 0, one.stderr)
            self.assertIn('Registered JSONL log', one.stdout)
            before = cfg.read_bytes()
            data = json.loads(before)
            self.assertEqual(data['projects']['sample'], meta)
            self.assertEqual(data['other'], 5)
            self.assertEqual(data['collector'], {'known_sources': False, 'sources': [
                {'type': 'jsonl', 'project': 'sample', 'path': '~/app logs/new.jsonl'},
            ]})
            self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o600)
            two = subprocess.run(cmd, env=env, capture_output=True, text=True)
            self.assertEqual(two.returncode, 0, two.stderr)
            self.assertIn('Already registered', two.stdout)
            for bad_project, bad_path in [('other', src), ('Bad Project', src), ('sample', Path('relative.jsonl')),
                                          ('sample', home)]:
                run = subprocess.run([*cmd[:2], bad_project, str(bad_path), *cmd[4:]], env=env,
                                     capture_output=True, text=True)
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(cfg.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
