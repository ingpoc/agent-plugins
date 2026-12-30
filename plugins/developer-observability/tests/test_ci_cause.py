"""Disposable evidence ingestion and bounded cause/v1 projection contracts."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

RUNTIME = Path(__file__).resolve().parents[1] / 'runtime'
sys.path.insert(0, str(RUNTIME))
from collector import ci_evidence
from collector.sources import iter_checklog
from collector.analyze import build
from backend.observability_api import ObservabilityAPI
from server import cause_result

PHASE = 'swift plugins/agent-computer-use/skills/macos-cua/service'
TEST = 'CUAServiceTests.CursorOverlayVisibilityTests.testMethodRouterRefusesForcedHitTestMiss'
FILE = 'plugins/agent-computer-use/skills/macos-cua/service/Tests/CUAServiceTests/CursorOverlayTests.swift'
HEAD = '5905e49a8135e538db1adaf070705e12407068f4'
SOURCE = 'agent-plugins:origin-ci'
PROJECT = 'agent-plugins'
SUMMARY = {'pr': 210, 'head': HEAD, 'attempt': 'reuse-attempt', 'conclusion': 'failure'}
ASSERTION = (f'/fixture/{FILE}:269: error: -[CUAServiceTests.CursorOverlayVisibilityTests '
             'testMethodRouterRefusesForcedHitTestMiss] : XCTAssertEqual failed: ("Optional(-32002)") '
             'is not equal to ("Optional(-32010)") - JSONRPCResponse(error: Optional(CUAService.RPCError(code: -32002, '
             'message: "Pinned AX window 44369 not found; refusing fallback to focused/first window")))\n')
ASSERTION2 = (f'/fixture/{FILE}:270: error: -[CUAServiceTests.CursorOverlayVisibilityTests '
              'testMethodRouterRefusesForcedHitTestMiss] : XCTAssertTrue failed - Pinned AX window 44369 not found; '
              'refusing fallback to focused/first window\n')
BLOCK = f'test {PHASE} (116.2s, exit 1)\n' + ASSERTION + ASSERTION2
MIRROR = BLOCK + f'check: ran 2 test processes\nfailed-detail:\n--- test {PHASE} ---\n' + ASSERTION + ASSERTION2 + f'failed: test {PHASE} (exit 1)\n'


class CICauseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.stats = {}
        self.events = []
        self.n = 0

    def runlog(self, body=MIRROR, summary=SUMMARY, source=SOURCE):
        self.n += 1
        path = self.root / f'run-{self.n}'
        path.mkdir()
        (path / 'check.log').write_text(body)
        if summary is not None:
            (path / 'summary.json').write_text(json.dumps(summary))
        events = list(iter_checklog(path, PROJECT, source, self.stats))
        self.events.extend(events)
        return events

    def findings(self):
        return build(self.events, self.stats)['findings']

    def api(self):
        out = self.root / 'collected'
        out.mkdir(exist_ok=True)

        def write_sidecar(kind, key, data):
            name = f'{kind}-{key}.json'
            (out / name).write_text(json.dumps(data))
            return name

        doc = build(self.events, self.stats, snapshot_id='fixture', sidecar_writer=write_sidecar)
        (out / 'findings.json').write_text(json.dumps(doc))
        return ObservabilityAPI(self.root / 'runtime', {PROJECT: {'owners': ['owner:' + PROJECT]},
                                                        'other': {'owners': ['owner:other']}}, None, collected=out)

    def test_exact_mirrored_assertions_one_execution(self):
        events = self.runlog()
        tests = [e for e in events if e.get('ci_proof')]
        self.assertEqual(len(tests), 1)
        proof = tests[0]['ci_proof']
        self.assertEqual((proof['expected'], proof['got'], proof['test'], proof['location']),
                         ('-32010', '-32002', TEST, FILE + ':269'))
        self.assertEqual(proof['assertion_count'], 2)
        self.assertEqual(sum(e['mirror'] for e in events), 2)
        failures = [f for f in self.findings() if f['kind'] == 'failure']
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]['failed_attempt_count'], 1)
        self.assertEqual(failures[0]['ci_evidence'][0]['identity']['head'], HEAD)

    def test_cross_head_same_attempt_never_merges_or_recovers(self):
        failed = self.runlog()
        passed = self.runlog(f'test {PHASE} (1.0s, exit 0)\n',
                             {**SUMMARY, 'pr': 211, 'head': 'b' * 40, 'conclusion': 'success'})
        refs = {e['run_ref'] for e in self.events}
        self.assertEqual(len(refs), 2)
        api = self.api()
        rows = api.tasks(PROJECT)['tasks']
        self.assertEqual(len(rows), 2)
        self.assertEqual({r['outcome'] for r in rows}, {'failure', 'success'})
        failure = api.cause(PROJECT, run_ref=failed[0]['run_ref'])
        self.assertEqual(failure['run']['head'], HEAD)
        self.assertEqual(failure['verification'], 'not_assessed')
        self.assertEqual(api.cause(PROJECT, run_ref=passed[0]['run_ref'])['status'], 'gap')
        old = hashlib.sha256(SUMMARY['attempt'].encode()).hexdigest()[:24]
        self.assertEqual(api.cause(PROJECT, run_ref=old)['gap'], 'ambiguous_run_ref')
        self.assertEqual(api.task(PROJECT, old)['gap']['code'], 'ambiguous_run_ref')

    def test_legacy_alias_one_exact_tuple_is_compatible(self):
        e = self.runlog()[0]
        old = hashlib.sha256(SUMMARY['attempt'].encode()).hexdigest()[:24]
        api = self.api()
        self.assertEqual(api.cause(PROJECT, run_ref=old)['run']['ref'], e['run_ref'])
        legacy_issue = next(f['ci_legacy_issue_ids'][0] for f in self.findings() if f.get('ci_evidence'))
        self.assertEqual(api.cause(PROJECT, issue_ids=[legacy_issue])['run']['ref'], e['run_ref'])
        self.assertEqual(api.inspect(PROJECT, legacy_issue)['issue']['issue_id'],
                         api.cause(PROJECT)['issue'])
        self.assertEqual(api.diagnose(PROJECT, [legacy_issue], api.cause(PROJECT)['snapshot'])['count'], 1)

    def test_producer_attempt_exposed_only_when_typed_and_safe(self):
        typed = 'ci-' + HEAD[:12] + '-1234567890123'
        event = self.runlog(summary={**SUMMARY, 'attempt': typed})[0]
        self.assertEqual(event['ci_identity']['attempt'], typed)
        self.assertEqual(self.api().cause(PROJECT)['run']['attempt'], typed)
        other = 'ci-' + 'a' * 12 + '-1234567890123'
        event = self.runlog(summary={**SUMMARY, 'attempt': other})[0]
        self.assertEqual(event['ci_identity']['attempt'], 'unknown')
        self.assertNotIn(other, json.dumps(event['ci_identity']))

    def test_distinct_attempt_and_source(self):
        self.runlog()
        self.runlog(summary={**SUMMARY, 'attempt': 'another-attempt'})
        self.runlog(source=PROJECT + ':another-ci')
        self.assertEqual(len({e['run_ref'] for e in self.events}), 3)
        failure = [f for f in self.findings() if f['kind'] == 'failure']
        self.assertEqual(sorted(f['failed_attempt_count'] for f in failure), [1, 2])

    def test_missing_invalid_or_conflicting_identity_fails_closed(self):
        cases = [None, {**SUMMARY, 'pr': True}, {**SUMMARY, 'pr': 0},
                 {**SUMMARY, 'pr': -1}, {**SUMMARY, 'pr': '210'},
                 {**SUMMARY, 'head': 'a' * 39}, {**SUMMARY, 'head': 'a' * 41},
                 {**SUMMARY, 'head': 'z' * 40}, {**SUMMARY, 'attempt': ''},
                 {**SUMMARY, 'attempt': 17}, {**SUMMARY, 'attempt': 'a' * 513}]
        for summary in cases:
            with self.subTest(summary=summary):
                events = self.runlog(summary=summary)
                self.assertTrue(all(not e.get('ci_identity') and not e.get('run_ref') and not e.get('ci_proof')
                                    for e in events))
        for marker in ('pr=211', 'head=' + 'b' * 40, 'attempt=another', 'run_id=another'):
            events = self.runlog(marker + '\n' + MIRROR)
            self.assertTrue(all(not e.get('ci_identity') and not e.get('build') for e in events))
        events = self.runlog('check_id=distinct-check\n' + MIRROR)
        self.assertTrue(any(e.get('ci_proof') for e in events))

    def test_phase_boundary_not_inferred(self):
        for body in (ASSERTION + f'test {PHASE} (1.0s, exit 1)\n',
                     BLOCK.split(ASSERTION)[0] + 'test another.py (1.0s, exit 0)\n' + ASSERTION,
                     f'--- test {PHASE} ---\n' + ASSERTION + f'failed: test {PHASE} (exit 1)\n'):
            self.assertFalse(any(e.get('ci_proof') for e in self.runlog(body)))
        # Tail retains explicit failed-detail runner block and final phase status.
        events = self.runlog(f'failed-detail:\n--- test {PHASE} ---\n' + ASSERTION +
                             f'failed: test {PHASE} (exit 1)\n')
        self.assertTrue(any(e.get('ci_proof') for e in events))

    def test_distinct_tests_ambiguous_run(self):
        second = ASSERTION.replace('testMethodRouterRefusesForcedHitTestMiss', 'testOther')
        events = self.runlog(BLOCK + second)
        api = self.api()
        result = api.cause(PROJECT, run_ref=events[0]['run_ref'])
        self.assertEqual(result['gap'], 'ambiguous_run')
        self.assertEqual(result['choices'], 2)
        precise = api.cause(PROJECT, issue_ids=[next(f['finding_key'] for f in self.findings()
            if f.get('ci_evidence') and f['ci_evidence'][0]['proof']['test'] == TEST)])
        self.assertEqual(precise['test'], TEST)

    def test_same_identity_contradictory_copies_not_verified(self):
        self.runlog()
        self.runlog(f'test {PHASE} (1.0s, exit 0)\n', {**SUMMARY, 'conclusion': 'success'})
        self.assertFalse(any(f.get('ci_evidence') for f in self.findings()))
        self.assertEqual(self.api().tasks(PROJECT)['total'], 0)

    def test_scope_snapshot_and_exact_wire(self):
        self.runlog()
        api = self.api()
        data = api.cause(PROJECT)
        self.assertEqual(data['test'], TEST)
        self.assertEqual(data['expected'], '-32010')
        self.assertEqual(data['got'], '-32002')
        self.assertEqual(data['cause'], 'not_proven')
        with self.assertRaisesRegex(ValueError, 'issue_not_in_project'):
            api.cause('other', issue_ids=[data['issue']])
        with self.assertRaisesRegex(ValueError, 'snapshot_changed'):
            api.cause(PROJECT, snapshot_id='stale')
        for delivery in ('structured', 'text'):
            result = cause_result(data, delivery)
            wire = json.dumps({'jsonrpc': '2.0', 'id': 3, 'result': json.loads(
                result.model_dump_json(by_alias=True, exclude_none=True))},
                ensure_ascii=False, separators=(',', ':')).encode()
            self.assertLessEqual(len(wire), 1500)
            projection = result.structured_content if delivery == 'structured' else json.loads(result.content[0].text)
            self.assertEqual(projection['run']['head'], HEAD)
            self.assertEqual(projection['test'], TEST)
            self.assertEqual(projection['expected'], '-32010')
            self.assertEqual(projection['got'], '-32002')
            self.assertIn('Pinned AX window', projection['observed'])
            self.assertIn('exact', projection['verify'].lower())
            self.assertEqual(wire.count(HEAD.encode()), 1)

    def test_old_snapshot_gap_and_ambiguous_legacy_issue(self):
        self.runlog(summary=None)
        api = self.api()
        self.assertEqual(api.cause(PROJECT)['gap'], 'exact_ci_evidence_unavailable')
        self.assertIn('brief', api.diagnose(PROJECT))
        self.events.clear()
        self.runlog()
        self.runlog(summary={**SUMMARY, 'pr': 211, 'head': 'b' * 40})
        api = self.api()
        legacy_issue = next(f['ci_legacy_issue_ids'][0] for f in self.findings() if f.get('ci_evidence'))
        self.assertEqual(api.cause(PROJECT, issue_ids=[legacy_issue])['gap'], 'ambiguous_run')
        with self.assertRaisesRegex(ValueError, 'ambiguous_issue_ref'):
            api.inspect(PROJECT, legacy_issue)
        with self.assertRaisesRegex(ValueError, 'ambiguous_issue_ref'):
            api.diagnose(PROJECT, [legacy_issue], api.cause(PROJECT)['snapshot'])

    def test_duplicate_tuple_copy_and_changed_assertion(self):
        self.runlog()
        self.runlog(MIRROR.replace('44369', '49300'))
        failures = [f for f in self.findings() if f.get('ci_evidence')]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]['failed_attempt_count'], 1)
        self.assertEqual(len(failures[0]['ci_evidence']), 1)
        self.runlog(MIRROR.replace('-32002', '-32003'))
        self.assertFalse(any(f.get('ci_evidence') for f in self.findings()))

    def test_invalid_json_and_long_assertions(self):
        self.n += 1
        path = self.root / f'run-{self.n}'
        path.mkdir()
        (path / 'summary.json').write_text('{bad JSON')
        (path / 'check.log').write_text(MIRROR)
        self.assertTrue(all(not e.get('ci_identity') for e in iter_checklog(path, PROJECT, SOURCE, self.stats)))
        body = f'test {PHASE} (1.0s, exit 1)\n' + ''.join(
            ASSERTION.replace('-32002', str(-30000 - i)) for i in range(20))
        proof = next(e['ci_proof'] for e in self.runlog(body) if e.get('ci_proof'))
        self.assertIsNone(proof['assertion_count'])

    def test_success_summary_with_failed_log_conflicts_and_poisoned_copy(self):
        contradictory = self.runlog(MIRROR, {**SUMMARY, 'conclusion': 'success'})
        self.assertTrue(all(not e.get('ci_identity') and not e.get('ci_proof') for e in contradictory))
        self.assertTrue(any(e.get('ci_identity_gap') == 'conflicting_summary_log' for e in contradictory))
        self.assertFalse(any(f.get('ci_evidence') for f in self.findings()))
        self.runlog(MIRROR, SUMMARY)
        self.assertFalse(any(f.get('ci_evidence') for f in self.findings()))
        self.assertEqual(self.api().tasks(PROJECT)['total'], 0)

    def test_run_selector_reports_uncovered_generic_failure(self):
        events = self.runlog(BLOCK + 'test scripts/other_runtime.py (1.0s, exit 1)\n'
                             'failed: test scripts/other_runtime.py (exit 1)\n')
        api = self.api()
        result = api.cause(PROJECT, run_ref=events[0]['run_ref'])
        self.assertEqual(result['gap'], 'run_failure_coverage_incomplete')
        self.assertEqual(result['known_tests'], 1)
        self.assertEqual(result['unresolved_failures'], 1)
        issue = result['issue']
        precise = api.cause(PROJECT, issue_ids=[issue], run_ref=events[0]['run_ref'])
        self.assertEqual(precise['test'], TEST)
        self.assertEqual(precise['unresolved_failures'], 1)
        # Generic-only copy of a different failed phase on the same exact run.
        self.events.clear()
        self.runlog(BLOCK)
        self.runlog('test scripts/other_runtime.py (1.0s, exit 1)\n')
        self.assertEqual(self.api().cause(PROJECT, run_ref=events[0]['run_ref'])['gap'],
                         'run_failure_coverage_incomplete')

    def test_equality_grammar_roles_and_sensitive_scalars(self):
        def proof(line):
            events = self.runlog(f'test {PHASE} (1.0s, exit 1)\n' + line)
            return next(e['ci_proof'] for e in events if e.get('ci_proof'))
        generic = ASSERTION.replace(' - JSONRPCResponse', ' - arbitrary evidence JSONRPCResponse',
                                    1)
        g = proof(generic)
        self.assertEqual((g['expected'], g['got']), ('unknown', 'unknown'))
        self.assertEqual(g['operands'], ['-32002', '-32010'])
        malformed = proof(ASSERTION.replace('Optional(-32002)', 'Optional(-32002'))
        self.assertEqual((malformed['expected'], malformed['got']), ('unknown', 'unknown'))
        self.assertNotIn('operands', malformed)
        swapped = proof(ASSERTION.replace('Optional(-32002)', 'Optional(-32010)').replace(
            'is not equal to ("Optional(-32010)")', 'is not equal to ("Optional(-32002)")'))
        self.assertEqual((swapped['expected'], swapped['got']), ('-32010', '-32002'))
        sensitive = proof(ASSERTION.replace('Optional(-32002)', 'Optional(123456789012)'))
        self.assertEqual(sensitive['operands'][0], 'unknown')
        self.assertNotIn('123456789012', json.dumps(sensitive))

    def test_same_fingerprint_at_distinct_lines_is_distinct_assertion(self):
        events = self.runlog(BLOCK + ASSERTION.replace(':269:', ':271:') +
                             'failed-detail:\n--- test ' + PHASE + ' ---\n' +
                             ASSERTION + ASSERTION.replace(':269:', ':271:'))
        proof = next(e['ci_proof'] for e in events if e.get('ci_proof'))
        self.assertEqual(proof['assertion_count'], 3)
        # Two copies of one immutable execution may retain different source
        # lines of the same assertion. Neither is an extra execution.
        self.events.clear()
        self.runlog(f'test {PHASE} (1.0s, exit 1)\n' + ASSERTION)
        self.runlog(f'test {PHASE} (1.0s, exit 1)\n' + ASSERTION.replace(':269:', ':271:'))
        f = next(f for f in self.findings() if f.get('ci_evidence'))
        self.assertEqual(f['failed_attempt_count'], 1)
        self.assertEqual(f['ci_evidence'][0]['proof']['assertion_count'], 2)

    def test_primary_proof_cannot_supersede_collector_or_substitute(self):
        self.runlog()
        api = self.api()
        cause = api.cause(PROJECT)
        source = json.loads((self.root / 'collected' / 'findings.json').read_text())
        original = next(f for f in source['findings'] if f.get('ci_evidence'))
        forged = json.loads(json.dumps(original))
        forged['ci_evidence'][0]['proof']['got'] = '-32099'
        primary = self.root / 'runtime'
        primary.mkdir()
        doc = {**source, 'findings': [forged]}
        (primary / 'findings.json').write_text(json.dumps(doc))
        self.assertEqual(api.cause(PROJECT, issue_ids=[cause['issue']])['gap'],
                         'conflicting_collector_provenance')
        legacy = original['ci_legacy_issue_ids'][0]
        with self.assertRaisesRegex(ValueError, 'ambiguous_issue_ref'):
            api.inspect(PROJECT, legacy)
        # Primary-only receipt cannot manufacture prepared collector proof.
        (self.root / 'collected' / 'findings.json').unlink()
        self.assertEqual(api.cause(PROJECT, issue_ids=[cause['issue']])['gap'],
                         'collector_provenance_missing')

    def test_phase_status_conflicts_within_and_across_copies(self):
        passed = f'test {PHASE} (1.0s, exit 0)\n'
        detail = f'failed-detail:\n--- test {PHASE} ---\n' + ASSERTION + f'failed: test {PHASE} (exit 1)\n'
        for body in (passed + detail, detail + passed,
                     BLOCK + passed, f'failed: test {PHASE} (exit 0)\n' + detail,
                     f'failed: test {PHASE} (exit 00)\n' + detail,
                     f'test {PHASE} (1.0s, exit 999)\n' + detail):
            with self.subTest(body=body[:80]):
                self.events.clear()
                events = self.runlog(body)
                self.assertTrue(all(not e.get('ci_identity') and not e.get('ci_proof') for e in events))
                self.assertTrue(any(e.get('ci_identity_gap') == 'conflicting_phase_receipts' for e in events))
                self.assertFalse(any(f.get('ci_evidence') for f in self.findings()))
        # Same declared overall failure but contradictory exact phase receipts
        # across copies. No summary-conclusion mismatch is needed to catch it.
        for first, second in ((passed, detail), (detail, passed), (BLOCK, passed),
                              (passed, f'failed-detail:\n--- test {PHASE} ---\n')):
            with self.subTest(first=first[:40], second=second[:40]):
                self.events.clear()
                self.runlog(first)
                self.runlog(second)
                findings = self.findings()
                self.assertFalse(any(f.get('ci_evidence') for f in findings))
                self.assertTrue(any(f.get('ci_evidence_gap') == 'conflicting_phase_receipts'
                                    for f in findings))
                self.assertEqual(self.api().tasks(PROJECT)['total'], 0)
        # A different phase, source, head or immutable attempt is not a conflict.
        for extra, summary, source in (
            ('test other.py (1.0s, exit 0)\n', SUMMARY, SOURCE),
            (passed, {**SUMMARY, 'head': 'b' * 40}, SOURCE),
            (passed, {**SUMMARY, 'attempt': 'different-attempt'}, SOURCE),
            (passed, SUMMARY, PROJECT + ':another-ci')):
            self.events.clear()
            self.runlog(BLOCK, {**SUMMARY, 'phases': {PHASE: 100}})
            self.runlog(extra, summary, source)
            self.assertTrue(any(f.get('ci_evidence') for f in self.findings()))
        # An empty receipt cannot verify a task, but its declared conclusion
        # still conflicts with a failed copy of the very same run.
        self.events.clear()
        self.runlog('', {**SUMMARY, 'conclusion': 'success'})
        self.assertEqual(self.api().tasks(PROJECT)['tasks'][0]['outcome'], 'unknown')
        self.runlog(BLOCK)
        self.assertFalse(any(f.get('ci_evidence') for f in self.findings()))
        self.assertEqual(self.api().tasks(PROJECT)['total'], 0)

    def test_persisted_proof_and_event_privacy_adversarial_matrix(self):
        # Inspect normalized events AND prepared findings, before MCP projection.
        for digits in ('12345678901234567890', '4294967296', '000000001', '0', '9' * 5000):
            with self.subTest(window_length=len(digits), prefix=digits[:10]):
                self.events.clear()
                events = self.runlog(f'test {PHASE} (1.0s, exit 1)\n' + ASSERTION.replace('44369', digits))
                proof = next(e['ci_proof'] for e in events if e.get('ci_proof'))
                self.assertNotIn('Pinned AX window ' + digits + ' not found', proof['observed'])
                blob = json.dumps([events, self.findings()])
                self.assertNotIn('Pinned AX window ' + digits + ' not found', blob)
                if len(digits) >= 10:
                    self.assertNotIn(digits, blob)
        for digits in ('1', '4294967295'):
            self.events.clear()
            events = self.runlog(f'test {PHASE} (1.0s, exit 1)\n' + ASSERTION.replace('44369', digits))
            proof = next(e['ci_proof'] for e in events if e.get('ci_proof'))
            self.assertIn('Pinned AX window ' + digits + ' not found', proof['observed'])
        sentinel = 'SENTINEL_SECRET_PATH_private7492'
        bodies = [
            (f'test {PHASE} (1.0s, exit 1)\n' +
             ASSERTION.replace('Optional(-32002)', 'Optional(123456789012)'), '123456789012'),
            (f'test {PHASE} (1.0s, exit 1)\n' + ASSERTION.replace('testMethodRouterRefusesForcedHitTestMiss', sentinel),
             sentinel),
            (f'test {PHASE} (1.0s, exit 1)\n' + ASSERTION.replace('plugins/', 'plugins/' + sentinel + '/'),
             sentinel),
            (f'test swift plugins/{sentinel} (1.0s, exit 1)\n' + ASSERTION, sentinel),
            (f'test {PHASE} (1.0s, exit 1)\n' + ASSERTION.replace('Pinned AX window 44369 not found; refusing fallback to focused/first window',
              'Bearer sk-privateBearer123456789 user@example.invalid ' + sentinel), 'sk-privateBearer123456789'),
            (f'test swift plugins/{"漢" * 400} (1.0s, exit 1)\n' + ASSERTION, '漢' * 100),
        ]
        for body, private in bodies:
            with self.subTest(private_length=len(private)):
                self.events.clear()
                events = self.runlog(body)
                blob = json.dumps([events, self.findings()], ensure_ascii=False)
                self.assertNotIn(private, blob)
                for event in events:
                    if proof := event.get('ci_proof'):
                        self.assertLessEqual(len(proof['observed']), 160)
                        self.assertLessEqual(len(proof['test']), 256)
                        self.assertLessEqual(len(proof['phase']), 256)
                        self.assertRegex(proof['fingerprint'], r'^[0-9a-f]{64}$')
        self.events.clear()
        private_attempt = 'sk-secretAttempt123456789'
        events = self.runlog(summary={**SUMMARY, 'attempt': private_attempt})
        self.assertNotIn(private_attempt, json.dumps([events, self.findings()]))
        self.assertTrue(any(e.get('ci_identity', {}).get('attempt') == 'unknown' for e in events))
        events = self.runlog(source=PROJECT + ':' + sentinel)
        self.assertTrue(all(not e.get('ci_identity') and not e.get('ci_proof') for e in events))

    def test_old_or_oversized_payload_and_redaction(self):
        self.runlog()
        api = self.api()
        data = api.cause(PROJECT)
        for variant in ({**data, 'test': '漢🧠"' * 1000}, {**data, 'run': {'head': 'x' * 2000}}):
            for profile in ('structured', 'text'):
                result = cause_result(variant, profile)
                payload = result.structured_content if profile == 'structured' else json.loads(result.content[0].text)
                self.assertEqual(payload['gap'], 'identity_overflow')
                self.assertLess(len(result.model_dump_json(exclude_none=True).encode()), 1421)
        events = self.runlog(f'test {PHASE} (1.0s, exit 1)\n' +
                             ASSERTION.replace('Optional(-32002)', 'token=fixture-secret-1234567'))
        proof = next(e['ci_proof'] for e in events if e.get('ci_proof'))
        self.assertEqual(proof['got'], 'unknown')
        self.assertNotIn('fixture-secret-1234567', json.dumps(proof))

    @staticmethod
    def python_log(*, phase='plugins/agent-computer-use/skills/macos-cua/tests/test_gate_hygiene.py',
                   module='test_gate_hygiene', klass='ReleaseHygieneTests',
                   method='test_linked_worktree_filters_real_scanner_findings_by_owning_clone',
                   expression='self.assertTrue(any(item == f"{other}: 1 dirty file(s) remain in place" for item in local_row["items"]))',
                   observed='AssertionError: False is not true', file=None, count='failures=1',
                   before=None, after=None, echo=True):
        banner = f'FAIL: {method} ({module}.{klass}.{method})'
        block = ('=' * 70 + '\n' + banner + '\n' + '-' * 70 + '\n' +
                 'Traceback (most recent call last):\n' +
                 f'  File "{file or "/fixture/worktree/" + phase}", line 163, in {method}\n' +
                 '    ' + expression + '\n' + observed + '\n\n' +
                 '-' * 70 + '\nRan 9 tests in 0.525s\n\nFAILED (' + count + ')\n')
        return ((before if before is not None else f'test {phase} (0.5s, exit 1)\n') +
                'check: ran 237 test processes\nfailed-detail:\n' + f'--- test {phase} ---\n' +
                (banner + '\n' if echo else '') + block +
                (after if after is not None else f'failed: test {phase} (exit 1)\n'))

    def test_python_unittest_single_exact_truth_assertion(self):
        body = self.python_log()
        events = self.runlog(body)
        proof = next(e['ci_proof'] for e in events if e.get('ci_proof'))
        self.assertEqual(proof['test'], 'test_gate_hygiene.ReleaseHygieneTests.test_linked_worktree_filters_real_scanner_findings_by_owning_clone')
        self.assertEqual((proof['expected'], proof['got']), ('true', 'false'))
        self.assertEqual(proof['location'], 'plugins/agent-computer-use/skills/macos-cua/tests/test_gate_hygiene.py:163')
        self.assertEqual(body.splitlines()[proof['log_line'] - 1], 'AssertionError: False is not true')
        self.assertEqual(proof['assertion_count'], 1)
        self.assertTrue(proof['python_single_failure'])
        self.assertNotIn('self.assertTrue', json.dumps([events, self.findings()]))
        self.assertNotIn('/fixture/worktree/', json.dumps([events, self.findings()]))
        value = self.api().cause(PROJECT, run_ref=events[0]['run_ref'])
        self.assertEqual((value['status'], value['cause'], value['verification']), ('observed', 'not_proven', 'not_assessed'))
        self.assertEqual(value['file'], proof['location'])
        for profile in ('structured', 'text'):
            result = cause_result(value, profile)
            payload = result.structured_content if profile == 'structured' else json.loads(result.content[0].text)
            self.assertEqual(payload['status'], 'observed')
            self.assertLessEqual(len(result.model_dump_json(exclude_none=True).encode()), 1420)

    def test_python_false_exact_and_no_echo(self):
        events = self.runlog(self.python_log(expression='self.assertFalse(result)', observed='AssertionError: True is not false', echo=False))
        proof = next(e['ci_proof'] for e in events if e.get('ci_proof'))
        self.assertEqual((proof['expected'], proof['got']), ('false', 'true'))

    def test_python_ambiguity_and_unparsed_remain_generic_failure(self):
        phase = 'plugins/agent-computer-use/skills/macos-cua/tests/test_gate_hygiene.py'
        valid = self.python_log()
        alternatives = [
            self.python_log(count='failures=2'),
            self.python_log(count='failures=1, errors=1'),
            self.python_log(file='/fixture/worktree/plugins/other/tests/test_gate_hygiene.py'),
            self.python_log(file='/fixture/worktree/../' + phase),
            self.python_log(module='different_module'),
            self.python_log(expression='self.assertEqual(1, 2)'),
            self.python_log(expression='self.assertTrue(result, "user@example.invalid")'),
            self.python_log(observed='AssertionError: False is not true: Bearer sk-secretTest123456789'),
            self.python_log(expression='self.assertTrue(result)', observed='AssertionError: True is not false'),
            self.python_log(before=''),
            self.python_log(after=''),
            self.python_log(after=f'failed: test {phase} (exit 2)\n'),
            self.python_log(before=f'test {phase} (0.1s, exit 0)\n'),
            self.python_log(before=f'test {phase} (0.1s, exit 1)\ntest {phase} (0.1s, exit 1)\n'),
            valid.replace('failed-detail:\n', ''),
            valid.replace('Traceback (most recent call last):\n', 'Traceback (most recent call last):\n  File "/fixture/helper.py", line 1, in helper\n'),
            valid.replace('FAILED (failures=1)\n', 'FAILED (failures=1)\nFAIL: test_extra (test_gate_hygiene.Other.test_extra)\n'),
            valid + valid[valid.index('failed-detail:'):],
        ]
        for n, body in enumerate(alternatives):
            with self.subTest(n=n):
                self.events.clear()
                events = self.runlog(body)
                self.assertFalse(any(e.get('ci_proof') for e in events))
                self.assertTrue(any(f['kind'] == 'failure' for f in self.findings()))
                self.assertFalse(any(f.get('ci_evidence') for f in self.findings()))
                self.assertNotIn('sk-secretTest123456789', json.dumps([events, self.findings()]))

    def test_python_sensitive_source_not_retained_or_identifier_proven(self):
        sentinel = 'SENTINEL_PRIVATE_SOURCE_123456789'
        valid = self.python_log(expression=f'self.assertTrue(check("{sentinel}"))')
        events = self.runlog(valid)
        self.assertTrue(any(e.get('ci_proof') for e in events))
        self.assertNotIn(sentinel, json.dumps([events, self.findings()]))
        self.events.clear()
        events = self.runlog(self.python_log(method='test_ghp_privateToken123456789'))
        self.assertFalse(any(e.get('ci_proof') for e in events))

    def test_python_exact_mirrored_copy_and_conflicting_single_failure(self):
        valid = self.python_log()
        self.runlog(valid)
        self.runlog(valid)
        findings = self.findings()
        failures = [f for f in findings if f['kind'] == 'failure']
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]['failed_attempt_count'], 1)
        self.assertEqual(failures[0]['ci_evidence'][0]['proof']['assertion_count'], 1)
        self.runlog(self.python_log(method='test_another_failure'))
        self.assertFalse(any(f.get('ci_evidence') for f in self.findings()))
        self.assertTrue(any(f.get('ci_evidence_gap') == 'conflicting_phase_receipts' for f in self.findings()))

    def test_python_unordered_exit_and_unparsed_post_detail_never_proven(self):
        phase = 'plugins/agent-computer-use/skills/macos-cua/tests/test_gate_hygiene.py'
        valid = self.python_log()
        earlier = f'test {phase} (0.5s, exit 1)\n'
        terminal = f'failed: test {phase} (exit 1)\n'
        detail = valid[len(earlier):-len(terminal)]
        variants = [
            earlier + terminal + detail,
            detail + earlier + terminal,
            terminal + detail + earlier,
            valid.replace(terminal, 'integration: unrelated\nERROR: test_extra (test_gate_hygiene.Unknown.test_extra)\n' + terminal),
            self.python_log(expression='self.assertTrue(*private_args)'),
        ]
        for n, body in enumerate(variants):
            with self.subTest(n=n):
                self.events.clear()
                events = self.runlog(body)
                self.assertFalse(any(e.get('ci_proof') for e in events))
                self.assertFalse(any(f.get('ci_evidence') for f in self.findings()))
                self.assertTrue(any(f['kind'] == 'failure' for f in self.findings()))

    def test_python_malformed_detail_cannot_launder_phase_contradiction(self):
        phase = 'plugins/agent-computer-use/skills/macos-cua/tests/test_gate_hygiene.py'
        body = BLOCK + self.python_log().replace('Traceback (most recent call last):',
                                                 f'test {phase} (0.1s, exit 0)\nTraceback (most recent call last):')
        events = self.runlog(body)
        self.assertFalse(any(e.get('ci_proof') for e in events))
        self.assertTrue(any(e.get('ci_identity_gap') == 'conflicting_phase_receipts' for e in events))
        self.assertFalse(any(f.get('ci_evidence') for f in self.findings()))

    def test_python_mixed_failed_phase_remains_unresolved(self):
        phase = 'scripts/test_other.py'
        body = self.python_log() + f'test {phase} (0.1s, exit 1)\nfailed: test {phase} (exit 1)\n'
        events = self.runlog(body)
        api = self.api()
        self.assertEqual(api.cause(PROJECT, run_ref=events[0]['run_ref'])['gap'], 'run_failure_coverage_incomplete')
        exact = next(f for f in self.findings() if f.get('ci_evidence'))
        selected = api.cause(PROJECT, issue_ids=[exact['finding_key']])
        self.assertEqual(selected['status'], 'observed')
        self.assertEqual(selected['unresolved_failures'], 1)


if __name__ == '__main__':
    unittest.main()
