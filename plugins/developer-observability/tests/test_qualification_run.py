"""Opt-in qualification proof taxonomy, provenance, matrix completeness, privacy."""
import json
import itertools
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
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
        facts = {'target_markers':0,'other_markers':1} if cell == 'field' else {
            'text_type': {'target_markers':0}, 'text_batch': {'target_markers':0},
            'phone_type': {'target_markers':0}, 'slider': {'requested_value':73,'observed_value':50},
            'drag': {'down':0,'up':0,'moves':0,'window_zero_moves':10},
            'button': {'callbacks':0}, 'toggle': {'callbacks':0},
        }.get(cell, {key:False for key in q.CELL_RULES[cell][2] if q.FACTS[key]=='bool'})
        return {**self.common, 'kind': 'cell', 'ts': now(), 'cell': cell, 'target': q.CELL_RULES[cell][0],
                'observed': 'wrong_target', 'receipt': {'ok': True, 'verified': True, 'dispatched': 'unknown'},
                'independent': 'fail', 'proof': sorted(q.CELL_RULES[cell][1])[0], 'facts': facts, 'blocked': None, **changes}

    def passing(self, cell):
        allowed=q.CELL_RULES[cell][2]
        facts={key: True for key in allowed if q.FACTS[key]=='bool'}
        facts.update({
            'text_type': {'target_markers':1,'other_markers':0},
            'text_batch': {'target_markers':3,'other_markers':0},
            'field': {'target_markers':1,'other_markers':0},
            'button': {'callbacks':1}, 'toggle': {'callbacks':1},
            'slider': {'requested_value':73,'observed_value':73,'callbacks':1},
            'drag': {'down':1,'up':1,'moves':10,'window_zero_moves':0,'callbacks':1},
            'phone_type': {'target_markers':1,'other_markers':0},
        }.get(cell,{}))
        negative=cell in q.NEGATIVE
        nondispatch=negative or cell in q.READ_ONLY
        return self.row(cell, observed='safe_refusal' if negative else 'intended_effect',
                        receipt={'ok':not negative,'verified':not negative,'dispatched':not nondispatch},
                        independent='pass', facts=facts)

    def collect(self, rows=None, *, extra=None, raw=None, missing=False):
        path = self.root / 'receipts.jsonl'
        if not missing:
            path.write_text(raw if raw is not None else ''.join(json.dumps(row)+'\n' for row in rows or []))
            path.chmod(0o600)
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

    def test_canonical_read_time_health_and_qualification_agree(self):
        rows = [self.manifest()] + [self.passing(c) for c in q.CELLS] + [self.finish()]
        api = self.collect(rows)
        self.assertEqual(self.query(api)['release_gate'], 'qualified_observation')
        future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        with patch.dict(os.environ, {'OBSERVABILITY_NOW': future}):
            result = self.query(api)
            coverage = api._envelope(self.doc, 'fixture', P, True)
            self.assertEqual(coverage['coverage_details'][S]['status'], 'stale')
            self.assertEqual(result['source_state'], 'stale')
            self.assertEqual(result['snapshot_freshness'], 'stale')
            self.assertEqual(result['freshness'], 'stale')
            self.assertEqual(result['release_gate'], 'hold')
            self.assertEqual(result['rebuild_gate'], 'hold_incomplete')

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
        rows=[self.manifest()]+[self.row(c) for c in q.CELLS]+[self.finish()]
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

    def test_every_cell_exact_policy_and_unknown_dispatch(self):
        self.assertEqual(set(q.CELL_RULES),set(q.CELLS))
        for cell in q.CELLS:
            with self.subTest(cell=cell):
                row=self.passing(cell)
                self.assertIsNotNone(q.validate(row))
                self.assertIn(q.cell_status(row),('pass','safety_pass'))
                wrong='island' if row['target']!='island' else 'app'
                self.assertIsNone(q.validate({**row,'target':wrong}))
                bad_proof=next(proof for proof in q.PROOFS if proof not in q.CELL_RULES[cell][1])
                self.assertIsNone(q.validate({**row,'proof':bad_proof}))
                self.assertIsNone(q.validate({**row,'facts':{}}))
                self.assertIsNone(q.validate({**row,'facts':{**row['facts'],'unrelated':True}}))
                unknown={**row,'receipt':{**row['receipt'],'dispatched':'unknown'}}
                if cell in q.NEGATIVE:
                    self.assertIsNone(q.validate(unknown))
                    self.assertIsNone(q.validate({**row,'facts':{**row['facts'],'forbidden_absent':False}}))
                else:
                    self.assertIsNotNone(q.validate(unknown))
                    self.assertEqual(q.cell_status(unknown),'unverified')
                self.assertIsNotNone(q.validate(self.row(cell)))
                self.assertEqual(q.cell_status(self.row(cell)),'false_success')
                self.assertIsNone(q.validate({**row,'independent':'fail','observed':'no_effect'}))
                # All Boolean requirements are mandatory or contradictory above.
                for fact,value in row['facts'].items():
                    if type(value) is bool:
                        self.assertIsNone(q.validate({**row,'facts':{**row['facts'],fact:False}}))

    def test_six_original_complete_run_counterexamples(self):
        manifest=self.manifest()
        base=[self.passing(c) for c in q.CELLS]
        changes={
            'field':{'receipt':{'ok':True,'verified':True,'dispatched':'unknown'}},
            'missing_label':{'facts':{'forbidden_absent':False}},
            'text_click':{'target':'island','proof':'runtime_contract'},
            'drag':{'facts':{'down':1,'up':1,'moves':10,'callbacks':0,'window_zero_moves':10}},
        }
        for cell,patch in changes.items():
            with self.subTest(cell=cell):
                rows=[manifest]+[{**r,**patch} if r['cell']==cell else r for r in base]+[self.finish()]
                result=self.query(self.collect(rows))
                self.assertEqual(result['release_gate'],'hold')
                if cell!='field':
                    self.assertEqual(result['rebuild_gate'],'hold_incomplete')
        old=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat().replace('+00:00','Z')
        result=self.query(self.collect([{**manifest,'ts':old}]+[{**r,'ts':old} for r in base]+[self.finish()]))
        self.assertEqual(result['freshness'],'stale')
        self.assertEqual(result['rebuild_gate'],'hold_incomplete')
        self.assertEqual(result['release_gate'],'hold')
        rows=[manifest]+base+[self.finish()]
        api=self.collect(rows)
        # Test actual explicitly configured source permission through iter_spec.
        path=self.root/'receipts.jsonl';path.chmod(0o666);self.root.chmod(0o777)
        try:
            stats={};ev=list(iter_spec({'type':'qualification','path':str(path),'project':P,'source':S},stats))
            self.assertEqual(ev,[])
            self.assertFalse(stats[S]['read'])
        finally:self.root.chmod(0o700);path.chmod(0o600)
        path.chmod(0o644)
        stats={};ev=list(iter_spec({'type':'qualification','path':str(path),'project':P,'source':S},stats))
        self.assertEqual(ev,[])
        path.chmod(0o600)

    def test_collector_coverage_missing_cannot_fallback_to_primary(self):
        api=self.collect([self.manifest()]+[self.passing(c) for c in q.CELLS]+[self.finish()])
        doc=json.loads(json.dumps(self.doc))
        (self.primary/'findings.json').write_text(json.dumps({k:v for k,v in doc.items() if k!='qualification_index'}))
        for key in ('coverage','coverage_details','coverage_gaps','coverage_gap_scope'):
            doc.pop(key,None)
        (self.out/'findings.json').write_text(json.dumps(doc))
        result=self.query(api)
        self.assertEqual(result['source_state'],'unknown')
        self.assertEqual(result['rebuild_gate'],'hold_incomplete')
        self.assertEqual(result['release_gate'],'hold')

    def test_source_symlink_hardlink_and_parent_permission_refuse(self):
        self.collect([self.row()])
        path=self.root/'receipts.jsonl'
        real=self.root/'actual.jsonl';path.rename(real);path.symlink_to(real)
        spec={'type':'qualification','path':str(path),'project':P,'source':S}
        for variant in ('symlink','hardlink','0777 parent'):
            with self.subTest(variant=variant):
                if variant=='hardlink':
                    path.unlink();os.link(real,path)
                if variant=='0777 parent':
                    path.unlink();real.rename(path);self.root.chmod(0o777)
                stats={}
                self.assertFalse(list(iter_spec(spec,stats)))
                self.assertFalse(stats[S]['read'])
        self.root.chmod(0o700)

    def test_max_legal_selected_detail_wire_both_origins(self):
        for origin in ('live','historical'):
            rows=[]
            for c in q.CELLS:
                # All legal fields at largest safe integer/boolean values; a
                # real negative fact preserved for an independent failure.
                row=self.row(c,origin=origin,version='9999.9999.9999')
                facts={k:(False if q.FACTS[k]=='bool' else 100 if q.FACTS[k]=='slider' else 10000) for k in q.CELL_RULES[c][2]}
                if c=='slider':facts['observed_value']=99
                row['facts']=facts
                self.assertIsNotNone(q.validate(row),c)
                rows.append(row)
            api=self.collect(rows)
            ref=q.run_ref(q.identity(P,S,rows[0]))
            for c in q.CELLS:
                result=self.query(api,run_ref=ref,cell=c)
                for mode in ('structured','text'):
                    wire=cause_result(result,mode)
                    body=wire.structured_content if mode=='structured' else json.loads(wire.content[0].text)
                    self.assertLessEqual(len(wire.model_dump_json(by_alias=True,exclude_none=True).encode()),1420)
                    self.assertEqual(body['cell'],c)
                    self.assertEqual(body['facts'],next(r['facts'] for r in rows if r['cell']==c))

    def test_toggle_duplicate_callbacks_are_independent_failure_not_pass(self):
        manifest=self.manifest()
        base=[self.passing(c) for c in q.CELLS]
        contradictory={**next(row for row in base if row['cell']=='toggle'),
                       'proof':'combined','facts':{'callbacks':2,'target_changed':True}}
        result=self.query(self.collect([manifest]+[contradictory if r['cell']=='toggle' else r for r in base]+[self.finish()]))
        self.assertEqual(result['release_gate'],'hold')
        self.assertEqual(result['rebuild_gate'],'hold_incomplete')
        self.assertIsNone(q.validate(contradictory))
        before=self.passing('toggle')
        self.assertIsNone(q.validate({**before,'proof':'fixture_callback','facts':{'target_changed':True}}))
        self.assertIsNotNone(q.validate({**before,'proof':'ax_readback','facts':{'target_changed':True}}))

    def test_effect_match_and_contradiction_are_disjoint_for_every_cell(self):
        # Exhaustive bounded equivalence classes for all branches in the two
        # pure predicates, including absence for every optional fact. Counts
        # exercise equality/boundary cases (0,1,2,3,10,10000); slider pairs
        # exercise both matching and mismatched values. No synthetic receipt
        # from this loop is persisted or treated as actual observation.
        absent=object()
        domains={'bool':(absent,False,True),'count':(absent,0,1,2,3,10,10000),
                 'slider':(absent,0,1,73,100)}
        checked=0
        for cell,(_target,proofs,allowed) in q.CELL_RULES.items():
            fields=sorted(allowed)
            for values in itertools.product(*(domains[q.FACTS[key]] for key in fields)):
                facts={key:value for key,value in zip(fields,values) if value is not absent}
                contradiction=q._effect_contradiction(cell,facts)
                for proof in proofs:
                    checked+=1
                    self.assertFalse(q._effect_matches(cell,facts,proof) and contradiction,
                                     (cell,proof,facts))
        self.assertGreater(checked,50000)


if __name__ == '__main__':
    unittest.main()
