import {App} from '@modelcontextprotocol/ext-apps';

const $ = id => document.getElementById(id);
const http = Boolean(globalThis.DEVOBS_VIEWER);
const app = http ? null : new App({name: 'Developer observability', version: '0.1.2'});
const colors = {
  regressed: '#b3261e', blocked: '#d4583f', in_progress: '#2457a6', untested: '#cfd2ce',
  parked: '#d9a441', resolved: '#25684c', new: '#2457a6', reoccurred: '#9a5b00',
  fixed: '#25684c', worked: '#cfd2ce', inconclusive: '#8d9397'
};
const labels = {
  regressed: 'Regressed', blocked: 'Blocked', in_progress: 'In progress', untested: 'Untested',
  parked: 'Parked', resolved: 'Resolved', new: 'New', reoccurred: 'Failed again',
  fixed: 'Fixed', worked: 'Worked on', inconclusive: 'Inconclusive'
};
const PRESETS = ['Now', 'Last test run', '1 h', '6 h', '24 h', '7 d', 'This PR'];
const PRESET_FROM = {'1 h': 'now-1h', '6 h': 'now-6h', '24 h': 'now-24h', '7 d': 'now-7d'};

let data = {issues: [], rounds: [], runs: [], lists: {projects: [], prs: []}};
let project = 'agent-plugins', pr = 'current', round = null, scope = 'now';
let from = null, to = null, run = null, openGroup = null, showAll = false, drawer = null;
let keyOn = false, jobsOn = false, cycAll = false, statsOn = false;
let timeLabel = 'Now', generation = 0, lastFocus = null, openerSelector = null, dragging = null;

function prUnset(value) {
  return !value || value === 'current';
}

function prNumber() {
  const chosen = prUnset(pr) ? (data.pr || pr) : pr;
  return String(chosen || '').replace(/^#/, '');
}

function publicRef(ref) {
  if (!ref) return '';
  const raw = String(ref);
  const check = raw.match(/^check:([^:]+)/);
  if (check) return ` · run ${esc(check[1].split('-')[0])}`;
  return ` · ${esc(raw)}`;
}

function openerFor(id, node) {
  const value = CSS.escape(String(id));
  if (node && node.classList && node.classList.contains('act') && node.dataset.open === String(id)) {
    return `.need .act[data-open="${value}"]`;
  }
  return `.rows .row[data-open="${value}"]`;
}

const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const tool = async (name, args) => {
  const r = await app.callServerTool({name, arguments: args});
  const d = r.structuredContent ?? JSON.parse(r.content?.find(x => x.type === 'text')?.text ?? '{}');
  if (r.isError || d.error) throw Error(d.error);
  return d;
};

function pad(n) { return String(n).padStart(2, '0'); }

function istParts(value) {
  if (!value) return null;
  const d = new Date(value);
  if (Number.isNaN(+d)) return null;
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: 'short', day: 'numeric',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  }).formatToParts(d).map(x => [x.type, x.value]));
  return parts;
}

function formatTime(value, withDate = false) {
  const p = istParts(value);
  if (!p) return '';
  const clock = `${p.hour}:${p.minute}`;
  if (!withDate && isToday(value)) return clock;
  return `${Number(p.day)} ${p.month} ${clock}`;
}

function isToday(value) {
  return new Date(value).toLocaleDateString('en-CA', {timeZone: 'Asia/Kolkata'})
    === new Date().toLocaleDateString('en-CA', {timeZone: 'Asia/Kolkata'});
}

function textInput(value) {
  const p = istParts(value);
  if (!p) return '';
  const month = String(['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'].indexOf(p.month) + 1).padStart(2, '0');
  return `${p.year}-${month}-${pad(p.day)} ${p.hour}:${p.minute}`;
}

function parseIstInput(value) {
  const text = String(value || '').trim();
  if (!text) return null;
  const match = text.match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
  if (!match) return null;
  return `${match[1]}-${match[2]}-${match[3]}T${match[4]}:${match[5]}:00+05:30`;
}

function relativeName(fromValue, toValue) {
  if (fromValue === 'now-1h' && toValue === 'now') return '1 h';
  if (fromValue === 'now-6h' && toValue === 'now') return '6 h';
  if (fromValue === 'now-24h' && toValue === 'now') return '24 h';
  if (fromValue === 'now-7d' && toValue === 'now') return '7 d';
  return null;
}

function windowRangeLabel(fromValue, toValue) {
  const named = relativeName(fromValue, toValue);
  if (named) return named;
  if (fromValue && toValue) {
    const start = formatTime(fromValue, !isToday(fromValue));
    const end = toValue === 'now' ? 'now' : formatTime(toValue, !isToday(toValue));
    if (start && end) return `${start}–${end}`;
  }
  return null;
}

function currentPrs() {
  const rows = data.lists?.prs || [];
  const forProject = rows.filter(row => !row.project || row.project === project);
  return forProject.length ? forProject : rows;
}

