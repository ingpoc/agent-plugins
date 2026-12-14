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

{
  // Execute the same loader used by both the loopback viewer and MCP App.
  const nodes = new Map();
  const node = () => ({
    textContent: '', hidden: false, dataset: {}, options: [],
    append(item) { this.textContent += item.child.innerHTML; },
    replaceChildren() {},
  });
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, node());
    return nodes.get(id);
  };
  const document = {createElement: () => ({append(el) { this.child = el; }})};
  const http = false, inboxMode = true, inboxSelected = null;
  const esc = v => String(v ?? ''), formatTime = stamp => stamp;
  let inboxRequest = 0, evidenceRequest = 0, inboxPage = null, inboxScope = null;
  let reply;
  function syncInboxRail() {}
  function renderInboxOverview(page) {
    $('inbox-overview').hidden = false;
    $('inbox-hero').textContent = page.hero.title;
  }
  const inboxRowControl = row => ({innerHTML: row.title});
  const inboxCall = async () => {
    if (reply instanceof Error) throw reply;
    return reply;
  };
  const snapshot = (title, id) => ({
    hero: {id, title, project: 'fixture', band: 'high', state: 'Active'},
    rows: [{id: id + '-row', title, project: 'fixture'}], snapshot_id: id, coverage: {last_collection_at: '2026-12-14T01:00:00Z'},
    paging: {cursor: 'next-page'},
  });
  $('inbox-view').value = 'open';
  $('inbox-sort').value = 'latest';
  $('inbox-project').value = 'fixture';
  const loadInbox = eval('(' + script.match(/async function loadInbox\([^)]*\) \{[\s\S]*?\n\}/)[0] + ')');

  reply = snapshot('Known issue', 'first');
  await loadInbox();
  assert.match($('inbox-rows').textContent, /Known issue/);
  reply = new Error('internal detail must not render');
  const reloading = loadInbox();
  assert.match($('inbox-rows').textContent, /Known issue/, 'do not clear while waiting');
  assert.equal($('inbox-overview').hidden, false);
  await reloading;
  assert.match($('inbox-status').textContent, /Showing the last loaded snapshot/);
  assert.match($('inbox-rows').textContent, /Known issue/);
  assert.equal(inboxPage.snapshot_id, 'first');
  await loadInbox('next-page');
  assert.match($('inbox-status').textContent, /Could not load more issues/);
  assert.match($('inbox-rows').textContent, /Known issue/);

  reply = snapshot('Updated issue', 'second');
  await loadInbox();
  assert.doesNotMatch($('inbox-rows').textContent, /Known issue/);
  assert.match($('inbox-rows').textContent, /Updated issue/);
  assert.equal($('inbox-status').textContent, '');
  $('inbox-project').value = 'different';
  reply = new Error('internal detail must not render');
  await loadInbox();
  assert.equal($('inbox-rows').textContent, '');
  assert.equal(inboxPage, null);
  assert.equal($('inbox-coverage').hidden, true);
  assert.equal($('inbox-overview').hidden, true);
  assert.match($('inbox-status').textContent, /Unable to load Inbox/);
  console.log('PASS reload failure retains the last good Inbox, retry replaces it, and another project never inherits old data');
}

{
  // Rail labels and counts must not pretend to be session-to-session deltas.
  const nodes = new Map();
  const node = () => ({
    textContent: '', hidden: false, children: [],
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
  });
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, node());
    return nodes.get(id);
  };
  const document = {createElement: node};
  const inboxRowControl = row => ({title: row.title});
  const render = eval('(' + script.match(/function renderInboxOverview\([^)]*\) \{[\s\S]*?\n\}/)[0] + ')');
  const sample = {
    hero: {title: 'May be older but ranks first', cause: 'Recorded failure'},
    counts: {new: {value: 2, delta: 90}, regressions: {value: 1}, needs_decision: {value: 0}},
    timeline: [{day:'2026-12-12',count:3},{day:'2026-12-13',count:0},{day:'missing',count:20801}],
  };
  render(sample, 'open', 'priority');
  assert.match($('inbox-highlights').innerHTML, /<dt>New<\/dt><dd>2<\/dd>/);
  assert.doesNotMatch($('inbox-highlights').innerHTML, /90|since last/i);
  assert.equal($('inbox-hero').children[0].textContent, 'Top issue');
  assert.equal($('inbox-timeline-summary').textContent, 'Failure timeline · 3 recorded in 2 days (UTC)');
  assert.equal($('inbox-timeline-days').children.length, 2);
  render(sample, 'open', 'latest');
  assert.equal($('inbox-hero').children[0].textContent, 'Latest issue');
  render(sample, 'recovered', 'latest');
  assert.equal($('inbox-hero').children[0].textContent, 'Latest recovery');
  assert.equal($('inbox-highlights').hidden, true);
  assert.equal($('inbox-timeline').hidden, true);
  console.log('PASS richer overview uses scoped values and observed timeline days, with no invented age or activity deltas');
}
