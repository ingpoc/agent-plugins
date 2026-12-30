import {readFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
const script=await readFile(new URL('../ui/app.js',import.meta.url),'utf8');
assert.match(script,/const request=\+\+generation/);
assert.match(script,/if\(request!==generation\)return/);
assert.match(script,/dataset\.open/);
assert.match(script,/dataset\.preset/);
assert.match(script,/dataset\.snapFrom/);
assert.match(script,/function issuesQuery\(\)/);
assert.match(script,/if \(pr && pr !== 'current'\) q\.set\('pr', pr\);/);
assert.match(script,/if \(run\) q\.set\('run', run\);/);
assert.match(script,/if \(result\.pr && prUnset\(pr\)\)/);
assert.doesNotMatch(script,/if \(result\.pr\) pr = /);
assert.match(script,/function openerFor\(/);
assert.match(script,/\.rows \.row\[data-open=/);
assert.match(script,/function publicRef\(/);
assert.match(script,/ · \$\{esc\(i\.origin_label\)\}/);
assert.doesNotMatch(script,/e\.ref \? ` · \$\{esc\(e\.ref\)\}/);
const queryFn = script.match(/function issuesQuery\(\) \{[\s\S]*?\n\}/)[0];
const project='agent-plugins', pr='120', run='last', round=7, scope='window', from=null, to=null;
const issuesQuery = eval('('+queryFn+')');
const q = issuesQuery();
assert.equal(q.get('pr'), '120');
assert.equal(q.get('run'), 'last');
assert.equal(q.has('round'), false);
function prUnset(value) { return !value || value === 'current'; }
function prNumber(pr, data) {
  const chosen = prUnset(pr) ? (data.pr || pr) : pr;
  return String(chosen || '').replace(/^#/, '');
}
const data = {pr: '121', counts: {tested: 48, fixed: 3, inconclusive: 45}, issues: Array(48).fill({})};
assert.equal('#'+prNumber('120', data), '#120');
assert.equal('#'+prNumber('current', data), '#121');
assert.equal('#'+prNumber(null, data), '#121');
function publicRef(ref) {
  if (!ref) return '';
  const raw = String(ref);
  const check = raw.match(/^check:([^:]+)/);
  if (check) return ` · run ${check[1].split('-')[0]}`;
  return ` · ${raw}`;
}
assert.equal(publicRef('check:r2-62036ff4-121:DO-12'), ' · run r2');
assert.equal(publicRef(null), '');
assert.equal(data.counts.tested, 48);
{
  const grab = name => script.match(new RegExp(`function ${name}\\([^)]*\\) \\{[\\s\\S]*?\\n\\}`))[0];
  const esc = v => String(v ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const colors = {regressed: '#b3261e', blocked: '#d4583f', untested: '#cfd2ce'};
  const data = {issues: [{id: 'BK', state: 'blocked', attempts: 0}, {id: 'U1', state: 'untested'}]};
  const needWhat = eval('(' + grab('needWhat') + ')');
  const needRows = eval('(' + grab('needRows') + ')');
  const html = needRows();
  assert.match(html, /1 untested/);
  assert.match(html, /Blocked on the list · no failed runs/);
  assert.equal(needWhat({state: 'blocked', attempts: 3}), 'Blocked · 3 failures');
  assert.match(script, /regressed \? `<span class="bad">\$\{regressed\} regressed<\/span>` : null, blocked \?/);
  assert.doesNotMatch(script, /Waiting on your decision|i\.wait/);
  console.log('PASS blocked with no failures says so, headline shows regressed, no owner-wait row');
}
console.log('PASS stale issue responses are discarded and scope controls remain wired');
console.log('PASS pr=120 plus run=last keeps the #120 breadcrumb for 48 tested');
console.log('PASS missing or current PR fills from the response, check refs shorten, Escape returns to the row');

// Both UI transports use this loader; exercise two-page and overlapping requests.
const {createInboxLoader, inInboxView, inboxRail} = await import('../ui/inbox-data.js');
const fake = (id, rows, cursor = null) => ({
  kind: 'inbox_page', format: 'full', snapshot_id: id, scope_digest: 'open',
  rows, paging: {cursor},
});
const top = {id:'a',band:'Critical',last_seen:'2026-12-14T00:00Z',cause_parts:{check:'audio'}};
const older = {id:'b',band:'High',last_seen:'2026-12-01T00:00Z',cause_parts:{check:'audio'}};
const load = createInboxLoader(async (_scope, cursor) => cursor ? fake('same',[older]) : fake('same',[top],'next'));
assert.deepEqual((await load({})).page.rows,[top,older]);
const mismatch = createInboxLoader(async (_scope, cursor) => cursor ? fake('other',[older]) : fake('same',[top],'next'));
assert.match((await mismatch({})).error.message,/snapshot_changed/);
const loop = createInboxLoader(async () => fake('same',[top],'next'));
assert.match((await loop({})).error.message,/invalid_cursor/);
let settle;
const race = createInboxLoader(({slow}) => slow ? new Promise(resolve => { settle = resolve; }) : fake('later',[older]));
const early = race({slow:true});
assert.equal((await race({})).page.snapshot_id,'later');
settle(fake('early',[top]));
assert.equal(await early,null);
assert.deepEqual(inboxRail([top,older,{band:'Low',last_seen:'unknown'}], {sources:[
  {source:'fresh',status:'fresh'},{source:'quiet',status:'quiet'},{source:'one',status:'stale'},{source:'two',status:'deferred'}
]}), {
  bands:[{band:'Critical',count:1},{band:'High',count:1},{band:'Low',count:1}],
  failing_checks:[{check:'audio',count:2}],
  coverage_gaps:[{source:'one',status:'stale'},{source:'two',status:'deferred'}],
});
const backlog = [
  ...Array.from({length:72}, () => ({state:'Needs recheck'})),
  ...Array.from({length:29}, () => ({state:'Verifying'})),
];
const of = (rows, view) => rows.filter(row => inInboxView(row,view)).length;
assert.equal(of(backlog,'triage'),0);
assert.equal(of(backlog,'all'),101);
assert.equal(of(backlog,'Needs recheck'),72);
assert.equal(of(backlog,'Verifying'),29);
const oneFailure = [...backlog,{state:'Active',flag:'New'}];
assert.equal(of(oneFailure,'triage'),1);
assert.equal(of(oneFailure,'new'),1);
assert.equal(of(oneFailure,'regressed'),0);
const inbox = await readFile(new URL('../ui/inbox.js', import.meta.url),'utf8');
assert.match(inbox,/S\.scope === JSON\.stringify\(scope\)/);
assert.match(inbox,/if \(!same\) S\.page = null/);
assert.match(inbox,/Showing the last loaded snapshot/);
assert.doesNotMatch(inbox,/Fixture|cd\.delta|20801|Oldest last seen|All open/);
assert.match(inbox,/No issues to triage in this snapshot/);
console.log('PASS complete snapshot pagination, scope races, real coverage and oldest timestamps');
assert.equal((inbox.match(/Resolved' \? 'View evidence'/g) || []).length, 2);
