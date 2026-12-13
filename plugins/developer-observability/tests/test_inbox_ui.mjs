/**
 * Inbox UI contracts: payload gate, row render, evidence activation, stale compact.
 * Extract-and-eval pattern (same as tests/ui_race.mjs).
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
// Compact rows (id only, no issue_id) must be rejected as full Inbox pages
assert.equal(isInboxPayload({kind: 'inbox', ranking_version: 'inbox-priority-v1', issues: [{id: 'x', score: 1}]}), false);
assert.equal(isInboxFullRow({issue_id: 'agent-plugins:DO-19'}), true);
assert.equal(isInboxFullRow({id: 'x'}), false);
assert.match(script, /if \(!isInboxPayload\(result\)\) throw Error\('inbox_unavailable'\)|applyInboxPayload\(result/);
console.log('PASS isInboxPayload rejects dashboard/legacy/compact and errors');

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
      next_action: 'inspect',
      ranking_version: 'inbox-priority-v1',
      failed_runs_30d: null,
      project_id: 'agent-plugins',
      why: 'I=0.40 R=0.00 G=0.00 A=0.02 B=0.00 F=0.80 → 13 (Low)',
      score_components: {
        I: 0.4, R: 0, G: 0, A: 0.02, B: 0, F: 0.8,
        labels: {I: 'unknown_impact', R: 'unknown', G: 'unknown', A: 'observed', B: 'unknown', F: 'delayed'},
      },
      labels: {I: 'unknown_impact', R: 'unknown', G: 'unknown', A: 'observed', B: 'unknown', F: 'delayed'},
    },
    {
      issue_id: 'col-fixture-stale',
      title: 'Stale finding',
      score: 5,
      band: 'Low',
      consequence: 'Low urgency',
      triage_state: 'needs_recheck',
      workflow_state: null,
      freshness: 'stale',
      next_action: 'recheck',
      ranking_version: 'inbox-priority-v1',
      failed_runs_30d: 2,
      project_id: 'samantha',
      why: 'stale evidence',
      score_components: {
        I: 0.4, R: 0.25, G: 0, A: 0, B: 0, F: 0.55,
        labels: {I: 'functional_failure', R: 'observed', G: 'unknown', A: 'unknown', B: 'unknown', F: 'stale'},
      },
      labels: {I: 'functional_failure', R: 'observed', G: 'unknown', A: 'unknown', B: 'unknown', F: 'stale'},
    },
  ],
  more: false,
};
let inboxCursor = null;
let inboxEvidenceId = null;
const renderInbox = eval('(' + grab('renderInbox') + ')');
const html = renderInbox();

const titleAt = html.indexOf('class="title">Automatic usage capture');
const monoIdAt = html.indexOf('class="meta mono">agent-plugins:DO-19');
assert.ok(titleAt > 0, 'title cell missing');
assert.ok(monoIdAt > titleAt, 'title must appear before the trailing mono id cell');
assert.match(html, /<button type="button" class="inbox-row"/);
assert.match(html, /data-inbox-open="agent-plugins:DO-19"/);
assert.match(html, /data-inbox-open="col-fixture-stale"/);
assert.match(html, /recurrence unknown/);
assert.match(html, /evidence age /);
assert.match(html, /next inspect|next recheck/);
assert.match(html, /inbox-priority-v1/);
assert.match(html, /R unknown/);
assert.match(template, /\.why-details/);
assert.match(dashboard, /inbox-priority-v1/);
console.log('PASS renderInbox row contract (title-first, Why disclosure, next/age/version)');

// --- P1-13: dispatch click / Enter / Space through real handleInboxActivation ---
let drawerOpened = null;
let evidenceRequested = null;
const openDrawer = (id) => { drawerOpened = id; };
const http = false;
const app = {
  callServerTool: async (req) => { evidenceRequested = req; return {}; },
};
let localEvidenceId = null;
// Bind openInboxEvidence against local stubs, then handleInboxActivation
const openInboxEvidence = function(id) {
  if (!id) return;
  localEvidenceId = id;
  openDrawer(id);
  if (http) {
    // unused in this harness
  } else if (app?.callServerTool) {
    app.callServerTool({name: 'observability_inspect_issue', arguments: {issue_id: id}});
  }
};
const handleInboxActivation = eval('(' + grab('handleInboxActivation').replace(
  /openInboxEvidence\(/g, 'openInboxEvidence('
) + ')');

function fakeControl(id) {
  return {
    dataset: {inboxOpen: id},
    closest(sel) {
      if (sel === '[data-inbox-open]' || sel === 'button') return this;
      return null;
    },
  };
}

function dispatch(kind, id, key) {
  drawerOpened = null;
  evidenceRequested = null;
  localEvidenceId = null;
  const control = fakeControl(id);
  const event = {
    key,
    target: control,
    preventDefault() { this.prevented = true; },
  };
  const handled = handleInboxActivation(event);
  assert.equal(handled, true, `${kind} should activate`);
  assert.equal(localEvidenceId, id, `${kind} must open evidence for ${id}`);
  assert.equal(drawerOpened, id, `${kind} must open drawer for ${id}`);
  assert.equal(evidenceRequested?.name, 'observability_inspect_issue');
  assert.equal(evidenceRequested?.arguments?.issue_id, id);
}

for (const id of ['agent-plugins:DO-19', 'col-deadbeefcafef00d']) {
  dispatch('click', id, undefined);
  dispatch('Enter', id, 'Enter');
  dispatch('Space', id, ' ');
}
console.log('PASS evidence activation click/Enter/Space for BCL and collector rows');

// --- P1-12 stale compact callback must not replace full rows ---
const applyInboxPayload = eval('(' + grab('applyInboxPayload') + ')');
inboxData = {
  kind: 'inbox',
  ranking_version: 'inbox-priority-v1',
  snapshot_id: 'full-1',
  issues: [{issue_id: 'agent-plugins:DO-19', title: 'full', score: 13}],
};
const before = inboxData.issues[0].issue_id;
// Compact payload (id only) rejected by isInboxPayload
assert.equal(
  isInboxPayload({kind: 'inbox', ranking_version: 'inbox-priority-v1', issues: [{id: 'x', score: 1}]}),
  false,
);
// Rows lacking issue_id rejected
assert.equal(
  isInboxPayload({kind: 'inbox', ranking_version: 'inbox-priority-v1', issues: [{title: 'no id'}]}),
  false,
);
// applyInboxPayload of compact must throw / be unavailable
assert.throws(() => applyInboxPayload({
  kind: 'inbox', ranking_version: 'inbox-priority-v1',
  issues: [{id: 'compact-only', score: 1}],
}), /inbox_unavailable/);
assert.equal(inboxData.issues[0].issue_id, before);
// Changed-snapshot append rejected
assert.throws(() => applyInboxPayload({
  kind: 'inbox', ranking_version: 'inbox-priority-v1', snapshot_id: 'full-2',
  issues: [{issue_id: 'agent-plugins:DO-20', title: 'other', score: 10}],
}, {append: true}), /snapshot_changed/);
assert.equal(inboxData.issues.length, 1);
assert.match(script, /Late compact\/tool results must not replace|payload\.issues\?\.some\(r => r && r\.id && !r\.issue_id\)/);
console.log('PASS stale compact callback cannot replace full rows; missing issue_id rejected');

console.log('PASS inbox UI contracts');
