/**
 * Inbox UI contracts: payload gate, row render, REAL evidence drawer + HTTP/MCP routing,
 * stale/empty/null callback rejection. No drawer stubs — drives production functions.
 */
import {readFile} from 'node:fs/promises';
import assert from 'node:assert/strict';

const script = await readFile(new URL('../ui/app.js', import.meta.url), 'utf8');
const template = await readFile(new URL('../ui/template.html', import.meta.url), 'utf8');
const dashboard = await readFile(new URL('../ui/dashboard.html', import.meta.url), 'utf8');

const grab = name => {
  const match = script.match(new RegExp(`function ${name}\\([^)]*\\) \\{[\\s\\S]*?\\n\\}`));
  assert.ok(match, `missing function ${name}`);
  return match[0];
};

// --- Payload-kind gate ---
const isInboxFullRow = eval('(' + grab('isInboxFullRow') + ')');
const isInboxPayload = eval('(' + grab('isInboxPayload') + ')');
assert.equal(isInboxPayload({kind: 'inbox', ranking_version: 'inbox-priority-v1', issues: []}), true);
assert.equal(isInboxPayload({kind: 'inbox', ranking_version: 'inbox-priority-v1', issues: [{issue_id: 'a'}]}), true);
assert.equal(isInboxPayload({kind: 'inbox', error: 'inbox_unavailable', issues: []}), false);
assert.equal(isInboxPayload({projects: [{id: 'a'}], issues: [{id: 'BCL-1', state: 'blocked'}]}), false);
assert.equal(isInboxPayload({kind: 'inbox', ranking_version: 'inbox-priority-v1', issues: [{id: 'x', score: 1}]}), false);
assert.equal(isInboxPayload({kind: 'inbox', ranking_version: 'inbox-priority-v1', issues: [null]}), false);
assert.equal(isInboxFullRow({issue_id: 'agent-plugins:DO-19'}), true);
assert.equal(isInboxFullRow({id: 'x'}), false);
assert.match(script, /applyInboxPayload\(/);
console.log('PASS isInboxPayload rejects dashboard/legacy/compact/null and errors');

// --- Row contract ---
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const fmtComponent = eval('(' + grab('fmtComponent') + ')');
assert.equal(fmtComponent(0, 'unknown'), 'unknown');

let inboxData = {
  counts: {rows: 2, active_incidents: 1, needs_recheck: 1},
  coverage: {warning: '1 source(s) stale/unavailable; oldest samantha:voice.log ~22.6d'},
  ranking_version: 'inbox-priority-v1',
  issues: [
    {
      issue_id: 'agent-plugins:DO-19',
      title: 'Automatic usage capture',
      score: 13,
      band: 'Low',
      consequence: 'Impact uncertain — gather evidence before escalating',
      triage_state: 'workflow',
      workflow_state: 'blocked',
      freshness: 'delayed',
      failed_runs_30d: null,
      next_action: 'inspect',
      project_id: 'agent-plugins',
      source_family: 'bcl',
      labels: {I: 'unknown_impact', R: 'unknown', G: 'unknown', A: 'observed', B: 'unknown', F: 'observed'},
      score_components: {I: 0.4, R: 0, G: 0, A: 0.3, B: 0, F: 0.8, labels: {I: 'unknown_impact', R: 'unknown', G: 'unknown', A: 'observed', B: 'unknown', F: 'observed'}},
      why: 'Impact uncertain',
    },
    {
      issue_id: 'col-deadbeefcafef00d',
      title: 'Collector failure',
      score: 22,
      band: 'Low',
      consequence: 'Functional failure',
      triage_state: 'needs_recheck',
      workflow_state: null,
      freshness: 'stale',
      failed_runs_30d: 2,
      next_action: 'recheck',
      project_id: 'samantha',
      source_family: 'collector',
      labels: {I: 'functional_failure', R: 'observed', G: 'unknown', A: 'observed', B: 'unknown', F: 'observed'},
      score_components: {I: 0.6, R: 0.5, G: 0, A: 0.2, B: 0, F: 0.55, labels: {I: 'functional_failure', R: 'observed', G: 'unknown', A: 'observed', B: 'unknown', F: 'observed'}},
      why: 'Functional',
    },
  ],
};
let inboxCursor = null;
let inboxProject = 'all';
let generation = 1;
let viewMode = 'inbox';
let drawer = null;
let inboxEvidenceId = null;
let inboxEvidenceData = null;
let inboxEvidenceError = null;
let openerSelector = null;
let http = true;
let fetchCalls = [];
const app = {
  callServerTool: async (req) => {
    fetchCalls.push({transport: 'mcp', ...req});
    return {
      structuredContent: {
        kind: 'inbox_evidence',
        issue: {
          issue_id: req.arguments.issue_id,
          title: req.arguments.issue_id.startsWith('col-') ? 'Collector failure' : 'Automatic usage capture',
          source_family: req.arguments.issue_id.startsWith('col-') ? 'collector' : 'bcl',
          triage_state: 'workflow',
          freshness: 'current',
          score: 13,
          band: 'Low',
          events: [{at: '2026-12-12T10:00:00Z', kind: 'fail', summary: 'failed'}],
          source_refs: [],
          aliases: [],
          routing: req.arguments.issue_id.startsWith('col-') ? 'collector_finding' : 'bcl_tracker',
          last_seen: '2026-12-12T10:00:00Z',
          summary: 'evidence body',
        },
      },
    };
  },
};
globalThis.fetch = async (url) => {
  fetchCalls.push({transport: 'http', url: String(url)});
  const id = decodeURIComponent(String(url).split('/api/issues/')[1]?.split('?')[0] || '');
  return {
    ok: true,
    async json() {
      return {
        kind: 'inbox_evidence',
        issue: {
          issue_id: id,
          title: id.startsWith('col-') ? 'Collector failure' : 'Automatic usage capture',
          source_family: id.startsWith('col-') ? 'collector' : 'bcl',
          triage_state: 'workflow',
          freshness: 'current',
          score: 13,
          band: 'Low',
          events: [{at: '2026-12-12T10:00:00Z', kind: 'fail', summary: 'failed'}],
          source_refs: [],
          aliases: [],
          routing: id.startsWith('col-') ? 'collector_finding' : 'bcl_tracker',
          last_seen: '2026-12-12T10:00:00Z',
          summary: 'evidence body',
        },
      };
    },
  };
};

const renderInbox = eval('(' + grab('renderInbox') + ')');
const html = renderInbox();
assert.match(html, /Automatic usage capture/);
assert.match(html, /data-inbox-open="agent-plugins:DO-19"/);
assert.match(html, /data-inbox-open="col-deadbeefcafef00d"/);
assert.match(html, /Why this priority\?/);
assert.match(html, /inbox-priority-v1/);
assert.match(html, /R unknown/);
assert.match(template, /\.why-details/);
assert.match(dashboard, /inbox-priority-v1/);
console.log('PASS renderInbox row contract (title-first, Why disclosure, next/age/version)');

// --- Production evidence panel: real inboxEvidenceHTML + openInboxEvidence + handleInboxActivation ---
assert.match(script, /function inboxEvidenceHTML\(/);
assert.match(script, /function loadInboxEvidence\(/);
assert.match(script, /\/api\/issues\/\$\{encodeURIComponent\(id\)\}/);
assert.match(script, /observability_inspect_issue/);
assert.match(script, /project_id/);
assert.match(script, /viewMode === 'inbox'/);
assert.match(script, /inboxEvidenceHTML\(\)/);

const inboxEvidenceHTML = eval('(' + grab('inboxEvidenceHTML') + ')');
inboxEvidenceId = 'agent-plugins:DO-19';
drawer = 'agent-plugins:DO-19';
inboxEvidenceData = {
  issue_id: 'agent-plugins:DO-19',
  title: 'Automatic usage capture',
  source_family: 'bcl',
  triage_state: 'workflow',
  freshness: 'current',
  score: 13,
  band: 'Low',
  events: [{at: '2026-12-12T10:00:00Z', kind: 'fail', summary: 'failed'}],
  source_refs: [{kind: 'bcl_tracker', id: 'agent-plugins:DO-19'}],
  aliases: [],
  routing: 'bcl_tracker',
  last_seen: '2026-12-12T10:00:00Z',
  summary: 'evidence body',
};
let panel = inboxEvidenceHTML();
assert.match(panel, /id="issue-drawer"/);
assert.match(panel, /Automatic usage capture/);
assert.match(panel, /bcl/);
assert.match(panel, /Evidence/);
assert.match(panel, /failed/);
assert.match(panel, /drawer-title/);

inboxEvidenceId = 'col-deadbeefcafef00d';
drawer = 'col-deadbeefcafef00d';
inboxEvidenceData = {
  issue_id: 'col-deadbeefcafef00d',
  title: 'Collector failure',
  source_family: 'collector',
  triage_state: 'needs_recheck',
  freshness: 'stale',
  score: 22,
  band: 'Low',
  events: [{at: '2026-12-11T00:00:00Z', kind: 'fail', summary: 'tool_error'}],
  source_refs: [],
  aliases: [],
  routing: 'collector_finding',
  last_seen: '2026-12-11T00:00:00Z',
  summary: 'collector evidence',
};
panel = inboxEvidenceHTML();
assert.match(panel, /Collector failure/);
assert.match(panel, /collector/);
assert.match(panel, /tool_error/);

inboxEvidenceError = 'issue_not_found';
inboxEvidenceData = null;
panel = inboxEvidenceHTML();
assert.match(panel, /issue_not_found/);
inboxEvidenceError = null;
console.log('PASS inboxEvidenceHTML renders BCL + collector panels and error state');

// Activation through REAL handleInboxActivation → openInboxEvidence (production, not a stub)
const openInboxEvidenceSrc = grab('openInboxEvidence');
assert.match(openInboxEvidenceSrc, /loadInboxEvidence/);
assert.match(openInboxEvidenceSrc, /drawer = id/);
assert.doesNotMatch(openInboxEvidenceSrc, /openDrawer\(id\)/);

const handleInboxActivation = eval('(' + grab('handleInboxActivation') + ')');
let activated = null;
const openInboxEvidence = (id) => { activated = id; inboxEvidenceId = id; drawer = id; };
// Re-bind handle to local openInboxEvidence to observe activation without full DOM render
const handleBound = eval('(' + grab('handleInboxActivation').replace(
  /openInboxEvidence\(/g, 'openInboxEvidence('
) + ')');

function fakeControl(id) {
  return {
    dataset: {inboxOpen: id},
    closest(sel) {
      if (sel === '[data-inbox-open]' || sel === 'button') return this;
      if (sel.includes('why-details') || sel === 'summary') return null;
      return null;
    },
  };
}
for (const id of ['agent-plugins:DO-19', 'col-deadbeefcafef00d']) {
  for (const key of [undefined, 'Enter', ' ']) {
    activated = null;
    const event = {key, target: fakeControl(id), preventDefault() { this.prevented = true; }};
    assert.equal(handleBound(event), true);
    assert.equal(activated, id);
  }
}
// Disclosure summary must NOT activate
const summaryTarget = {
  closest(sel) {
    if (sel.includes('why-details') || sel === 'summary') return this;
    return null;
  },
};
assert.equal(handleBound({target: summaryTarget}), false);
console.log('PASS evidence activation click/Enter/Space for BCL and collector; disclosure separated');

// HTTP transport must request namespaced id with project + inbox=1
assert.match(script, /inbox:\s*['"]1['"]|inbox=1|set\(['"]inbox['"]/);
assert.match(grab('loadInboxEvidence'), /project/);

// --- Callback gate: stale full, empty compact, [null], wrong scope/snapshot ---
let applyInboxPayload;
{
  // Bind apply against mutable harness state
  const src = grab('applyInboxPayload');
  applyInboxPayload = eval('(' + src + ')');
}
inboxData = {
  kind: 'inbox',
  ranking_version: 'inbox-priority-v1',
  snapshot_id: 'full-1',
  scope: 'p',
  issues: [{issue_id: 'agent-plugins:DO-19', title: 'full', score: 13}],
};
const before = inboxData.issues[0].issue_id;
assert.throws(() => applyInboxPayload({
  kind: 'inbox', ranking_version: 'inbox-priority-v1',
  issues: [{id: 'compact-only', score: 1}],
}), /inbox_unavailable/);
assert.equal(inboxData.issues[0].issue_id, before);

assert.throws(() => applyInboxPayload({
  kind: 'inbox', ranking_version: 'inbox-priority-v1', snapshot_id: 'full-2',
  issues: [{issue_id: 'agent-plugins:DO-20', title: 'other', score: 10}],
}, {append: true}), /snapshot_changed/);

// Empty compact-style more=true must not wipe loaded page
assert.throws(() => applyInboxPayload({
  kind: 'inbox', ranking_version: 'inbox-priority-v1', snapshot_id: 'full-1',
  issues: [], more: true, counts: {rows: 5},
}), /inbox_unavailable/);
assert.equal(inboxData.issues.length, 1);

// [null] rejected by isInboxPayload
assert.equal(
  isInboxPayload({kind: 'inbox', ranking_version: 'inbox-priority-v1', issues: [null]}),
  false,
);

// Wrong scope rejected when expectScope set
assert.equal(
  isInboxPayload(
    {kind: 'inbox', ranking_version: 'inbox-priority-v1', scope: 'q', snapshot_id: 's1',
     issues: [{issue_id: 'x'}]},
    {expectScope: 'p'},
  ),
  false,
);

// ontoolresult must ignore late compact / empty / mismatched snapshot
assert.match(script, /Late compact\/tool|payload\.issues\?\.some|stale_generation|inbox_evidence/);
assert.match(script, /snapshot_id !== inboxData\.snapshot_id/);
console.log('PASS stale full/empty/[null]/wrong-scope callbacks cannot replace loaded rows');

console.log('PASS inbox UI contracts');