function currentPrRow() {
  const wanted = String(pr || '').replace(/^#/, '');
  return currentPrs().find(row => String(row.pr) === wanted) || currentPrs()[0];
}

function latestPr() {
  return currentPrs()[0] || null;
}

function applyCascade(change) {
  const lists = data.lists || {projects: [], prs: []};
  if ('project' in change) {
    project = change.project;
    const prs = (lists.prs || []).filter(row => row.project === project);
    const chosen = prs[0] || (lists.prs || [])[0];
    pr = String(chosen?.pr || 'current');
    round = chosen?.latest_round ?? null;
    return;
  }
  if ('pr' in change) {
    pr = String(change.pr).replace(/^#/, '');
    const match = (lists.prs || []).find(row => String(row.pr) === pr);
    if (match?.project) project = match.project;
    round = match?.latest_round ?? null;
    return;
  }
  if ('round' in change) {
    round = change.round === 'current' ? (currentPrRow()?.latest_round ?? null) : Number(change.round);
  }
}

function urlState() {
  const q = new URL(location.href).searchParams;
  if (q.has('project')) project = q.get('project');
  if (q.has('pr')) pr = q.get('pr').replace(/^#/, '');
  if (q.has('round')) {
    round = q.get('round') === 'current' ? 'current' : Number(q.get('round'));
    scope = `round:${round}`;
  }
  if (q.has('run')) {
    run = q.get('run');
    scope = 'window';
    timeLabel = run === 'last' ? 'Last test run' : 'Test run';
  } else if (q.has('from') && q.has('to')) {
    from = q.get('from');
    to = q.get('to');
    scope = 'window';
    timeLabel = relativeName(from, to) || (from === 'pr' ? 'This PR' : 'Custom');
  } else if (q.has('scope')) {
    scope = q.get('scope');
  }
  if (q.has('group')) openGroup = q.get('group');
  if (q.has('drawer')) drawer = q.get('drawer');
  keyOn = q.get('key') === '1';
  jobsOn = q.get('jobs') === 'open';
  cycAll = q.get('cycles') === 'all';
  statsOn = q.get('stats') === 'open';
}

function updateUrl() {
  const u = new URL(location.href);
  for (const key of ['project', 'pr', 'round', 'scope', 'from', 'to', 'run', 'group', 'drawer', 'key', 'jobs', 'cycles', 'stats']) {
    u.searchParams.delete(key);
  }
  if (project) u.searchParams.set('project', project);
  if (pr) u.searchParams.set('pr', pr);
  if (run) {
    u.searchParams.set('run', run);
  } else if (from && to) {
    u.searchParams.set('from', from);
    u.searchParams.set('to', to);
  } else if (round != null && !Number.isNaN(Number(round))) {
    u.searchParams.set('round', String(round));
  }
  if (openGroup) u.searchParams.set('group', openGroup);
  if (drawer) u.searchParams.set('drawer', drawer);
  if (drawer && keyOn) u.searchParams.set('key', '1');
  if (drawer && jobsOn) u.searchParams.set('jobs', 'open');
  if (drawer && cycAll) u.searchParams.set('cycles', 'all');
  if (statsOn) u.searchParams.set('stats', 'open');
  history.replaceState(null, '', u);
}

function issuesQuery() {
  const q = new URLSearchParams({project, include: 'trail,jobs,rollup'});
  if (pr && pr !== 'current') q.set('pr', pr);
  if (run) q.set('run', run);
  else {
    if (round != null && !Number.isNaN(Number(round))) q.set('round', String(round));
    else q.set('scope', scope);
    if (from && to) {
      q.set('from', from);
      q.set('to', to);
    }
  }
  return q;
}

async function load() {
  const request=++generation;
  try {
    $('error').hidden = true;
    const q = issuesQuery();
    const result = http
      ? await (await fetch(`/api/issues?${q}`)).json()
      : await tool('observability_issues', {
          project_id: project, pr, scope, from_time: from, to_time: to,
          round: round != null ? String(round) : undefined,
          run: run || undefined, include: ['trail', 'jobs', 'rollup']
        });
    if(request!==generation)return;
    if (result.error) throw Error(result.error);
    data = result;
    if (result.pr && prUnset(pr)) pr = String(result.pr).replace(/^#/, '');
    if (result.round != null && run == null && !(from && to)) round = result.round;
    if (result.run_note && !result.run) timeLabel = result.run_note;
    else if (from && to && !run) timeLabel = windowRangeLabel(from, to) || timeLabel;
    else if (result.run && result.run.recorded) timeLabel = runLabel(result.run);
    render();
  } catch (e) {
    if(request!==generation)return;
    $('error').hidden = false;
    $('error').textContent = `Unable to load issues · ${e.message}`;
  }
}

function runLabel(row, fallback = 'run time not recorded') {
  if (!row) return fallback;
  const start = row.started_at || row.start || row.installed_at;
  const end = row.ended_at || row.end;
  const prLabel = row.pr ? `#${String(row.pr).replace(/^#/, '')}` : (pr ? `#${pr}` : '');
  const roundLabel = row.round != null ? ` R${row.round}` : '';
  if (!start || !end) return `${prLabel}${roundLabel} run · ${fallback}`.trim();
  return `${prLabel}${roundLabel} run · ${formatTime(start)}–${formatTime(end)}`.replace(/^\s+/, '');
}

function lastRecordedRun() {
  const wanted = String(pr || data.pr || '').replace(/^#/, '');
  const runs = [...(data.runs || [])].filter(row => {
    const recorded = (row.started_at || row.installed_at) && (row.ended_at || row.end);
    if (!recorded) return false;
    if (!wanted || wanted === 'current') return true;
    return String(row.pr || '').replace(/^#/, '') === wanted;
  });
  if (!runs.length) return null;
  return runs.sort((a, b) => {
    const ta = new Date(a.started_at || a.installed_at).getTime();
    const tb = new Date(b.started_at || b.installed_at).getTime();
    return ta - tb;
  }).at(-1);
}

function setPreset(name) {
  closePops();
  run = null;
  from = null;
  to = null;
  timeLabel = name;
  if (name === 'Now') {
    scope = round != null ? `round:${round}` : 'now';
    updateUrl();
    load();
    return;
  }
  if (name === 'Last test run') {
    const last = lastRecordedRun();
    run = 'last';
    scope = 'window';
    from = null;
    to = null;
    if (!last || !((last.started_at || last.installed_at) && (last.ended_at || last.end))) {
      const prLabel = `#${prNumber()}`;
      timeLabel = `no ${prLabel} run yet`;
      $('time-label').textContent = timeLabel;
      updateUrl();
      load();
      return;
    }
    timeLabel = runLabel(last);
    updateUrl();
    load();
    return;
  }
  scope = 'window';
  if (name === 'This PR') {
    const opened = data.pull_request?.opened_at;
    if (!opened) {
      timeLabel = 'PR opened time not recorded';
      $('time-label').textContent = timeLabel;
      updateUrl();
      render();
      return;
    }
    from = opened;
    to = 'now';
  } else if (PRESET_FROM[name]) {
    from = PRESET_FROM[name];
    to = 'now';
  }
  updateUrl();
  load();
}

function setWindow() {
  from = parseIstInput($('from').value);
  to = parseIstInput($('to').value);
  if (!from || !to) return;
  run = null;
  scope = 'window';
  timeLabel = windowRangeLabel(from, to) || [textInput(from), textInput(to)].filter(Boolean).join('–') || 'Custom';
  updateUrl();
  load();
}

function setRun(id) {
  const row = (data.runs || []).find(item => String(item.id || item.run_id) === String(id));
  closePops();
  if (!row || !((row.started_at || row.installed_at) && (row.ended_at || row.end))) {
    timeLabel = 'run time not recorded';
    $('time-label').textContent = timeLabel;
    run = null;
    from = null;
    to = null;
    updateUrl();
    render();
    return;
  }
  run = String(id);
  from = null;
  to = null;
  scope = 'window';
  timeLabel = runLabel(row);
  updateUrl();
  load();
}

function closePops() {
  for (const id of ['project-pop', 'pr-pop', 'round-pop', 'time-pop']) {
    const node = $(id);
    if (node) node.hidden = true;
    const button = $(id.replace('-pop', ''));
    if (button) button.setAttribute('aria-expanded', 'false');
  }
}

function toggle(id) {
  const pop = $(id);
  const wasHidden = pop.hidden;
  closePops();
  pop.hidden = !wasHidden ? true : false;
  const button = $(id.replace('-pop', ''));
  if (button) button.setAttribute('aria-expanded', String(!pop.hidden));
}

function breadcrumbRound(selectedRound, selectedRun, runRecord, windowView) {
  // A selected run takes its own round; other window views show a dash.
  if (selectedRun) {
    const value = runRecord && runRecord.round != null ? Number(runRecord.round) : null;
    return value != null && !Number.isNaN(value) ? value : null;
  }
  if (windowView) return null;
  const value = selectedRound != null ? Number(selectedRound) : null;
  return value != null && !Number.isNaN(value) ? value : null;
}

function scopeBar() {
  $('project-label').textContent = (data.lists?.projects || []).find(row => row.id === project)?.label || 'Agent Plugins';
  const row = currentPrRow();
  $('pr-label').textContent = row ? `#${row.pr}` : (pr && pr !== 'current' ? `#${pr}` : '');
  const shown = breadcrumbRound(round, run, data.run, Boolean((from && to) || scope === 'window'));
  $('round-label').textContent = shown != null ? `R${shown}` : 'R—';
  $('time-label').textContent = timeLabel;
}

function isWindow() {
  return Boolean(run || (from && to) || scope === 'window' || data.scope === 'window');
}

function groupByState() {
  // Render the server-computed state / window_reason; never recompute it here.
  const states = isWindow()
    ? ['regressed', 'new', 'reoccurred', 'fixed', 'worked', 'inconclusive']
    : ['regressed', 'blocked', 'in_progress', 'untested', 'parked', 'resolved'];
  return states.map(s => [s, data.issues.filter(i => isWindow() ? i.window_reason === s : i.state === s)])
    .filter(([, list]) => list.length);
}

function needWhat(i) {
  if (i.state === 'regressed') return 'Failed after resolution';
  const n = i.attempts || 0;
  // Blocked with no failed attempt is a hold set on the list or lane, not a broken fix.
  return n ? `Blocked · ${n} failure${n === 1 ? '' : 's'}` : 'Blocked on the list · no failed runs';
}

function needRows() {
  const failures = data.issues
    .filter(i => ['regressed', 'blocked'].includes(i.state))
    .sort((a, b) => (b.state === 'regressed') - (a.state === 'regressed'))
    .slice(0, 2);
  const fresh = data.issues.filter(i => i.state === 'untested').length;
  const rows = failures.map(i => `<div class="need" title="${esc(i.last_evidence?.summary || i.summary)}"><span class="id mono"><span class="dot" style="background:${colors[i.state]}"></span>${esc(i.id)}</span><span class="what">${esc(needWhat(i))}</span><button class="act" data-open="${esc(i.id)}">Review</button></div>`);
  if (fresh && rows.length < 3) {
    rows.push(`<div class="need"><span class="id mono"><span class="dot" style="background:${colors.untested}"></span>${fresh} untested</span><span class="what">No attempts</span><button class="act" data-group="untested">Show</button></div>`);
  }
  return rows.length ? rows.join('') : '<div class="empty">Nothing needs your attention</div>';
}

function lastEvidence(i) {
  const runScoped = i.check_outcome != null || i.check_at;
  const e = runScoped
    ? {at: i.check_at, kind: i.check_outcome, summary: i.check_reason}
    : (i.last_evidence || {});
  if (!e.at) return ['', 'muted', 'No check on record'];
  const kind = ['pass', 'fixed', 'resolved', 'passed'].includes(e.kind) ? 'pass'
    : ['fail', 'review_failed', 'owner_rejected', 'not_fixed', 'failed'].includes(e.kind) ? 'fail'
    : (e.kind === 'inconclusive' || e.kind === 'blocked' || e.kind === 'stopped') ? 'inconclusive' : 'run';
  const mark = kind === 'pass' ? '✓ ' : kind === 'fail' ? '× ' : kind === 'inconclusive' ? '○ ' : '● ';
  return [`${mark}${formatTime(e.at, !isToday(e.at))}`, kind, `${i.check_reason || e.summary || e.kind} · ${formatTime(e.at, true)}`];
}

function rows(list, key) {
  const ordered = [...list].sort((a, b) => (b.state === 'regressed') - (a.state === 'regressed') || String(b.last_seen_at || '').localeCompare(String(a.last_seen_at || '')));
  const shown = showAll ? ordered : ordered.slice(0, 8);
  return `<div class="rows">${shown.map(i => {
    const [t, c, tip] = lastEvidence(i);
    const carried = i.origin_label && String(i.origin_label).includes('carried')
      ? `<span class="muted origin"> · ${esc(i.origin_label)}</span>` : '';
    return `<button class="row" data-open="${esc(i.id)}" title="${esc(tip)}"><span class="mono">${esc(i.id)}</span><span class="title" title="${esc(i.title)}">${esc(i.title)}${carried}</span>${cue(i)}<span class="e ${c}">${esc(t)}</span></button>`;
  }).join('')}${ordered.length > 8 && !showAll ? `<button class="more" data-more="${esc(key)}">Show all ${ordered.length}</button>` : ''}</div>`;
}

function headline() {
  const counts = data.counts || {};
  const byState = counts.by_state || {};
  const byReason = counts.by_reason || {};
  const total = data.issues.length;
  const prLabel = `#${prNumber()}`;
  const rLabel = data.round != null ? `R${data.round}` : (round != null ? `R${round}` : '');
  if (data.run_note && !data.run) {
    const other = data.last_other_run ? `last: ${runLabel(data.last_other_run)}` : '';
    return `${esc(data.run_note)}${other ? `<div class="d" style="margin-top:8px;font-size:1rem">${esc(other)}</div>` : ''}`;
  }
  if (isWindow()) {
    if (data.run && (counts.tested != null || byReason.inconclusive || byReason.fixed)) {
      const tested = counts.tested ?? total;
      const fixed = counts.fixed ?? byReason.fixed ?? 0;
      const inconclusive = counts.inconclusive ?? byReason.inconclusive ?? 0;
      const bits = [`${tested} tested`, `${fixed} fixed`, `${inconclusive} inconclusive`];
      if (byReason.regressed) bits.splice(1, 0, `<span class="bad">Regressed ${byReason.regressed}</span>`);
      return `${bits.join('<span class="d">·</span>')}<div class="d" style="margin-top:8px;font-size:1rem">${esc(runLabel(data.run) || timeLabel)}</div>`;
    }
    const bits = [`${total} <span class="d">in window</span>`];
    if (byReason.new) bits.push(`New ${byReason.new}`);
    if (byReason.regressed) bits.push(`<span class="bad">Regressed ${byReason.regressed}</span>`);
    if (byReason.reoccurred) bits.push(`Failed again ${byReason.reoccurred}`);
    if (byReason.fixed) bits.push(`Fixed ${byReason.fixed}`);
    if (byReason.inconclusive) bits.push(`Inconclusive ${byReason.inconclusive}`);
    const quiet = data.quiet_excluded;
    const runBit = data.run ? runLabel(data.run) : timeLabel;
    return `${bits.join('<span class="d">·</span>')}${quiet ? `<span class="d">·</span>${quiet} quiet` : ''}<div class="d" style="margin-top:8px;font-size:1rem">${esc(runBit)}</div>`;
  }
  const blocked = byState.blocked || 0;
  const regressed = byState.regressed || 0;
  const gate = data.gate || {};
  const verified = gate.verified;
  const threshold = gate.threshold;
  const gateText = typeof threshold === 'number' ? ((verified ?? 0) >= threshold ? `${verified} verified · gate ${threshold} ✓` : `${verified ?? 0}/${threshold} verified`) : (typeof verified === 'number' ? `${verified} verified` : '');
  const last = data.last_fail?.at ? `last fail ${formatTime(data.last_fail.at)}` : '';
  // gate.threshold is the list's stored merge bar (BCL gate.merge_previous_pr_threshold), not its issue count.
  const gateHTML = gateText && typeof threshold === 'number' ? `<span title="Merge gate: ${threshold} verified fixes on this list before the previous PR can merge">${gateText}</span>` : gateText;
  const parts = [prLabel, rLabel, regressed ? `<span class="bad">${regressed} regressed</span>` : null, blocked ? `<span class="bad">${blocked} blocked</span>` : null, gateHTML, last].filter(Boolean);
  return parts.join('<span class="d">·</span>');
}

const hotfixLabels = {
  planned: 'Planned', verified: 'Candidate verified', authorized: 'Authorized to merge',
  merged: 'Merged, rollover pending', rollover_registered: 'Successor registered',
  complete: 'Complete'
};

function hotfixCard(row) {
  if (!row) return '';
  const link = (url, label) => url
    ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${label}</a>` : '';
  const counts = [row.carried_count != null ? `${row.carried_count} carried` : '',
                  row.parked_count != null ? `${row.parked_count} parked` : ''].filter(Boolean);
  return `<section class="hotfix-card" aria-labelledby="hotfix-title">
    <h2 id="hotfix-title">Hotfix</h2>
    <p><strong>${esc(row.title)}</strong> · ${esc(hotfixLabels[row.phase] || 'Unknown stage')}</p>
    <p>${[link(row.source_pr, 'Source PR'), link(row.successor_pr, 'Successor PR'),
          row.head ? `<code>${esc(row.head.slice(0, 12))}</code>` : '', ...counts.map(esc)].filter(Boolean).join(' · ')}</p>
    ${row.next_action ? `<p>${esc(row.next_action)}</p>` : ''}
    ${[['verification', 'Verification'], ['authority', 'Owner decision'], ['rollover', 'Rollover']].map(([facet, label]) =>
      `<details data-hotfix-facet="${facet}"><summary>${label}</summary><div aria-live="polite"></div></details>`).join('')}
  </section>`;
}

async function loadHotfixFacet(node) {
  if (!data.hotfix) return;
  for (const other of node.parentElement.querySelectorAll('details[open]')) {
    if (other !== node) other.open = false;
  }
  if (node.dataset.loaded) return;
  const body = node.querySelector('div');
  node.dataset.loaded = 'pending';
  body.textContent = 'Loading…';
  const args = {project_id: project, pr: prNumber(), hotfix_id: data.hotfix.id, facet: node.dataset.hotfixFacet};
  try {
    const response = http ? await (await fetch('/tool', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name: 'observability_hotfix', arguments: args})
    })).json() : null;
    if (response?.isError) throw Error('Hotfix details unavailable');
    const result = http ? response.structuredContent : await tool('observability_hotfix', args);
    const rows = Object.entries(result?.detail || {}).filter(([, value]) => value != null);
    body.replaceChildren(...rows.map(([key, value]) => {
      const p = document.createElement('p');
      p.textContent = `${key.replaceAll('_', ' ')}: ${Array.isArray(value) ? value.join(', ') : value}`;
      return p;
    }));
    if (!rows.length) body.textContent = 'No evidence recorded for this section.';
    node.dataset.loaded = 'yes';
  } catch {
    delete node.dataset.loaded;
    body.textContent = 'Could not load this section. Close and reopen to retry.';
  }
}

function renderNow() {
  const groups = groupByState();
  const total = data.issues.length || 1;
  const legendItems = groups.map(([s]) => [s, labels[s] || s]);
  let h = `<div class="headline">${headline()}</div><div class="sbar" role="img" aria-label="Issue status mix">${groups.map(([s, list]) => `<span style="width:${list.length / total * 100}%;background:${colors[s]}" title="${labels[s]} ${list.length}"></span>`).join('')}</div><div class="legend">${legendItems.map(([s, l]) => `<span title="${l}"><i style="background:${colors[s]}"></i>${l}</span>`).join('')}</div>`;
  if (!isWindow()) h += `<h2 class="section-title">Needs you</h2><div class="list">${needRows()}</div>`;
  h += hotfixCard(data.hotfix);
  h += `<h2 class="section-title">Issues</h2><div class="list">`;
  for (const [s, list] of groups) {
    const expanded = openGroup === s;
    h += `<button class="grp" data-toggle="${s}" aria-expanded="${expanded}" title="${esc(labels[s])}"><span class="dot" style="background:${colors[s]}"></span>${labels[s]} <span class="n">${list.length}</span><span class="chev">›</span></button>${expanded ? rows(list, s) : ''}`;
  }
  if (!isWindow()) h += statsHTML();
  return h + '</div>';
}

// ---- v4 trail (SPEC-trail.md): renders only from the API's include=trail,jobs,rollup payload.
const STEP = {first_fail: 'First failing run', regressed: 'Failed again after fix', root_cause: 'Root cause identified', fix_verified: 'Fix verified'};
const PVT = {derived: 'From notes: read from tracker notes, a proxy time or chat, not recorded as data', missing: 'Not recorded', recorded: 'Recorded by the tracker or a job receipt'};
function fmtD(ms) {
  if (ms < 60000) return '<1 min';
  const m = Math.round(ms / 60000), h = Math.floor(m / 60);
  return h ? `${h} h${m % 60 ? ` ${m % 60} m` : ''}` : `${m} m`;
}
function pv(value, provenance, source) {
  if (value == null || provenance === 'missing') return `<span class="mis" title="${PVT.missing}">— not recorded</span>`;
  if (provenance === 'derived') return `<span class="drv" title="From notes${source ? ` · ${esc(source)}` : ''}">${value}</span>`;
  return value;
}
const nf = n => Number(n).toLocaleString('en-US');
const kfmt = n => n >= 1e6 ? `${(n / 1e6).toFixed(1)} M` : `${Math.round(n / 1e3)} k`;
const mkOf = s => s.status === 'pending' ? 'pending' : (s.provenance || 'missing');
function curSteps(i) { return (i.trail || []).filter(s => s.cycle === i.cycle); }
function cue(i) {
  const steps = curSteps(i);
  if (!steps.length) return '<span class="cue"></span>';
  const tip = steps.map(s => `${STEP[s.step]}: ${s.status === 'pending' ? 'not yet' : s.provenance === 'derived' ? 'from notes' : s.provenance === 'missing' ? 'not recorded' : 'recorded'}`).join(' · ');
  const dots = steps.map((s, k) => {
    const x = 6 + k * 14, m = mkOf(s);
    if (m === 'recorded') return `<circle cx="${x}" cy="7" r="4.5" fill="#61686c"/>`;
    if (m === 'derived') return `<circle cx="${x}" cy="7" r="4" fill="none" stroke="#61686c" stroke-width="1.6"/>`;
    if (m === 'missing') return `<line x1="${x - 4}" x2="${x + 4}" y1="7" y2="7" stroke="#8d9397" stroke-width="1.6"/>`;
    return `<circle cx="${x}" cy="7" r="4" fill="none" stroke="#c4c8c4" stroke-width="1.4" stroke-dasharray="2 2"/>`;
  }).join('');
  return `<span class="cue" title="Trail · ${esc(tip)}"><svg width="40" height="14" role="img" aria-label="Trail: ${esc(tip)}">${dots}</svg></span>`;
}
function tim(x, label) {
  if (!x) return '';
  const v = x.status === 'open'
    ? `<span class="mis">not yet</span>${x.so_far_ms != null ? ` <small>· ${fmtD(x.so_far_ms)} so far</small>` : ''}`
    : pv(x.ms != null ? fmtD(x.ms) : null, x.provenance, x.provenance === 'derived' ? 'starts or ends on a step from notes' : '');
  return `<div><span class="k">${label}</span><b>${v}</b></div>`;
}
function stepHTML(s) {
  if (s.status === 'pending') return `<li class="st pend"><span class="mk pending" aria-hidden="true"></span><div><div class="sl">${STEP[s.step]} · not yet</div>${s.note ? `<div class="sm">${esc(s.note)}</div>` : ''}</div><time></time></li>`;
  const fp = s.field_provenance || {};
  const ts = s.ts ? esc(formatTime(s.ts, true)) : null;
  const rid = s.run_id ? esc(s.run_id.length > 24 ? `${s.run_id.slice(0, 23)}…` : s.run_id) : null;
  const runTxt = rid ? `run <span class="mono" title="${esc(s.run_id)}">${pv(rid, fp.run_id, s.source)}</span>` : `run ${pv(null, 'missing')}`;
  const evd = s.evidence_url ? `<span class="evl" title="${esc(s.evidence_url)}">${pv('evidence ↗', fp.evidence_url, s.source)}</span>` : `evidence ${pv(null, 'missing')}`;
  return `<li class="st"><span class="mk ${mkOf(s)}" aria-hidden="true"></span><div><div class="sl">${STEP[s.step]}${s.provenance === 'derived' ? ` <span class="fn" title="${esc(s.source || 'tracker notes')}">· from notes</span>` : ''}</div>${s.what ? `<div class="sm">${esc(s.what)}</div>` : ''}${s.note ? `<div class="sm">${esc(s.note)}</div>` : ''}<div class="sm">${runTxt} · ${evd}</div></div><time>${pv(ts, fp.ts, s.source)}</time></li>`;
}
function cycleHTML(i, c) {
  const st = (i.trail || []).filter(s => s.cycle === c);
  const tm = (i.timing || []).find(x => x.cycle === c) || {};
  let h = '';
  st.forEach((s, k) => {
    h += stepHTML(s);
    const nx = st[k + 1];
    if (nx && nx.status === 'done' && s.status === 'done' && s.ts && nx.ts) {
      const p = [s, nx].some(z => z.field_provenance?.ts === 'missing') ? 'missing' : [s, nx].some(z => z.field_provenance?.ts !== 'recorded') ? 'derived' : 'recorded';
      const gap = new Date(nx.ts) - new Date(s.ts);
      if (gap >= 0) h += `<li class="gapl">${pv(`↓ ${fmtD(gap)}`, p, 'one end is from notes')}</li>`;
    }
  });
  return `<div class="tt">${tim(tm.ttr, 'To root cause')}${tim(tm.ttv, 'To verified')}</div><ol class="trail">${h}</ol>`;
}
function keyHTML() {
  return `<div class="key" role="note" aria-label="Key">
 <svg width="14" height="14" aria-hidden="true"><circle cx="7" cy="7" r="6.5" fill="#1f2326"/></svg><span>Recorded · stored by tracker or job receipt</span>
 <svg width="14" height="14" aria-hidden="true"><circle cx="7" cy="7" r="5.5" fill="#fff" stroke="#1f2326" stroke-width="2"/></svg><span><span class="drv">From notes</span> · read from notes or chat</span>
 <span class="mis" style="text-align:center">—</span><span>Not recorded · happened, nothing stored</span>
 <svg width="14" height="14" aria-hidden="true"><circle cx="7" cy="7" r="5.5" fill="#fff" stroke="#cfd2ce" stroke-width="2" stroke-dasharray="2.5 2"/></svg><span class="mis">Not yet · step not reached</span>
 <span class="h">Tokens</span>
 <span class="num">1,088,149</span><span>Official · from the provider</span>
 <span class="num"><span class="drv">≈ 412 k</span></span><span>Estimated · counted by us</span>
 <span class="mis">—</span><span>None · not recorded</span></div>`;
}
function modelTxt(j) {
  if (!j.model) return j.harness ? `<span title="harness: ${esc(j.harness)} · model not recorded">${pv(null, 'missing')}</span>` : pv(null, 'missing');
  return j.model_version ? esc(`${j.model} ${j.model_version}`) : `${esc(j.model)} <span class="mis" title="Model version not recorded">· version —</span>`;
}
function tokTxt(j) {
  if (j.tokens_source === 'official' && j.tokens != null) return nf(j.tokens);
  if (j.tokens_source === 'estimated' && j.tokens != null) return `<span class="drv" title="Estimated${j.tokens_method ? ` · ${esc(j.tokens_method)}` : ''}, not from the provider">≈ ${kfmt(j.tokens)}</span>`;
  return pv(null, 'missing');
}
function jobsHTML(i) {
  const J = i.jobs_usage || [];
  if (!J.length) return `<details class="jd" data-det="jobs"${jobsOn ? ' open' : ''}><summary>Jobs · 0</summary><div class="jsum" style="border:0">No jobs linked to this issue</div></details>`;
  const off = J.filter(j => j.tokens_source === 'official').reduce((a, j) => a + j.tokens, 0);
  const est = J.filter(j => j.tokens_source === 'estimated').reduce((a, j) => a + j.tokens, 0);
  const no = J.filter(j => j.tokens_source === 'none').length;
  const parts = [off ? `${nf(off)} official` : '', est ? `<span class="drv">≈ ${kfmt(est)}</span> estimated` : '', no ? `${no} not recorded` : ''].filter(Boolean).join(' · ');
  const lane = J.some(j => j.link_provenance === 'derived') ? '<div class="jsum" style="border:0;padding-top:0"><span class="drv" title="Credited through lane membership, not a finding id on the job">Some jobs</span> are credited through the lane</div>' : '';
  return `<details class="jd" data-det="jobs"${jobsOn ? ' open' : ''}><summary>Jobs · ${J.length}</summary><div class="jt"><span class="hd">Job</span><span class="hd">Model</span><span class="hd num">Tokens</span>${J.map(j => `<span title="${esc(j.job_id)}">${j.link_provenance === 'derived' ? `<span class="drv" title="Credited through the lane">${esc(String(j.phase).replace('_', ' '))}</span>` : esc(String(j.phase).replace('_', ' '))}</span><span>${modelTxt(j)}</span><span class="num">${tokTxt(j)}</span>`).join('')}</div><div class="jsum">Tokens: ${parts}</div>${lane}</details>`;
}
function trailHTML(i) {
  if (!i.trail) return '';
  const cycles = [...new Set(i.trail.map(s => s.cycle))];
  const cur = i.cycle, prev = cycles.filter(c => c !== cur);
  const after = (i.after || []).map(a => `<div class="gapl" style="padding-left:0;margin-top:8px">${esc(formatTime(a.ts, true))} · ${esc(a.text)}</div>`).join('');
  return `<h3 class="trh">Trail${cur > 1 ? ` <span class="fn" style="font-weight:400">· cycle ${cur}</span>` : ''}<button class="keyb" data-key aria-expanded="${keyOn}" title="What solid, outlined, dotted and dashes mean">Key</button></h3>
 ${keyOn ? keyHTML() : ''}${cycleHTML(i, cur)}${after}
 ${prev.map(c => { const f = i.trail.find(s => s.cycle === c && s.step === 'fix_verified'); return `<details class="cyc" data-det="cycles"${cycAll ? ' open' : ''}><summary>Earlier fix · cycle ${c}${f && f.ts ? ` · verified ${esc(formatTime(f.ts))}` : ''}</summary>${cycleHTML(i, c)}</details>`; }).join('')}
 ${jobsHTML(i)}`;
}
function statsHTML() {
  const R = data.rollup;
  if (!R) return '';
  const m = (x, closed) => x ? `${pv(x.ms != null ? fmtD(x.ms) : null, x.provenance, 'median includes steps from notes')}${x.inputs != null && x.inputs !== closed ? ` <span class="mis" title="Closed cycles with both ends dated">· ${x.inputs} of ${closed}</span>` : ''}` : '<span class="mis">none closed</span>';
  const btn = `<button class="grp" data-stats aria-expanded="${statsOn}" title="Median time to root cause and to verified, and token coverage, per round">Timing and tokens<span class="chev">›</span></button>`;
  if (!statsOn) return btn;
  return `${btn}<div class="stats"><div class="stg"><span class="hd">Scope</span><span class="hd">Median to root cause</span><span class="hd">Median to verified</span><span class="hd">Jobs with tokens</span>${R.map(r => `<span class="sc">${esc(r.scope)}${r.closed ? ` <span class="mis">· ${r.closed} closed</span>` : ''}</span><span class="num">${m(r.ttr_median, r.closed)}</span><span class="num">${m(r.ttv_median, r.closed)}</span><span class="num">${r.tokens.official + r.tokens.estimated} of ${r.jobs} jobs${r.tokens.estimated ? ` <span class="mis">· ${r.tokens.estimated} est.</span>` : ''}</span>`).join('')}</div></div>`;
}

function drawerHTML() {
  const i = data.issues.find(x => x.id === drawer);
  if (!i) return '';
  const f = i.first_seen || {};
  const ev = [...(i.events || [])].sort((a, b) => new Date(a.at) - new Date(b.at) || (a.kind === 'first_seen' ? -1 : 0));
  return `<div class="scrim" data-close></div><aside class="drawer" id="issue-drawer" role="dialog" aria-modal="true" aria-labelledby="drawer-title"><button class="x" data-close aria-label="Close">×</button><div class="mono muted">${esc(i.id)}</div><h2 id="drawer-title" tabindex="-1">${esc(i.title)}</h2><dl class="facts"><dt>Status</dt><dd>${esc(labels[i.state] || i.state)}</dd><dt>Area</dt><dd>${esc(i.area || 'Not recorded')}</dd><dt>Origin</dt><dd>${esc(i.origin_label || `${i.origin || ''}${i.origin_pr ? ` · PR #${i.origin_pr}` : ''}${i.carried_to ? ` → #${i.carried_to}` : ''}`)}</dd><dt>First seen</dt><dd>${f.at ? formatTime(f.at, true) : 'Not recorded'}</dd><dt>Last fail</dt><dd>${i.last_seen_at ? formatTime(i.last_seen_at, true) : 'No failure recorded'}</dd><dt>Attempts</dt><dd>${esc(i.attempts || 0)}</dd><dt>Lane</dt><dd>${esc(i.lane?.id || 'No lane')}</dd></dl>${trailHTML(i)}<details class="wk"><summary>What we know</summary><p>${esc(i.summary || 'No summary recorded.')}</p>${i.impact ? `<p>${esc(i.impact)}</p>` : ''}${i.done_when ? `<p>${esc(i.done_when)}</p>` : ''}</details><details class="wk"><summary>All events · ${ev.length}</summary><ul class="tl">${ev.map(e => `<li class="${e.kind === 'pass' ? 'pass-dot' : ['fail', 'review_failed', 'owner_rejected'].includes(e.kind) ? 'fail-dot' : e.kind === 'inconclusive' ? 'inconclusive-dot' : ''}"><time>${esc(formatTime(e.at, true))}</time><span>${esc(e.summary || e.kind)}${publicRef(e.ref)}</span></li>`).join('') || '<li><span class="muted">No events recorded</span></li>'}</ul></details><details data-raw="${esc(i.id)}"><summary>Raw data</summary><pre>${i.raw !== undefined ? esc(JSON.stringify(i.raw, null, 2)) : 'Loading…'}</pre></details></aside>`;
}

function recentRuns() {
  const cutoff = Date.now() - 48 * 3600000;
  return (data.runs || []).filter(row => {
    const start = new Date(row.started_at || row.installed_at || 0).getTime();
    return start >= cutoff;
  }).sort((a, b) => new Date(b.started_at || b.installed_at || 0) - new Date(a.started_at || a.installed_at || 0));
}

function setupPopovers() {
  const projects = data.lists?.projects || [{id: project, label: 'Agent Plugins'}];
  $('project-choices').innerHTML = projects.map(row => `<button class="chip" data-project="${esc(row.id)}" aria-current="${row.id === project}">${esc(row.label)}</button>`).join('');
  $('pr-choices').innerHTML = currentPrs().map(row => {
    const detail = row.status === 'merged' ? 'merged' : `${row.open ?? 0} open`;
    const extra = row.cycle != null ? ` · c${row.cycle}` : '';
    return `<button class="chip" data-pr="${esc(row.pr)}" aria-current="${String(row.pr) === String(pr)}"><span>#${esc(row.pr)}${extra}</span><span class="meta">${esc(detail)}</span></button>`;
  }).join('') || '<div class="muted">No pull requests recorded</div>';
  const rounds = (data.rounds || []).filter(row => String(row.pr) === String(pr) && row.round != null)
    .sort((a, b) => Number(b.round) - Number(a.round));
  $('round-choices').innerHTML = rounds.map(row => {
    const live = row.live ? ' live' : '';
    const counts = [row.found ? `found ${row.found}` : null, row.fixed ? `fixed ${row.fixed}` : null, row.regressed ? `regressed ${row.regressed}` : null].filter(Boolean).join(' · ');
    return `<button class="chip" data-round="${esc(row.round)}" aria-current="${Number(row.round) === Number(round)}"><span>R${esc(row.round)}${live}</span><span class="meta">${esc(counts || 'no movement recorded')}</span></button>`;
  }).join('') || '<div class="muted">No rounds recorded</div>';
  $('presets').innerHTML = PRESETS.map(name => `<button data-preset="${name}" aria-current="${timeLabel === name || (name === 'Last test run' && run === 'last')}">${name}</button>`).join('');
  $('from').value = from && !String(from).startsWith('now') ? textInput(from) : '';
  $('to').value = to && to !== 'now' ? textInput(to) : '';
  const snaps = [];
  for (const row of rounds.slice(0, 6)) {
    if (row.started_at && (row.ended_at || row.live)) {
      snaps.push(`<button class="chip" data-snap-from="${esc(row.started_at)}" data-snap-to="${esc(row.ended_at || 'now')}">#${esc(row.pr)} R${esc(row.round)}</button>`);
    }
  }
  for (const row of recentRuns().slice(0, 8)) {
    const recorded = (row.started_at || row.installed_at) && (row.ended_at || row.end);
    const label = recorded ? runLabel(row) : `${row.pr ? '#' + row.pr : ''} run · run time not recorded`.trim();
    if (recorded) snaps.push(`<button class="chip" data-run="${esc(row.id || row.run_id)}">${esc(label)}</button>`);
    else snaps.push(`<button class="chip" type="button" data-run-missing="${esc(row.id || row.run_id || '')}">${esc(label)}</button>`);
  }
  $('snaps').innerHTML = snaps.join('');
  drawHist();
}

function histRange() {
  const end = Date.now();
  return {start: end - 24 * 3600000, end, step: 30 * 60000};
}

function drawHist() {
  const hist = $('hist');
  const {start, end, step} = histRange();
  const bins = Array(48).fill(0);
  for (const issue of data.issues || []) {
    for (const event of issue.events || []) {
      const t = new Date(event.at).getTime();
      if (t >= start && t <= end) bins[Math.min(47, Math.floor((t - start) / step))] += 1;
    }
  }
  const max = Math.max(1, ...bins);
  const span = end - start;
  const bands = recentRuns().map(row => {
    const a = new Date(row.started_at || row.installed_at || 0).getTime();
    const b = new Date(row.ended_at || row.end || 0).getTime();
    if (!a || !b || !span) return null;
    const left = (a - start) / span * 100;
    const right = (b - start) / span * 100;
    if (right <= 0 || left >= 100) return null;
    const clippedLeft = Math.max(0, left);
    const clippedRight = Math.min(100, right);
    return {id: row.id || row.run_id, left: clippedLeft, width: Math.max(0.5, clippedRight - clippedLeft)};
  }).filter(Boolean);
  const windowStart = from && to && !String(from).startsWith('now') ? new Date(from).getTime() : (data.window?.from ? new Date(data.window.from).getTime() : start);
  const windowEnd = from && to && to !== 'now' ? new Date(to).getTime() : (data.window?.to ? new Date(data.window.to).getTime() : end);
  hist.innerHTML = bands.map(band => `<span class="run-band" data-run="${esc(band.id)}" style="position:absolute;left:${band.left}%;width:${band.width}%;top:0;bottom:0;background:#1f232614;cursor:pointer" title="Select this test run"></span>`).join('')
    + bins.map((n, i) => {
      const t = start + i * step;
      const dim = t < windowStart || t > windowEnd ? ' dim' : '';
      return `<i class="${dim}" data-bin="${i}" style="height:${Math.max(6, n / max * 100)}%"></i>`;
    }).join('')
    + `<span class="brush" hidden></span>`;
  const fromSlider = $('range-from'), toSlider = $('range-to');
  const a = Math.max(0, Math.min(47, Math.round((windowStart - start) / step)));
  const b = Math.max(0, Math.min(47, Math.round((windowEnd - start) / step)));
  fromSlider.value = Math.min(a, b);
  toSlider.value = Math.max(a, b);
}

function bucketFromX(clientX) {
  const rect = $('hist').getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
  return Math.max(0, Math.min(47, Math.floor(ratio * 48)));
}

function applyBrush(a, b, loadIt = false) {
  if (a > b) [a, b] = [b, a];
  const {start, step} = histRange();
  const snap = 5 * 60000;
  const fromMs = Math.round((start + a * step) / snap) * snap;
  const toMs = Math.round((start + (b + 1) * step) / snap) * snap;
  const fromDate = new Date(fromMs);
  const toDate = new Date(toMs);
  const local = d => {
    const p = istParts(d.toISOString());
    return `${p.year}-${pad(['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'].indexOf(p.month)+1)}-${pad(p.day)}T${p.hour}:${p.minute}:00+05:30`;
  };
  from = local(fromDate);
  to = local(toDate);
  run = null;
  scope = 'window';
  timeLabel = 'Custom';
  $('from').value = textInput(from);
  $('to').value = textInput(to);
  $('range-from').value = a;
  $('range-to').value = b;
  updateUrl();
  if (loadIt) load();
}

function bindHist() {
  const hist = $('hist');
  hist.onpointerdown = event => {
    if (event.target.closest('[data-run]')) return;
    dragging = {origin: bucketFromX(event.clientX), current: bucketFromX(event.clientX)};
    hist.setPointerCapture(event.pointerId);
    applyBrush(dragging.origin, dragging.current, false);
  };
  hist.onpointermove = event => {
    if (!dragging) return;
    dragging.current = bucketFromX(event.clientX);
    applyBrush(dragging.origin, dragging.current, false);
  };
  hist.onpointerup = event => {
    if (!dragging) return;
    dragging.current = bucketFromX(event.clientX);
    applyBrush(dragging.origin, dragging.current, true);
    dragging = null;
  };
}

function trapFocus(event) {
  const drawerNode = document.getElementById('issue-drawer');
  if (!drawerNode || event.key !== 'Tab') return;
  const nodes = [...drawerNode.querySelectorAll('button, [href], input, textarea, select, [tabindex]:not([tabindex="-1"])')];
  if (!nodes.length) return;
  const first = nodes[0], last = nodes[nodes.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    last.focus();
    event.preventDefault();
  } else if (!event.shiftKey && document.activeElement === last) {
    first.focus();
    event.preventDefault();
  }
}

function openDrawer(id) {
  lastFocus = document.activeElement;
  openerSelector = openerFor(id, lastFocus);
  drawer = id;
  showAll = showAll;
  updateUrl();
  render();
  requestAnimationFrame(() => {
    const close = document.querySelector('.drawer .x') || document.getElementById('drawer-title');
    close?.focus();
  });
}

function closeDrawer() {
  const returnTo = drawer;
  const selector = openerSelector;
  drawer = null;
  openerSelector = null;
  updateUrl();
  render();
  const row = (selector && document.querySelector(selector))
    || (returnTo ? document.querySelector(`.rows .row[data-open="${returnTo}"]`) : null);
  if (row) row.focus();
  else if (lastFocus && document.contains(lastFocus)) lastFocus.focus();
  lastFocus = null;
}

function render() {
  scopeBar();
  $('content').innerHTML = renderNow();
  $('layer').innerHTML = drawer ? drawerHTML() : '';
  setupPopovers();
  bindHist();
}

function scale(delta) {
  const current = Number(getComputedStyle(document.documentElement).getPropertyValue('--scale').trim()) || 1;
  const next = Math.max(1, Math.min(1.375, current + delta));
  document.documentElement.style.setProperty('--scale', next);
  try { localStorage.setItem('devobs-scale', String(next)); } catch {}
}

document.addEventListener('click', event => {
  const band = event.target.closest('[data-run]');
  if (band?.dataset.run) { setRun(band.dataset.run); return; }
  const missing = event.target.closest('[data-run-missing]');
  if (missing) {
    timeLabel = 'run time not recorded';
    $('time-label').textContent = timeLabel;
    return;
  }
  const b = event.target.closest('button');
  if (!b) {
    if (!event.target.closest('.popover')) closePops();
    return;
  }
  if (b.id === 'time') { toggle('time-pop'); return; }
  if (b.id === 'round') { toggle('round-pop'); return; }
  if (b.id === 'pr') { toggle('pr-pop'); return; }
  if (b.id === 'project') { toggle('project-pop'); return; }
  if (b.id === 'smaller') { scale(-0.0625); return; }
  if (b.id === 'larger') { scale(0.0625); return; }
  if (b.dataset.project) {
    applyCascade({project: b.dataset.project});
    run = from = to = null;
    scope = 'round:' + round;
    timeLabel = 'Now';
    closePops();
    updateUrl();
    load();
    return;
  }
  if (b.dataset.pr) {
    applyCascade({pr: b.dataset.pr});
    run = from = to = null;
    scope = 'round:' + round;
    timeLabel = 'Now';
    closePops();
    updateUrl();
    load();
    return;
  }
  if (b.dataset.round) {
    applyCascade({round: b.dataset.round});
    run = from = to = null;
    scope = 'round:' + round;
    timeLabel = 'Now';
    closePops();
    updateUrl();
    load();
    return;
  }
  if (b.dataset.open) { closePops(); openDrawer(b.dataset.open); return; }
  if (b.dataset.key !== undefined) { keyOn = !keyOn; updateUrl(); render(); document.querySelector('.drawer [data-key]')?.focus(); return; }
  if (b.dataset.stats !== undefined) { statsOn = !statsOn; updateUrl(); render(); document.querySelector('[data-stats]')?.focus(); return; }
  if (b.dataset.close !== undefined) { closeDrawer(); return; }
  if (b.dataset.toggle) {
    openGroup = openGroup === b.dataset.toggle ? null : b.dataset.toggle;
    showAll = false;
    updateUrl();
    render();
    return;
  }
  if (b.dataset.group) {
    openGroup = b.dataset.group;
    updateUrl();
    render();
    document.querySelector(`[data-toggle="${b.dataset.group}"]`)?.scrollIntoView({block: 'center'});
    return;
  }
  if (b.dataset.more) { showAll = true; render(); return; }
  if (b.dataset.preset) { setPreset(b.dataset.preset); return; }
  if (b.dataset.snapFrom) {
    from = b.dataset.snapFrom;
    to = b.dataset.snapTo;
    run = null;
    scope = 'window';
    timeLabel = 'Custom';
    updateUrl();
    load();
  }
});

// Raw data and job receipts are not in the list payload; fetch them from /api/issues/<id> when opened.
async function loadRaw(node) {
  const id = node.dataset.raw;
  const i = data.issues.find(x => x.id === id);
  const pre = node.querySelector('pre');
  if (!i || !pre || i.raw !== undefined) return;
  try {
    const q = issuesQuery();
    q.delete('include');
    const result = http
      ? await (await fetch(`/api/issues/${encodeURIComponent(id)}?${q}`)).json()
      : await tool('observability_issues', {
          project_id: project, pr, scope, from_time: from, to_time: to,
          round: round != null ? String(round) : undefined, run: run || undefined, issue_id: id
        });
    if (result.error) throw Error(result.error);
    const found = (result.issues || [])[0] || {};
    i.raw = found.raw ?? null;
    i.jobs = found.jobs;
    pre.textContent = JSON.stringify(i.raw, null, 2);
  } catch (e) {
    pre.textContent = 'Could not load raw data';
  }
}

document.addEventListener('toggle', event => {
  const node = event.target;
  if (node instanceof HTMLDetailsElement && node.dataset.hotfixFacet && node.open) { loadHotfixFacet(node); return; }
  if (node instanceof HTMLDetailsElement && node.dataset.raw && node.open) { loadRaw(node); return; }
  if (!(node instanceof HTMLDetailsElement) || !node.dataset.det) return;
  if (node.dataset.det === 'jobs') jobsOn = node.open;
  if (node.dataset.det === 'cycles') cycAll = node.open;
  updateUrl();
}, true);

document.addEventListener('keydown', event => {
  if (event.key === 'Escape') {
    if (inboxMode && evidenceDialog.open && wideInbox.matches) { dismissInboxIssue(); event.preventDefault(); return; }
    if (drawer) { closeDrawer(); event.preventDefault(); return; }
    closePops();
  }
  trapFocus(event);
});

$('from').onchange = setWindow;
$('to').onchange = setWindow;
$('range-from').onchange = () => applyBrush(Number($('range-from').value), Number($('range-to').value), true);
$('range-to').onchange = () => applyBrush(Number($('range-from').value), Number($('range-to').value), true);

// The user and agent read the same snapshot and evidence endpoints.
let inboxMode = false;
let inboxRequest = 0;
let evidenceRequest = 0;
let inboxPage = null;
let inboxScope = null;
let inboxOpener = null;
const evidenceDialog = $('inbox-evidence-dialog');
const wideInbox = matchMedia('(min-width: 1150px)');

function showInboxInspector() {
  if (!evidenceDialog.open) {
    if (wideInbox.matches) evidenceDialog.show();
    else evidenceDialog.showModal();
    $('inbox-close').focus({preventScroll: true});
  }
}
wideInbox.addEventListener('change', () => {
  if (!evidenceDialog.open) return;
  evidenceDialog.close();
  showInboxInspector();
});

function syncInboxRail() {
  for (const button of $('inbox-rail-views').querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.dataset.inboxView === $('inbox-view').value));
  }
  const group = $('inbox-rail-projects');
  const field = $('inbox-project');
  const present = [...group.querySelectorAll('button')];
  const options = Array.from(field.options);
  if (present.length !== options.length || present.some((button, i) => button.dataset.inboxProject !== options[i].value)) {
    group.replaceChildren(...options.map(option => {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.inboxProject = option.value;
      button.textContent = option.text;
      return button;
    }));
  }
  for (const button of group.querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button.dataset.inboxProject === field.value));
  }
}

function inboxRowControl(row, view) {
  const control = document.createElement(http ? 'a' : 'button');
  control.className = 'inbox-row';
  control.dataset.issueId = row.id;
  if (inboxSelected?.id === row.id) control.setAttribute('aria-current', 'true');
  if (http) control.href = inboxUrl(row).href;
  else control.type = 'button';
  control.innerHTML = `<span class="inbox-label">${esc(row.title)}</span>
    <span class="inbox-status-chip" data-state="${esc(row.state)}" data-flag="${esc(row.flag)}">${esc(row.state === 'Resolved' ? 'Recovered' : row.state)}${row.flag && view === 'open' ? ' · ' + esc(row.flag) : ''}</span>
    <span class="inbox-meta"><span>${esc(row.project)} · ${esc(row.band)} priority</span><code>${esc(row.id)}</code>
    ${row.last_seen ? '<span>Last seen ' + esc(formatTime(row.last_seen, true)) + ' IST</span>' : ''}</span>`;
  control.onclick = event => {
    if (http && (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)) return;
    event.preventDefault();
    openInboxIssue(row, control);
  };
  return control;
}

function renderInboxOverview(page, view, sort) {
  const overview = $('inbox-overview');
  overview.hidden = false;
  const highlights = $('inbox-highlights');
  highlights.hidden = view !== 'open';
  const labels = [['new', 'New'], ['regressions', 'Regressions'], ['needs_decision', 'Need a decision']];
  highlights.innerHTML = labels.map(([key, label]) => {
    const value = page.counts?.[key]?.value;
    const display = Number.isSafeInteger(value) && value >= 0 ? value : '—';
    return `<div><dt>${label}</dt><dd>${display}</dd></div>`;
  }).join('');
  const hero = $('inbox-hero');
  hero.replaceChildren();
  if (page.hero) {
    const heading = document.createElement('h2');
    heading.textContent = view === 'recovered' ? 'Latest recovery' : sort === 'latest' ? 'Latest issue' : 'Top issue';
    hero.append(heading, inboxRowControl(page.hero, view));
    if (page.hero.cause) {
      const cause = document.createElement('p');
      cause.className = 'inbox-hero-cause';
      cause.textContent = page.hero.cause;
      hero.append(cause);
    }
  }
  const days = (page.timeline || []).filter(day => /^\d{4}-\d{2}-\d{2}$/.test(day.day) && Number.isSafeInteger(day.count) && day.count >= 0);
  $('inbox-timeline').hidden = view !== 'open' || !days.length;
  const total = days.reduce((sum, day) => sum + day.count, 0);
  $('inbox-timeline-summary').textContent = `Failure timeline · ${total} recorded in ${days.length} days (UTC)`;
  $('inbox-timeline-days').replaceChildren(...days.map(day => {
    const li = document.createElement('li');
    const date = document.createElement('time');
    date.dateTime = day.day;
    date.textContent = day.day.slice(5);
    const value = document.createElement('strong');
    value.textContent = String(day.count);
    li.append(date, value);
    return li;
  }));
}

function issueFromUrl() {
  const id = new URL(location.href).searchParams.get('issue');
  return id?.includes(':') ? {id, project: id.split(':', 1)[0]} : null;
}

let inboxSelected = issueFromUrl();

function inboxUrl(issue) {
  const url = new URL(location.href);
  url.search = '';
  url.hash = '';
  url.searchParams.set('view', 'inbox');
  url.searchParams.set('sort', $('inbox-sort').value);
  if ($('inbox-view').value === 'recovered') url.searchParams.set('state', 'recovered');
  if ($('inbox-project').value) url.searchParams.set('project', $('inbox-project').value);
  if (issue) url.searchParams.set('issue', issue.id);
  return url;
}

function highlightInboxIssue() {
  for (const control of $('inbox-panel').querySelectorAll('[data-issue-id]')) {
    if (control.dataset.issueId === inboxSelected?.id) control.setAttribute('aria-current', 'true');
    else control.removeAttribute('aria-current');
  }
}

function dismissInboxIssue({updateUrl = true, restoreFocus = true} = {}) {
  ++evidenceRequest;
  const previousId = inboxSelected?.id;
  inboxSelected = null;
  highlightInboxIssue();
  if (evidenceDialog.open) evidenceDialog.close();
  const opener = inboxOpener?.isConnected ? inboxOpener
    : [...$('inbox-panel').querySelectorAll('[data-issue-id]')].find(node => node.dataset.issueId === previousId);
  if (restoreFocus) opener?.focus({preventScroll: true});
  inboxOpener = null;
  if (http && updateUrl && issueFromUrl()) history.replaceState(history.state, '', inboxUrl(null));
}

function openInboxIssue(issue, opener) {
  inboxOpener = opener;
  if (http && issueFromUrl()?.id !== issue.id) history.pushState(history.state, '', inboxUrl(issue));
  inspectInbox(issue);
}

async function inboxCall(path, name, args, params) {
  if (!http) return tool(name, args);
  const result = await (await fetch(path + '?' + new URLSearchParams(params))).json();
  if (result.error) throw Error(result.error);
  return result;
}

async function inspectInbox(issue) {
  inboxSelected = issue;
  highlightInboxIssue();
  const request = ++evidenceRequest;
  const panel = $('inbox-evidence');
  panel.textContent = 'Loading evidence…';
  $('inbox-copy-status').hidden = true;
  $('inbox-copy').hidden = !http;
  showInboxInspector();
  try {
    const snapshot = inboxPage.snapshot_id;
    const data = await inboxCall('/api/inbox/evidence', 'observability_inspect_issue',
      {project_id: issue.project, issue_id: issue.id, snapshot_id: snapshot, inbox: true, limit: 3},
      {project: issue.project, issue: issue.id, snapshot_id: snapshot, limit: 3});
    if (request !== evidenceRequest || !inboxMode) return;
    const timestamp = new Intl.DateTimeFormat('en-IN', {
      timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
    });
    const events = data.events.map(e => {
      const at = e.at ? new Date(e.at) : null;
      const checked = at && Number.isFinite(+at);
      const time = checked ? `<time datetime="${esc(e.at)}">${esc(timestamp.format(at))} IST</time>` : 'time not recorded';
      return `<li>${esc(e.outcome)} · ${time}</li>`;
    }).join('');
    panel.innerHTML = `<h3>${esc(data.title || issue.title || 'Issue')}</h3>
      <p class="inbox-meta"><span>${esc(data.state || issue.state || 'Unknown')}</span><span>${esc(issue.project)}</span><code>${esc(issue.id)}</code></p>
      <p>${esc(data.summary || 'No diagnostic summary is available.')}</p>
      <p><strong>Verification:</strong> ${esc(data.verification || 'Not recorded.')}</p>
      <p><strong>Next:</strong> ${esc(data.next_step || 'Review the evidence.')}</p>
      ${events ? '<ul>' + events + '</ul>' : '<p>No timestamped evidence is available.</p>'}`;
  } catch (error) {
    if (request !== evidenceRequest || !inboxMode) return;
    panel.textContent = error.message === 'snapshot_changed'
      ? 'The snapshot changed. Reload the Inbox before inspecting again.'
      : `Unable to load evidence: ${error.message}`;
  }
}

async function loadInbox(cursor) {
  const request = ++inboxRequest;
  const view = $('inbox-view').value;
  if (view === 'recovered') $('inbox-sort').value = 'latest';
  const sort = $('inbox-sort').value;
  const project = $('inbox-project').value;
  $('inbox-sort').disabled = view === 'recovered';
  const scope = JSON.stringify([view, sort, project]);
  const previous = inboxPage !== null && inboxScope === scope;
  function clearRows() {
    ++evidenceRequest;
    $('inbox-evidence').textContent = '';
    $('inbox-rows').textContent = '';
    $('inbox-hero').textContent = '';
    $('inbox-highlights').textContent = '';
    $('inbox-timeline-days').textContent = '';
    $('inbox-overview').hidden = true;
    $('inbox-more').hidden = true;
  }
  if (!cursor && !previous) {
    inboxPage = null;
    inboxScope = null;
    clearRows();
    $('inbox-coverage').hidden = true;
  }
  $('inbox-status').textContent = previous && !cursor ? 'Reloading snapshot…' : 'Loading snapshot…';
  $('inbox-more').disabled = true;
  try {
    const next = await inboxCall('/api/inbox', 'observability_inbox',
      {format: 'full', limit: 20, sort, view, ...(project ? {project_id: project} : {}), ...(cursor ? {cursor} : {})},
      {format: 'full', limit: 20, sort, state: view, ...(project ? {project} : {}), ...(cursor ? {cursor} : {})});
    if (request !== inboxRequest || !inboxMode) return;
    if (!cursor) clearRows();
    inboxPage = next;
    inboxScope = scope;
    const coverage = next.coverage || {};
    const stale = (coverage.sources || []).filter(r => r.status !== 'collected').map(r => `${r.source} (${r.status})`);
    const coverageNote = $('inbox-coverage');
    coverageNote.hidden = false;
    const stamp = coverage.last_collection_at;
    const lastRun = stamp
      ? `Last successful collection: ${formatTime(stamp, true)} IST.`
      : 'Last successful collection not recorded.';
    const behind = !stamp || Date.now() - Date.parse(stamp) > 3600_000;
    coverageNote.dataset.limited = String(Boolean(stale.length || behind));
    $('inbox-freshness').textContent = `${lastRun}${stamp && behind ? ' Collection is behind.' : ''}`;
    $('inbox-gaps').hidden = !stale.length;
    $('inbox-manual-help').hidden = !(coverage.sources || []).some(r => r.status === 'deferred');
    $('inbox-gap-count').textContent = `Coverage gaps in ${stale.length} source${stale.length === 1 ? '' : 's'}`;
    $('inbox-gap-list').replaceChildren(...stale.map(line => {
      const li = document.createElement('li');
      li.textContent = line;
      return li;
    }));
    const selector = $('inbox-project');
    const known = new Set(Array.from(selector.options, option => option.value));
    for (const value of next.projects || []) {
      if (value && !known.has(value)) {
        selector.add(new Option(value, value));
        known.add(value);
      }
    }
    syncInboxRail();
    if (!cursor) renderInboxOverview(next, view, sort);
    const rows = next.rows || [];
    for (const row of rows) {
      const li = document.createElement('li');
      li.append(inboxRowControl(row, view));
      $('inbox-rows').append(li);
    }
    $('inbox-status').textContent = !cursor && !next.hero && !rows.length
      ? view === 'recovered' ? 'No verified recoveries recorded in this snapshot.'
        : 'No open issues in this snapshot. Check Recovered for verified fixes.'
      : '';
    $('inbox-more').hidden = !next.paging?.cursor;
    if (!cursor && inboxSelected) inspectInbox(inboxSelected);
  } catch (error) {
    if (request !== inboxRequest || !inboxMode) return;
    $('inbox-status').textContent = previous
      ? cursor ? 'Could not load more issues. Try again.' : 'Reload failed. Showing the last loaded snapshot. Try Reload snapshot again.'
      : 'Unable to load Inbox. Try Reload snapshot again.';
  } finally {
    if (request === inboxRequest) $('inbox-more').disabled = false;
  }
}

function showView(inbox) {
  inboxMode = inbox;
  ++inboxRequest;
  ++evidenceRequest;
  $('show-inbox').setAttribute('aria-pressed', String(inbox));
  $('show-changes').setAttribute('aria-pressed', String(!inbox));
  $('pr-scope').hidden = inbox;
  $('main').hidden = inbox;
  $('inbox-panel').hidden = !inbox;
  if (inbox) {
    syncInboxRail();
    loadInbox();
  } else {
    dismissInboxIssue({updateUrl: false});
    load();
  }
}

$('inbox-close').onclick = () => dismissInboxIssue();
evidenceDialog.addEventListener('cancel', event => {
  event.preventDefault();
  dismissInboxIssue();
});
$('inbox-copy').onclick = async () => {
  if (!inboxSelected) return;
  const status = $('inbox-copy-status');
  status.hidden = false;
  try {
    await navigator.clipboard.writeText(inboxUrl(inboxSelected).href);
    status.textContent = 'Issue link copied.';
  } catch {
    status.textContent = 'Copy the issue link from the browser address bar.';
  }
};
window.addEventListener('popstate', () => {
  if (!http || !inboxMode) return;
  const selected = issueFromUrl();
  if (selected && inboxPage) inspectInbox(selected);
  else dismissInboxIssue({updateUrl: false});
});

$('show-inbox').onclick = () => showView(true);
$('show-changes').onclick = () => showView(false);
$('inbox-refresh').onclick = () => loadInbox();
function changeInboxFilter() {
  if (inboxSelected) { inboxOpener = null; dismissInboxIssue({updateUrl: false, restoreFocus: false}); }
  syncInboxRail();
  if (http) history.replaceState(history.state, '', inboxUrl(null));
  loadInbox();
}
$('inbox-rail-views').onclick = event => {
  const button = event.target.closest('[data-inbox-view]');
  if (button && $('inbox-view').value !== button.dataset.inboxView) {
    $('inbox-view').value = button.dataset.inboxView;
    changeInboxFilter();
  }
};
$('inbox-rail-projects').onclick = event => {
  const button = event.target.closest('[data-inbox-project]');
  if (button && $('inbox-project').value !== button.dataset.inboxProject) {
    $('inbox-project').value = button.dataset.inboxProject;
    changeInboxFilter();
  }
};
$('inbox-sort').onchange = changeInboxFilter;
$('inbox-view').onchange = changeInboxFilter;
$('inbox-project').onchange = changeInboxFilter;
$('inbox-more').onclick = () => { if (inboxPage?.paging?.cursor) loadInbox(inboxPage.paging.cursor); };

function init() {
  try {
    const stored = localStorage.getItem('devobs-scale');
    if (stored) document.documentElement.style.setProperty('--scale', stored);
  } catch {}
  urlState();
  $('time-label').textContent = timeLabel;
  const q = new URL(location.href).searchParams;
  if (q.get('sort') === 'priority') $('inbox-sort').value = 'priority';
  if (q.get('state') === 'recovered') $('inbox-view').value = 'recovered';
  if (q.get('view') === 'inbox' && q.get('project')) {
    $('inbox-project').add(new Option(q.get('project'), q.get('project'), true, true));
  }
  const startInInbox = q.get('view') === 'inbox' ||
    (!q.has('view') && !['project', 'pr', 'round', 'run', 'from', 'to'].some(key => q.has(key)));
  if (http) showView(startInInbox);
  else {
    app.ontoolresult = result => {
      if (inboxMode || startInInbox) return;
      data = result.structuredContent ?? JSON.parse(result.content?.find(x => x.type === 'text')?.text ?? '{}');
      render();
    };
    app.connect().then(() => showView(startInInbox)).catch(e => {
      $('error').hidden = false;
      $('error').textContent = e.message;
    });
  }
}
init();
