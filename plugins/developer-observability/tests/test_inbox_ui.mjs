/**
 * P1-8 / P1-10 Inbox UI contracts.
 * Follows tests/ui_race.mjs: extract functions from ui/app.js and eval behavior.
 * No jsdom — lowest feasible level the repo already uses for UI unit checks.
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

// --- P1-8: payload-kind gate must reject dashboard/legacy payloads ---
const isInboxPayload = eval('(' + grab('isInboxPayload') + ')');
assert.equal(isInboxPayload({kind: 'inbox', ranking_version: 'inbox-priority-v1'}), true);
assert.equal(isInboxPayload({ranking_version: 'inbox-priority-v1', issues: []}), true);
assert.equal(isInboxPayload({kind: 'inbox', error: 'inbox_unavailable'}), false);
assert.equal(isInboxPayload({projects: [{id: 'a'}], issues: [{id: 'BCL-1', state: 'blocked'}]}), false);
assert.equal(isInboxPayload({schema_version: 1, lists: {projects: []}, issues: []}), false);
assert.equal(isInboxPayload(null), false);
assert.match(script, /if \(!isInboxPayload\(result\)\) throw Error\('inbox_unavailable'\)/);
assert.match(script, /if \(viewMode === 'inbox'\) \{\s*if \(isInboxPayload\(payload\)\) inboxData = payload;\s*return;/);
console.log('PASS isInboxPayload rejects dashboard/legacy and errors');

// --- P1-10: unknown vs zero, title-first row, Why disclosure, keyboard action ---
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const fmtComponent = eval('(' + grab('fmtComponent') + ')');
assert.equal(fmtComponent(0, 'unknown'), 'unknown');
assert.equal(fmtComponent(0, 'observed'), '0.00');
assert.equal(fmtComponent(null, 'observed'), 'unknown');
assert.equal(fmtComponent(0.75, 'observed'), '0.75');

let inboxData = {
  counts: {rows: 2, active_incidents: 1, needs_recheck: 1},
  coverage: {warning: '1 source(s) stale/unavailable; oldest samantha:voice.log ~22.6d'},
  issues: [
    {
      issue_id: 'agent-plugins:DO-19',
      title: 'Automatic usage capture',
      score: 13,
      band: 'Low',
      consequence: 'Measurable degradation — watch and triage',
      triage_state: 'workflow',
      workflow_state: 'blocked',
      freshness: 'delayed',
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
const renderInbox = eval('(' + grab('renderInbox') + ')');
const html = renderInbox();

// Title leads the main column; trailing mono id comes after title (data-inbox-id attr may precede)
const titleAt = html.indexOf('class="title">Automatic usage capture');
const monoIdAt = html.indexOf('class="meta mono">agent-plugins:DO-19');
assert.ok(titleAt > 0, 'title cell missing');
assert.ok(monoIdAt > titleAt, 'title must appear before the trailing mono id cell');
const mainSlice = html.slice(html.indexOf('class="inbox-main"'), monoIdAt);
assert.match(mainSlice, /class="title">Automatic usage capture/);
assert.match(mainSlice, /class="consequence">Measurable degradation/);
assert.match(html, /<details class="why-details"><summary>Why this priority\?<\/summary>/);
assert.match(html, /tabindex="0"/);
assert.match(html, /role="button"/);
assert.match(html, /data-inbox-id="agent-plugins:DO-19"/);
assert.match(html, /recurrence unknown/);  // R unknown must not look like measured zero
assert.match(html, /evidence age unknown|delayed/);
assert.match(html, /R unknown/);  // formula disclosure labels unknown
// Measured zero is labelled observed; unknown must not render as a bare 0.00 for R
assert.match(html, /R unknown/);

assert.match(template, /\.why-details/);
assert.match(template, /overflow-wrap:anywhere/);
assert.match(dashboard, /Why this priority\?/);
// Bundler may minify the function name; assert the gate's observable predicates ship.
assert.match(dashboard, /inbox-priority-v1/);
assert.match(dashboard, /kind===\"inbox\"|kind==='inbox'|\"inbox\"===.\.kind|'inbox'===.\.kind|kind:"inbox"|kind === \"inbox\"/);

console.log('PASS renderInbox row contract (title-first, Why disclosure, keyboard, unknown vs zero)');
console.log('PASS inbox UI contracts');
