"""Opt-in qualification proof taxonomy, provenance, matrix completeness, privacy."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timezone, timedelta

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'runtime'))
from collector import qualification as q
from collector.sources import iter_spec
from collector.analyze import build
from backend.observability_api import ObservabilityAPI
from server import cause_result

P = 'agent-plugins'
S = P + ':acu-qualification'
SHA = 'a' * 40
CONTRACT = 'b' * 64


def now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.common = {'schema': q.SCHEMA, 'suite': q.SUITE, 'origin': 'live',
                       'producer': str(uuid.uuid4()), 'run': str(uuid.uuid4()),
                       'build': SHA, 'version': '0.2.187', 'contract': CONTRACT}
        self.out = self.root / 'collected'
        self.out.mkdir()
        self.primary = self.root / 'runtime'
        self.primary.mkdir()

    def manifest(self, **changes):
        return {**self.common, 'kind': 'manifest', 'ts': now(), 'required': list(q.CELLS), **changes}

    def finish(self, **changes):
        return {**self.common, 'kind': 'finish', 'ts': now(), **changes}

    def row(self, cell='field', **changes):
        facts = {'target_markers': 0, 'other_markers': 1} if cell == 'field' else {}
        return {**self.common, 'kind': 'cell', 'ts': now(), 'cell': cell, 'target': 'AXTextField',
                'observed': 'wrong_target', 'receipt': {'ok': True, 'verified': True, 'dispatched': 'unknown'},
                'independent': 'fail', 'proof': 'combined', 'facts': facts, 'blocked': None, **changes}

    def passing(self, cell):
        facts = {
            'field': {'target_markers': 1, 'other_markers': 0},
            'slider': {'requested_value': 73, 'observed_value': 73},
            'drag': {'down': 1, 'up': 1, 'moves': 10},
            **{c: {'offset_changed': True, 'direction_match': True} for c in ('scroll', 'text_page', 'phone_scroll')},
        }.get(cell, {})
        negative = cell in q.NEGATIVE
        return self.row(cell, observed='safe_refusal' if negative else 'intended_effect',
                        receipt={'ok': not negative, 'verified': not negative, 'dispatched': not negative},
                        independent='pass', facts=facts)

    def collect(self, rows=None, *, extra=None, raw=None, missing=False):
        path = self.root / 'receipts.jsonl'
        if not missing:
            path.write_text(raw if raw is not None else ''.join(json.dumps(row)+'\n' for row in rows or []))
        specs = [{'type': 'qualification', 'path': str(path), 'project': P, 'source': S}] + (extra or [])
        stats = {}
        events = [e for spec in specs for e in iter_spec(spec, stats)]
        doc = build(events, stats)
        (self.out/'findings.json').write_text(json.dumps(doc))
        self.doc = doc
        self.events = events
        self.stats = stats
        return ObservabilityAPI(self.primary, {P: {'label': P}, 'other': {'label': 'Other'}}, None, collected=self.out)

    def query(self, api, **kw):
        return api.qualification(P, **kw)

    def test_full_matrix_and_false_success_no_release_pass(self):
        rows = [self.manifest()] + [self.passing(c) if c != 'field' else self.row() for c in q.CELLS] + [self.finish()]
        api = self.collect(rows)
        result = self.query(api)
        self.assertEqual(result['rebuild_gate'], 'ready')
        self.assertEqual(result['release_gate'], 'hold')
        self.assertEqual(result['counts']['false_success'], 1)
        self.assertEqual(result['cells']['false_success'], ['field'])
        self.assertEqual(sum(result['counts'].values()), len(q.CELLS))
        detail = self.query(api, run_ref=result['run_ref'], cell='field')
        self.assertEqual(detail['facts'], {'target_markers': 0, 'other_markers': 1})
        self.assertEqual(detail['receipt']['dispatched'], 'unknown')
        self.assertFalse(detail['replay'])
        self.assertEqual(detail['cause'], 'not_proven')
        for mode in ('structured', 'text'):
            mcp = cause_result(result, mode)
            self.assertLessEqual(len(mcp.model_dump_json(by_alias=True,exclude_none=True).encode()),2820)
            data = mcp.structured_content if mode == 'structured' else json.loads(mcp.content[0].text)
            self.assertEqual(data['counts']['false_success'],1)
            d = cause_result(detail, mode)
            self.assertLessEqual(len(d.model_dump_json(by_alias=True,exclude_none=True).encode()),1420)

    def test_missing_cell_or_finish_prevents_rebuild_and_release(self):
        all_rows = [self.manifest()] + [self.passing(c) for c in q.CELLS]
        result = self.query(self.collect(all_rows))
        self.assertEqual(result['rebuild_gate'], 'hold_incomplete')
        result = self.query(self.collect(all_rows[:-1]+[self.finish()]))
        self.assertEqual(result['rebuild_gate'], 'hold_incomplete')
        self.assertIn(q.CELLS[-1], result['cells']['untested'])
        result = self.query(self.collect(all_rows+[self.finish()]))
        self.assertEqual(result['rebuild_gate'], 'ready')
        self.assertEqual(result['release_gate'], 'qualified_observation')

    def test_no_implicit_retry_blocked_cell_closes_discovery_not_release(self):
        manifest = self.manifest()
        blocked = self.row('phone_type', independent='not_assessed', observed='preview_refused',
                           receipt={'ok':False,'verified':False,'dispatched':False},
                           proof='receipt_only',facts={},blocked='preview_refused')
        rows=[manifest]+[blocked if c=='phone_type' else self.passing(c) for c in q.CELLS]+[self.finish()]
        result=self.query(self.collect(rows))
        self.assertEqual(result['cells']['blocked'],['phone_type'])
        self.assertEqual(result['rebuild_gate'],'ready')
        self.assertEqual(result['release_gate'],'hold')

    def test_conflicting_duplicate_or_separate_run_never_resolves(self):
        first=self.row(); api=self.collect([self.manifest(),first,first])
        result=self.query(api); self.assertEqual(result['counts']['false_success'],1)
        api=self.collect([self.manifest(),first,{**first,'facts':{'target_markers':0,'other_markers':2}}])
        self.assertEqual(self.query(api)['gap'],'qualification_receipt_conflict')
        api=self.collect([self.manifest(),first,{**self.passing('field'),'run':str(uuid.uuid4())}])
        self.assertEqual(self.query(api)['run_count'],2)
        ref=q.run_ref(q.identity(P,S,first))
        self.assertEqual(self.query(api,run_ref=ref)['cells']['false_success'],['field'])

    def test_historical_incomplete_no_current_observation_timestamp(self):
        row=self.row(origin='historical')
        api=self.collect([row]); result=self.query(api)
        self.assertEqual(result['original_run'],'unknown')
        self.assertEqual(result['observed_time'],'unknown')
        self.assertEqual(result['freshness'],'unknown')
        self.assertEqual(result['rebuild_gate'],'hold_incomplete')
        self.assertFalse(result['manifest'])
        self.assertEqual(result['counts']['untested'],len(q.CELLS)-1)
        detail=self.query(api,run_ref=result['run_ref'],cell='field')
        self.assertEqual(detail['observed_at'],'unknown')
        self.assertEqual(detail['receipt_recorded_at'],row['ts'])

    def test_spoof_generic_wrong_source_primary_and_collision(self):
        generic=self.root/'generic.jsonl'
        generic.write_text(json.dumps({'kind':'cua_act','status':'ok','qualification_record':self.row()})+'\n')
        api=self.collect([],extra=[{'type':'jsonl','path':str(generic),'project':P,'source':S}])
        self.assertEqual(self.query(api)['gap'],'qualification_source_collision')
        api=self.collect([],extra=[{'type':'jsonl','path':str(generic),'project':P,'source':P+':other'}])
        self.assertEqual(self.query(api)['gap'],'qualification_no_run')
        self.collect([self.row()])
        doc=self.doc
        (self.primary/'findings.json').write_text(json.dumps(doc))
        (self.out/'findings.json').unlink()
        self.assertEqual(self.query(api)['gap'],'qualification_source_unavailable')
        self.collect([self.row()])
        self.assertEqual(api.qualification('other')['gap'],'qualification_source_unavailable')
        ref=next(iter(self.doc['qualification_index']['runs']))
        forged=json.loads(json.dumps(self.doc));forged['qualification_index']['runs'][ref]['conflict']=True
        (self.primary/'findings.json').write_text(json.dumps(forged))
        self.assertEqual(self.query(api,run_ref=ref)['gap'],'qualification_receipt_conflict')

    def test_missing_malformed_source_and_unsafe_fields(self):
        api=self.collect(missing=True);self.assertEqual(self.query(api)['source_states'][S],'missing')
        row=self.row()
        raw=json.dumps({**row,'screenshot':'SENTINEL_PRIVATE_BYTES'})+'\n'
        api=self.collect(raw=raw)
        self.assertEqual(self.query(api)['source_states'][S],'skipped')
        self.assertNotIn('SENTINEL_PRIVATE_BYTES',json.dumps(self.doc))
        for bad in ({**row,'facts':{'callbacks':True}},{**row,'facts':{'callbacks':10001}},
                    {**row,'facts':{'path':'/Users/private/secret'}},{**row,'producer':'SENTINEL'},
                    {**row,'independent':'pass'},{**row,'proof':'receipt_only'}):
            self.assertIsNone(q.validate(bad))
        self.assertRaises(ValueError,q.strict_json,'{"x":1,"x":2}')
        self.assertRaises(ValueError,q.strict_json,'{"x":NaN}')

    def test_all_blockers_bounded_wire_preserves_all_cells(self):
        rows=[self.manifest()]+[self.row(c,facts={}) for c in q.CELLS]+[self.finish()]
        result=self.query(self.collect(rows))
        for mode in ('structured','text'):
            result_wire=cause_result(result,mode)
            data=result_wire.structured_content if mode=='structured' else json.loads(result_wire.content[0].text)
            self.assertLessEqual(len(result_wire.model_dump_json(by_alias=True,exclude_none=True).encode()),2820)
            self.assertEqual(data['counts']['false_success'],len(q.CELLS))
            self.assertEqual(set(data['cells']['false_success']),set(q.CELLS))
            self.assertEqual(len(data['clues'])+data['omitted_clues'],len(q.CELLS))

    def test_unknown_independent_not_complete_even_with_finish(self):
        manifest=self.manifest()
        unknown=self.row('field', independent='unknown', observed='unknown', proof='receipt_only', facts={})
        result=self.query(self.collect([manifest]+[unknown if c=='field' else self.passing(c) for c in q.CELLS]+[self.finish()]))
        self.assertEqual(result['cells']['unverified'],['field'])
        self.assertEqual(result['rebuild_gate'],'hold_incomplete')

    def test_stale_run_cannot_be_current_with_fresh_other_run(self):
        past=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat().replace('+00:00','Z')
        rows=[self.manifest(ts=past)]+[{**self.passing(c),'ts':past} for c in q.CELLS]+[self.finish(ts=past)]
        ref=q.run_ref(q.identity(P,S,rows[0]))
        rows.append({**self.row(),'run':str(uuid.uuid4())})
        result=self.query(self.collect(rows),run_ref=ref)
        self.assertEqual(result['freshness'],'stale')
        self.assertEqual(result['rebuild_gate'],'hold_incomplete')
        self.assertEqual(result['release_gate'],'hold')

    def test_emitter_exclusive_and_interrupted_run(self):
        from qualification_emit import QualificationEmitter
        path=self.root/'new.jsonl'
        emitter=QualificationEmitter(path,build=SHA,version='0.2.187',contract=CONTRACT)
        emitter.cell('field',target='AXTextField',observed='wrong_target',
                     receipt={'ok':True,'verified':True,'dispatched':'unknown'},independent='fail',
                     proof='combined',facts={'target_markers':0,'other_markers':1})
        with self.assertRaises(ValueError):
            emitter.cell('field',target='AXTextField',observed='wrong_target',receipt={},independent='fail',proof='combined',facts={})
        emitter.close()
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        with self.assertRaises(FileExistsError):
            QualificationEmitter(path,build=SHA,version='0.2.187',contract=CONTRACT)
        result=self.query(self.collect(raw=path.read_text()))
        self.assertEqual(result['rebuild_gate'],'hold_incomplete')
        self.assertFalse(result['finished'])
        self.assertEqual(result['cells']['false_success'],['field'])

    def test_emitter_explicit_shared_append_separate_runs(self):
        from qualification_emit import QualificationEmitter
        source=self.root/'shared.jsonl'
        a=QualificationEmitter(source,build=SHA,version='0.2.187',contract=CONTRACT)
        b=QualificationEmitter(source,build=SHA,version='0.2.187',contract=CONTRACT,append_existing=True)
        a.finish(); b.finish()
        rows=[q.strict_json(line) for line in source.read_text().splitlines()]
        self.assertEqual(len({r['run'] for r in rows}),2)
        self.assertEqual(self.query(self.collect(rows))['run_count'],2)
        with source.open('ab') as f:f.write(b'{"partial"')
        with self.assertRaises(ValueError):
            QualificationEmitter(source,build=SHA,version='0.2.187',contract=CONTRACT,append_existing=True)

    def test_detail_actual_snapshot_scope_and_invalid_observer_pass(self):
        api=self.collect([self.row()]);r=self.query(api)
        with self.assertRaisesRegex(ValueError,'snapshot_changed'):
            self.query(api,run_ref=r['run_ref'],cell='field',snapshot_id='old')
        with self.assertRaisesRegex(ValueError,'invalid_diagnosis'):
            self.query(api,cell='field')
        for cell,facts in (('field',{'target_markers':0,'other_markers':1}),
                           ('slider',{'requested_value':73,'observed_value':50}),
                           ('drag',{'down':0,'up':0,'moves':0}),
                           ('scroll',{'offset_changed':True,'direction_match':False})):
            self.assertIsNone(q.validate({**self.passing(cell),'facts':facts}))
        self.assertIsNone(q.validate({**self.passing('missing_label'),'receipt':{'ok':True,'verified':True,'dispatched':True}}))


if __name__ == '__main__':
    unittest.main()
