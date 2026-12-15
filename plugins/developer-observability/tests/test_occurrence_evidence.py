import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'runtime'))
from backend.inbox_ingest import _collector_triage
from backend.inbox_public import _projects_contract
from collector.analyze import Context, _finding


class OccurrenceEvidenceTests(unittest.TestCase):
    def test_latest_empty_error_is_described_without_borrowing_old_message(self):
        def event(ts, message, version):
            return {'project':'samantha', 'source':'activity', 'kind':'tool_error', 'step':'ledger_task',
                    'error':True, 'ts':ts, 'message':message, 'version':version, 'ref':str(ts)}
        events = [event(1, 'old error', '0.2.92'), event(2, '', '0.2.94')]
        result = _finding(Context(events, 3, 24, 1000), 'failure', 'app_error', ('samantha',), events, 'failed', 2)
        self.assertEqual(result['latest_evidence']['first_error_line'], 'Failure with an empty message')
        self.assertEqual(result['event_timeline'][0]['safe_evidence']['first_error_line'],
                         'Failure with an empty message')
        self.assertEqual(result['event_timeline'][0]['safe_evidence']['version'], '0.2.94')
        self.assertEqual(result['event_timeline'][1]['safe_evidence']['first_error_line'], 'old error')

    def test_project_rail_keeps_enrolled_projects_without_findings(self):
        self.assertEqual(_projects_contract([], None, ["likeminded", "samantha", "likeminded"]),
                         ["likeminded", "samantha"])
        self.assertEqual(_projects_contract([], "likeminded", ["likeminded", "samantha"]),
                         ["likeminded", "samantha"])

    def test_api_dependency_guidance_names_the_package_and_verification(self):
        latest = {'tool': 'api_test_dependencies', 'error_type': 'node_dependency_missing',
                  'first_error_line': 'Missing Node dependency: google-auth-library'}
        summary, next_step = _collector_triage({'latest_evidence': latest})
        self.assertIn('google-auth-library', summary)
        self.assertIn('npm ci', next_step)
        _, observed = _collector_triage({'latest_evidence': latest, 'source': 'likeminded:api-tests.jsonl'})
        self.assertIn('npm run test:api:observed', observed)
        self.assertIn('same checkout', observed)
        self.assertIn('npm run test:api', next_step)
        latest['first_error_line'] = 'Missing Node dependency: /private/path?token=secret'
        summary, next_step = _collector_triage({'latest_evidence': latest})
        self.assertNotIn('private', summary + next_step)
        self.assertNotIn('secret', summary + next_step)
        self.assertIn('npm run test:api', next_step)

    def test_validation_launch_guidance_is_actionable_without_raw_log_text(self):
        latest = {'tool': 'validation_api_start', 'first_error_line': 'raw private location'}
        for kind, hint in [
            ('validation_port_occupied', 'available validation port'),
            ('validation_store_owned', 'separate validation database'),
        ]:
            summary, next_step = _collector_triage({'latest_evidence': {**latest, 'error_type': kind}})
            self.assertTrue(summary)
            self.assertIn(hint, next_step)
            self.assertNotIn(latest['first_error_line'], summary + next_step)
        self.assertEqual(_collector_triage({'latest_evidence': latest}), ('', ''))


if __name__ == '__main__':
    unittest.main()
