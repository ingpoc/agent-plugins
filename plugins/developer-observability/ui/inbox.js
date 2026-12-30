import {createInboxLoader, inInboxView, inboxRail} from './inbox-data.js';

export function bootInbox({http, tool, scale, initialChanges, showChanges}) {
const root = () => document.getElementById('exact-inbox');
const SEV_N = {Critical: 4, High: 3, Medium: 2, Low: 1};
const GLYPH = {Active: '●', 'Needs recheck': '▲', 'Needs decision': '◆', Verifying: '◐', Resolved: '✓'};
const TABS = ['inbox', 'changes', 'activity', 'coverage', 'usage', 'issue'];
const FILTS = new Set(['triage', 'all', 'new', 'regressed', 'Needs decision', 'Needs recheck', 'Verifying', 'Active', 'Resolved']);

const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]));

const initialShared = () => ({
  sel: null, filt: 'triage', proj: null, day: null, bcl: false, tab: 'inbox',
  y: 0, since: false, sort: 'priority', q: '', snapshot: null, card: false,
  /** Snapshot rail filter: {kind,value} — never recomputed metrics. */
  rail: null,
});

/** Host / List / Drawer machines with shared scope generation (design §3.8). */
function createStore() {
  return {
    list: 'Idle', // Idle | Loading | Ready | Error
    drawer: 'Closed', // Closed | Loading | Loaded | Error
    drawerReq: 0,
    urlOpen: false,
    more: 5,
    foc: 0,
    timelineOpen: false,
    shared: initialShared(),
    page: null, // validated inbox_page
    evidence: null,
    error: null,
  };
}

let S = createStore();
const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

async function inboxCall(path, name, args, params) {
  if (!http) return tool(name, args);
  const response = await fetch(path + '?' + new URLSearchParams(params));
  const data = await response.json();
  if (!response.ok || data.error) throw Error(data.error || 'request_failed');
  return data;
}

const fetchInbox = ({proj, sort, view}, cursor) => inboxCall('/api/inbox', 'observability_inbox',
  {format:'full', limit:100, sort, view, ...(proj ? {project_id:proj} : {}), ...(cursor ? {cursor} : {})},
  {format:'full', limit:100, sort, state:view, ...(proj ? {project:proj} : {}), ...(cursor ? {cursor} : {})});

function fetchEvidence(issueId, snapshotId) {
  const project = allIssues().find(row => row.id === issueId)?.project || issueId.split(':')[0];
  return inboxCall('/api/inbox/evidence', 'observability_inspect_issue',
    {project_id:project, issue_id:issueId, snapshot_id:snapshotId, inbox:true, limit:3},
    {project, issue:issueId, snapshot_id:snapshotId, limit:3});
}

function parseUrl(startInChanges = initialChanges) {
  const q = new URL(location.href).searchParams;
  const sh = initialShared();
  if (q.get('view') && TABS.includes(q.get('view'))) sh.tab = q.get('view');
  if (q.has('issue')) sh.sel = q.get('issue');
  if (q.has('f')) {
    const raw = q.get('f').replace(/-/g, ' ');
    const mapped = [...FILTS].find((f) => f.toLowerCase() === raw.toLowerCase()) || raw;
    if (FILTS.has(mapped)) sh.filt = mapped;
  }
  sh.proj = q.get('p') || (q.get('view') === 'inbox' ? q.get('project') : null);
  if (q.get('state') === 'recovered') sh.filt = 'Resolved';
  if (startInChanges) sh.tab = 'changes';
  if (q.has('d') && q.get('d') !== '') sh.day = Number(q.get('d'));
  if (q.get('since') === '1') sh.since = true;
  if (q.get('sort') === 'latest' || q.get('sort') === 'priority') sh.sort = q.get('sort');
  if (q.get('bcl') === '1') sh.bcl = true;
  if (q.has('y')) sh.y = Math.max(0, Number(q.get('y')) || 0);
  if (q.has('snapshot')) sh.snapshot = q.get('snapshot');
  if (q.get('card') === '1') sh.card = true;
  return sh;
}

function urlOf(sh) {
  const p = [`view=${sh.tab}`];
  if (sh.sel) p.push(`issue=${encodeURIComponent(sh.sel)}`);
  if (sh.filt !== 'triage') p.push(`f=${encodeURIComponent(String(sh.filt).split(' ').join('-').toLowerCase())}`);
  if (sh.proj) p.push(`p=${encodeURIComponent(sh.proj)}`);
  if (sh.day !== null && sh.day !== undefined) p.push(`d=${sh.day}`);
  if (sh.since) p.push('since=1');
  if (sh.sort !== 'priority') p.push(`sort=${sh.sort}`);
  p.push(sh.bcl ? 'bcl=1' : 'bcl=0');
  if (sh.y > 0) p.push(`y=${Math.round(sh.y)}`);
  if (sh.snapshot || S.page?.snapshot_id) p.push(`snapshot=${encodeURIComponent(sh.snapshot || S.page.snapshot_id)}`);
  if (sh.card) p.push('card=1');
  return `/?${p.join('&')}`;
}

function syncUrl() {
  if (!http) return;
  const next = urlOf(S.shared);
  if (`${location.pathname}${location.search}` !== next) history.replaceState(null, '', next);
}

function patchShared(p) {
  S.shared = {...S.shared, ...p};
  syncUrl();
}

function isPlaceholder(v) {
  return v == null || v === '' || v === '-' || v === '—';
}

/** Cause line: only real parts; empty string when nothing real (hide the row). */
function causeText(parts) {
  if (!parts) return '';
  const bits = [];
  if (!isPlaceholder(parts.signature)) bits.push(String(parts.signature));
  if (!isPlaceholder(parts.check)) bits.push(String(parts.check));
  if (parts.count != null && Number(parts.count) > 0) bits.push(`×${Number(parts.count)}`);
  if (!isPlaceholder(parts.diff)) bits.push(String(parts.diff));
  return bits.join(' · ');
}

function causeHtml(parts) {
  const t = causeText(parts);
  return t ? `<div class="cause">${esc(t)}</div>` : '';
}

/** Relative visible time; absolute local time on hover (title). Never show raw ISO in text. */
function relativeTime(iso) {
  if (!iso) return {text: '', title: '', datetime: ''};
  const raw = String(iso);
  const ms = Date.parse(raw);
  if (Number.isNaN(ms)) return {text:'', title:'', datetime:''};
  const d = new Date(ms);
  const title = d.toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'});
  const sec = Math.round((Date.now() - ms) / 1000);
  const abs = Math.abs(sec);
  let text;
  if (abs < 60) text = sec >= 0 ? 'just now' : 'in a moment';
  else if (abs < 3600) {
    const n = Math.round(abs / 60);
    text = sec >= 0 ? `${n}m ago` : `in ${n}m`;
  } else if (abs < 86400) {
    const n = Math.round(abs / 3600);
    text = sec >= 0 ? `${n}h ago` : `in ${n}h`;
  } else if (abs < 86400 * 14) {
    const n = Math.round(abs / 86400);
    text = sec >= 0 ? `${n}d ago` : `in ${n}d`;
  } else {
    text = d.toLocaleDateString(undefined, {month: 'short', day: 'numeric', year: 'numeric'});
  }
  return {text, title, datetime: d.toISOString()};
}

function timeHtml(iso, prefix = '') {
  const {text, title, datetime} = relativeTime(iso);
  if (!text) return '';
  const attrs = datetime ? ` datetime="${esc(datetime)}"` : '';
  return `${prefix}<time${attrs} title="${esc(title)}">${esc(text)}</time>`;
}

/** Join only present fragments with a separator (no stray · / -). */
function joinPresent(parts, sep = ' · ') {
  return parts.filter((p) => p != null && String(p).trim() !== '').join(sep);
}

function sevMark(band) {
  const n = SEV_N[band] || 0;
  const crit = band === 'Critical' ? ' critical' : '';
  return `<span class="sev${crit}" aria-label="Severity ${esc(band)}"><span aria-hidden>${'■'.repeat(n)}${'□'.repeat(4 - n)}</span> ${esc(band)}</span>`;
}

function stateTag(state) {
  const c = (state === 'Needs recheck' || state === 'Needs decision') ? 'var(--amber)'
    : state === 'Resolved' ? 'var(--green)' : 'var(--sub)';
  return `<span class="state-tag${reducedMotion() ? '' : ' do-fade'}" style="color:${c}"><span aria-hidden>${GLYPH[state] || '●'}</span> ${esc(state === 'Verifying' ? 'Awaiting verification' : state)}</span>`;
}

function bclOn() {
  return Boolean(S.shared.bcl && S.page?.bcl_available);
}

function heroFromSnapshot() {
  /** Snapshot hero only — never recompute from list order. */
  const sh = S.shared;
  const hero = S.page?.hero;
  return hero && matches(hero, sh) ? hero : null;
}

function heroAsRow(hero) {
  if (!hero) return null;
  return {
    id: hero.id,
    rank: 1,
    title: hero.title,
    project: hero.project,
    score: hero.score,
    band: hero.band,
    state: hero.state,
    flag: hero.flag,
    last_seen: hero.last_seen,
    next_action: hero.next_action || hero.primary_action,
    cause_parts: hero.cause_parts,
    bcl: hero.bcl,
    cause: hero.cause,
    impact: hero.impact,
    primary_action: hero.primary_action,
    _hero: true,
  };
}

function allIssues() {
  const page = S.page;
  if (!page) return [];
  // Snapshot order: hero first (for selection/lookup), then rows exactly as given.
  const rows = [...(page.rows || [])];
  const hero = heroAsRow(page.hero);
  if (hero && !rows.some((r) => r.id === hero.id)) return [hero, ...rows];
  return rows;
}

function matches(row, sh) {
  if (!pass(row, sh)) return false;
  if (sh.since && !['New','Regressed'].includes(row.flag)) return false;
  const day = S.page?.timeline?.[sh.day]?.day;
  if (day && !String(row.last_seen || '').startsWith(day)) return false;
  return !sh.rail || passRail(row, sh.rail);
}

function listFromSnapshot(sh) {
  const heroId = heroFromSnapshot()?.id;
  return allIssues().filter(row => row.id !== heroId && matches(row, sh));
}

function pass(r, sh) {
  if (!inInboxView(r, sh.filt)) return false;
  if (sh.proj && r.project !== sh.proj && r.project?.toLowerCase() !== String(sh.proj).toLowerCase()) return false;
  if (sh.q) {
    const hay = `${r.title} ${r.id}`.toLowerCase();
    if (!hay.includes(sh.q.toLowerCase())) return false;
  }
  return true;
}

function passRail(r, rail) {
  if (!rail) return true;
  if (rail.kind === 'band') return r.band === rail.value;
  if (rail.kind === 'check') return (r.cause_parts?.check || '') === rail.value;
  return true;
}

const railOfPage = () => S.page ? inboxRail(S.shared.filt === 'Resolved' ? [] : allIssues().filter(r => matches(r, {...S.shared, rail:null})), S.page.coverage) : null;

function railHasContent(rail) {
  if (!rail) return false;
  return Boolean(
    (rail.bands && rail.bands.length)
    || (rail.failing_checks && rail.failing_checks.length)
    || (rail.coverage_gaps && rail.coverage_gaps.length),
  );
}

function renderRail() {
  const rail = railOfPage();
  if (!railHasContent(rail)) return '';
  const cur = S.shared.rail;
  const pressed = (kind, value) => cur && cur.kind === kind && cur.value === value;
  const sections = [];
  if (rail.bands?.length) {
    sections.push(`<div class="rail-sec"><div class="label">Severity</div>${rail.bands.map((b) =>
      `<button type="button" class="rail-item" data-rail-kind="band" data-rail-value="${esc(b.band)}" aria-pressed="${pressed('band', b.band)}"><span class="rail-n" data-rail-metric="band:${esc(b.band)}">${esc(b.count)}</span><span>${esc(b.band)}</span></button>`).join('')}</div>`);
  }
  if (rail.failing_checks?.length) {
    sections.push(`<div class="rail-sec"><div class="label">Failing checks</div>${rail.failing_checks.map((c) =>
      `<button type="button" class="rail-item" data-rail-kind="check" data-rail-value="${esc(c.check)}" aria-pressed="${pressed('check', c.check)}"><span class="rail-n" data-rail-metric="check:${esc(c.check)}">×${esc(c.count)}</span><span>${esc(c.check)}</span></button>`).join('')}</div>`);
  }
  if (rail.coverage_gaps?.length) {
    sections.push(`<div class="rail-sec"><div class="label">Coverage gaps</div>${rail.coverage_gaps.map((g) =>
      `<button type="button" class="rail-item" data-tab="coverage"><span class="rail-n" data-rail-metric="coverage">${esc(g.status)}</span><span>${esc(g.source)}</span></button>`).join('')}</div>`);
  }
  if (!sections.length) return '';
  return `<aside class="do-rail do-pane" data-rail>${sections.join('')}</aside>`;
}

function fontCtl() {
  return `<span style="display:inline-flex;gap:4px">
    <button class="pill" type="button" data-scale="-0.1" title="Smaller text">A−</button>
    <button class="pill" type="button" data-scale="0.1" title="Larger text">A+</button>
  </span>`;
}

function bclSwitch() {
  const enabled = Boolean(S.page?.bcl_available);
  const on = bclOn();
  return `<button type="button" class="switch" role="switch" aria-checked="${on}" aria-disabled="${!enabled}"
    title="${enabled ? 'BCL layer' : 'No BCL data'}" data-bcl-toggle ${enabled ? '' : 'disabled'}>
    <span class="track${on ? ' on' : ''}"><span class="knob"></span></span>
    BCL${!enabled ? '<span style="color:var(--sub)"> · No BCL data</span>' : ''}
  </button>`;
}

function topBar() {
  const sh = S.shared;
  const coverage = S.page?.coverage;
  const gaps = (coverage?.sources || []).filter(s => !['fresh', 'quiet', 'healthy_idle', 'collected'].includes(s.status)).length;
  const stamp = sh.proj
    ? (coverage?.sources || []).map(s => s.checked_at).filter(Boolean).sort().at(-1)
    : coverage?.last_collection_at;
  const stampLabel = sh.proj ? 'Project sources last read' : 'Last successful collection';
  const eventAt = sh.proj ? (coverage?.sources || []).map(s => s.last_event_at).filter(Boolean).sort().at(-1) : null;
  const behind = !sh.proj && coverage && (!Number.isFinite(Date.parse(stamp)) || Date.now() - Date.parse(stamp) > 3600_000);
  const actN = allIssues().filter((r) => r.flag === 'New' || r.flag === 'Regressed').length;
  const cur = sh.tab === 'issue' ? 'inbox' : sh.tab;
  const nav = [
    ['inbox', 'Inbox', ''],
    ['changes', 'Changes', ''],
    ['activity', 'Activity', actN ? String(actN) : ''],
    ['coverage', 'Coverage', gaps ? `▲ ${gaps}` : ''],
    ['usage', 'Usage', ''],
  ];
  return `<div class="top">
    <div class="top-row">
      <span class="brand">Developer Observability</span>
      ${coverage ? `<span>${stampLabel}: ${timeHtml(stamp) || 'not recorded'}</span>` : ''}
      ${eventAt ? `<span>Last project event: ${timeHtml(eventAt)}</span>` : ''}
      ${gaps || behind ? `<button type="button" class="pill" data-tab="coverage">${behind ? '▲ Behind · ' : ''}${gaps} coverage gaps</button>` : ''}
      <button type="button" class="pill" data-reload>Reload snapshot</button>
      ${fontCtl(true)}
      <button type="button" class="pill${S.urlOpen ? ' active' : ''}" data-url-toggle title="Same state in the browser viewer">↗ Viewer</button>
    </div>
    <div class="tabs" role="tablist">
      ${nav.map(([k, label, badge]) => `<button type="button" class="tab" role="tab" aria-selected="${k === cur}" data-tab="${k}" aria-current="${k === cur ? 'page' : 'false'}">${label}${badge ? ` <span class="badge${k === 'coverage' && gaps ? ' stale' : ''}">${esc(badge)}</span>` : ''}</button>`).join('')}
    </div>
    ${S.urlOpen ? `<div class="url-bar do-fade"><a class="mono" href="${esc((http ? location.origin : 'http://127.0.0.1:8780') + urlOf(sh))}" target="_blank" rel="noopener">Open browser viewer ↗</a></div>` : ''}
  </div>`;
}

function renderHero(hero) {
  if (!hero) return '';
  const page = S.page;
  const band = hero.band || page.band;
  const bcl = bclOn() && hero.bcl;
  const since = S.shared.since;
  return `<div class="hero" data-hero>
    <div style="display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-bottom:6px">
      <div class="label">${S.shared.filt === 'Resolved' ? 'Latest recovery' : since ? 'Top new or regressed' : S.shared.sort === 'latest' ? 'Latest issue' : 'Top issue'}</div>
      <span style="margin-left:auto">${sevMark(band)}</span>
      ${stateTag(hero.state)}
    </div>
    <div class="hero-title" data-hero-title>${esc(hero.title)}</div>
    ${hero.cause ? `<div class="hero-cause">${esc(hero.cause)}</div>` : ''}
    ${causeHtml(hero.cause_parts)}
    <div style="display:flex;flex-wrap:wrap;gap:16px;margin-top:10px;color:var(--sub);font-size:1rem">
      ${joinPresent([
    hero.impact ? `<span style="color:var(--ink);font-weight:600">${esc(hero.impact)}</span>` : '',
    hero.last_seen ? `<span>Last ${timeHtml(hero.last_seen)}</span>` : '',
    hero.project || bcl
      ? `<span>${joinPresent([
        hero.project ? esc(hero.project) : '',
        bcl && hero.bcl ? `PR ${hero.bcl.pr != null ? '#' + hero.bcl.pr : ''} ${esc(hero.bcl.round || '')}`.trim() : '',
      ])}</span>`
      : '',
  ], '')}
    </div>
    ${hero.next_action && hero.next_action !== hero.primary_action && hero.state !== 'Resolved'
      ? `<p class="hero-cause">${esc(hero.next_action)}</p>` : ''}
    <div style="margin-top:14px"><button type="button" class="btn primary" data-open="${esc(hero.id)}">${esc(hero.state === 'Resolved' ? 'View evidence' : hero.primary_action || hero.next_action || 'Open')} →</button></div>
  </div>`;
}

function renderCoverageNotice() {
  if (!S.page || !S.shared.proj || S.shared.filt === 'Resolved') return '';
  const sources = S.page.coverage?.sources || [];
  if (sources.some(s => (s.status === 'fresh' || s.status === 'collected') && s.last_event_at)) return '';
  const message = sources.length
    ? 'No current project evidence. Run the affected flow to produce fresh evidence; older findings do not prove a current failure.'
    : 'No project sources reported. An empty Inbox is not a health check.';
  return `<div class="view-pad" data-coverage-notice>${esc(message)}
    <button type="button" class="pill" data-tab="coverage">Check sources →</button></div>`;
}

function renderGlance() {
  const c = S.page?.counts || {new: {value: 0, delta: 0}, regressions: {value: 0, delta: 0}, needs_decision: {value: 0, delta: 0}};
  const items = [
    ['new', 'New in 48h', c.new, 'First seen in the last 48 hours, not flagged Regressed'],
    ['regressed', 'Regressions', c.regressions, 'Flagged as a later failure after a pass'],
    ['Needs decision', 'Need a decision', c.needs_decision, 'Parked or rejected issues that need a decision'],
  ];
  return `<div class="glance" data-glance>${items.map(([f, label, cd, hint]) => {
    const active = S.shared.filt === f;
    return `<button type="button" class="glance-item" data-filt="${esc(f)}" aria-pressed="${active}" title="${esc(hint)}">
      <span class="glance-n">${S.page ? cd.value : '—'}</span><span>${esc(label)}</span>
    </button>`;
  }).join('')}</div>`;
}

function renderTimeline() {
  const t = S.page?.timeline || [];
  const total = t.reduce((a, d) => a + d.count, 0);
  const today = t[6]?.count ?? 0;
  const m = Math.max(1, ...t.map((d) => d.count));
  const spark = `<svg width="70" height="20" viewBox="0 0 70 20" aria-hidden style="display:block">${t.map((d, i) => {
    const h = Math.max(2, (d.count / m) * 18);
    return `<rect x="${i * 10 + 1}" y="${20 - h}" width="7" height="${h}" rx="1" fill="var(--sub)"/>`;
  }).join('')}</svg>`;
  const open = S.timelineOpen;
  const day = S.shared.day;
  return `<div class="timeline">
    <button type="button" class="timeline-head" data-timeline-toggle aria-expanded="${open}">
      <span style="color:var(--sub)">${open ? '▾' : '▸'}</span>
      <span style="font-weight:600">Timeline</span>
      ${spark}
      <span style="color:var(--sub)">${today} failures today · ${total} in 7 d (UTC)</span>
      ${day !== null && day !== undefined ? `<span style="margin-left:auto"><span class="pill active">${esc(t[day]?.day || day)} ✕</span></span>` : ''}
    </button>
    ${open ? `<div class="timeline-grid do-open">${t.map((d, i) => `<button type="button" class="day" data-day="${i}" aria-pressed="${day === i}">
      <div style="font-size:1rem;color:var(--sub)">${esc(d.day.slice(5))}</div>
      <div style="font-size:calc(16px*var(--scale));font-weight:650">${d.count}</div>
      <div style="height:4px;border-radius:2px;background:var(--line);margin-top:4px"><div style="width:${(d.count / m) * 100}%;height:4px;border-radius:2px;background:var(--sub)"></div></div>
    </button>`).join('')}</div>` : ''}
  </div>`;
}

function renderPane(row) {
  if (!row) return '';
  const bcl = bclOn() && row.bcl;
  return `<dialog class="do-detail do-pane" aria-label="Issue evidence" data-selected-issue="${esc(row.id)}">
    <div style="display:flex;align-items:center;gap:8px">
      <div class="label">Issue</div>
      <button type="button" aria-label="Close" data-close style="margin-left:auto;color:var(--sub);margin-bottom:6px">✕</button>
    </div>
    <div class="pane-title">${esc(row.title)}</div>
    <div style="display:flex;flex-wrap:wrap;gap:12px;margin:4px 0 8px">${sevMark(row.band)} ${stateTag(row.state)}</div>
    ${bcl ? `<div style="font-size:1rem;color:var(--sub);margin-bottom:6px">${joinPresent([
    row.bcl.pr != null ? `PR #${row.bcl.pr}` : '',
    row.bcl.round ? esc(row.bcl.round) : '',
    row.bcl.phase ? esc(row.bcl.phase) : '',
  ])}</div>` : ''}
    ${causeHtml(row.cause_parts)}
    <div class="factor"><span style="color:var(--sub)">Last seen</span><span class="v">${timeHtml(row.last_seen) || 'Not recorded'}</span></div>
    ${renderEvidence()}
    <div class="factors">
      <div class="label">Next</div>
      <div style="font-size:1rem;margin-bottom:8px">${esc(S.evidence?.next_step || row.next_action || 'Review the evidence')}</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button type="button" class="btn" data-tab="issue">Open detail →</button>
      </div>
    </div>
  </dialog>`;
}

function renderEvidence() {
  const ev = S.evidence;
  return `<div class="factors"><div class="label">Evidence</div>
    <div role="status">${esc(ev?.summary || (S.drawer === 'Error' ? S.evidenceError : 'Loading evidence…'))}</div>
    ${ev?.verification ? `<p>${esc(ev.verification)}</p>` : ''}
    ${ev?.events?.length ? `<details><summary>Timeline · ${ev.events.length}</summary>${ev.events.map(e => `<div>${timeHtml(e.at)} ${esc(e.outcome)}</div>`).join('')}</details>` :
      ev ? '<p>No timestamped evidence was recorded.</p>' : ''}
  </div>`;
}

function renderInbox() {
  const sh = S.shared;
  const rows = allIssues();
  const hero = heroFromSnapshot();
  const list = listFromSnapshot(sh);
  const shown = list.slice(0, S.more);
  const hidden = Math.max(0, list.length - shown.length);
  const selRow = sh.sel && S.page ? rows.find(r => r.id === sh.sel) || {id:sh.sel,title:S.evidence?.title || 'Issue', score:'—',project:sh.sel.split(':')[0],state:S.evidence?.state || 'Unknown',band:'Unknown'} : null;
  const views = [['triage', 'Triage'], ['all', 'All to review'], ['new', 'New'], ['regressed', 'Regressions'], ['Needs decision', 'Needs decision'], ['Needs recheck', 'Needs recheck'], ['Verifying', 'Awaiting verification'], ['Resolved', 'Recovered']];
  const viewHints = {
    triage: 'Active issues or ones that need a decision',
    all: 'Every open issue, including recheck and verification',
    new: 'First seen in the last 48 hours, not flagged Regressed',
    regressed: 'Flagged as a later failure after a pass',
    'Needs decision': 'Parked or rejected issues that need a decision',
    'Needs recheck': 'Closed or unsupported issues that still need a recheck',
    Verifying: 'Reported fixed and waiting for verification',
    Resolved: 'Verified recoveries',
  };
  const recovered = sh.filt === 'Resolved';
  const count = (f) => !S.page || recovered !== (f === 'Resolved') ? '' :
    rows.filter(r => inInboxView(r, f)).length;
  const projects = ['', ...knownProjects];
  const triageRows = rows.filter(r => inInboxView(r, recovered ? 'Resolved' : 'triage'));
  const emptyTriage = S.page && sh.filt === 'triage' && !hero && !list.length && !sh.q && !sh.since && sh.day == null && !sh.rail;
  const chips = [];
  if (sh.filt !== 'triage') chips.push([views.find(([id]) => id === sh.filt)?.[1] || sh.filt, 'filt']);
  if (sh.proj) chips.push([sh.proj, 'proj']);
  if (sh.day !== null && sh.day !== undefined) chips.push([S.page?.timeline?.[sh.day]?.day || String(sh.day), 'day']);
  if (sh.rail) chips.push([`${sh.rail.kind}:${sh.rail.value}`, 'rail']);

  const grp = r => r.bcl?.pr != null ? `PR #${r.bcl.pr}` : (r.bcl ? 'Tracker follow-up' : 'Observed findings');
  const showRail = !selRow && railHasContent(railOfPage());
  const bodyClass = selRow ? ' det' : (showRail ? ' with-rail' : '');

  return `<div class="do-body${bodyClass}">
    <nav class="do-nav" aria-label="Views">
      <div class="label">Views</div>
      ${views.map(([f, label]) => `<button type="button" class="nav-item" data-filt="${esc(f)}" aria-current="${sh.filt === f}" title="${esc(viewHints[f] || label)}">${esc(label)}<span class="n">${count(f)}</span></button>`).join('')}
      <div style="height:14px"></div>
      <div class="label">Projects · ${recovered ? 'recovered' : 'triage'}</div>
      ${projects.map((p) => `<button type="button" class="nav-item" data-proj="${esc(p)}" aria-current="${(sh.proj || '') === p}">${esc(p || 'All projects')}<span class="n">${S.page && (!sh.proj || p === sh.proj) ? (p ? triageRows.filter(r => r.project === p).length : triageRows.length) : ''}</span></button>`).join('')}
      <p class="nav-hint">Triage: active or needs a decision. New: first seen in 48h, not Regressed.</p>
    </nav>
    <div class="do-main">
      <div class="do-main-inner">
        ${renderCoverageNotice()}
        <div class="hero-glance">${renderHero(hero)} ${recovered || !hero ? '' : renderGlance()}</div>
        <div class="toolbar">
          <input value="${esc(sh.q)}" data-search placeholder="Search ⌘K" aria-label="Search issues"/>
          <span class="do-sm"><select data-mobile-view aria-label="Views">${views.map(([id,label]) => `<option value="${esc(id)}" ${sh.filt === id ? 'selected' : ''}>${esc(label)}</option>`).join('')}</select>
          <select data-mobile-project aria-label="Projects">${projects.map(id => `<option value="${esc(id)}" ${(sh.proj || '') === id ? 'selected' : ''}>${esc(id || 'All projects')}</option>`).join('')}</select></span>
          <button type="button" class="pill" data-sort ${recovered ? 'disabled' : ''}>Sort: ${sh.sort === 'priority' && !recovered ? 'Priority' : 'Latest'} ⇅</button>
          ${recovered ? '' : `<button type="button" class="pill${sh.since ? ' active' : ''}" data-since aria-pressed="${sh.since}">New or regressed</button>`}
          ${chips.map(([c, kind]) => `<button type="button" class="pill active" data-chip-clear="${kind}">${esc(c)} ✕</button>`).join('')}
          <span style="margin-left:auto;display:inline-flex;gap:14px;align-items:center">${bclSwitch()}<span style="color:var(--sub);font-size:1rem">J K</span></span>
        </div>
        <div class="list-box" tabindex="0" aria-label="Issues. J and K move, Enter opens." data-list>
          ${shown.map((r, pos) => {
    const head = bclOn() && (pos === 0 || grp(shown[pos - 1]) !== grp(r));
    const flag = sh.since && r.flag ? `<span style="color:${r.flag === 'Regressed' ? 'var(--red)' : 'var(--amber)'};font-weight:600;font-size:1rem">${r.flag === 'Regressed' ? '↻ Regressed' : '✦ New'}</span>` : '';
    const bclPill = bclOn() && r.bcl?.pr != null && r.bcl.round !== 'current' ? `<span class="pill">${esc(r.bcl.round)}</span>` : '';
    const anim = sh.since && r.flag && !reducedMotion() ? ' do-new' : '';
    return `${head ? `<div class="grp-head">${esc(grp(r))}</div>` : ''}
            <button type="button" class="do-row${anim}${S.foc === pos ? ' do-foc' : ''}" data-open="${esc(r.id)}" data-pos="${pos}" aria-pressed="${r.id === sh.sel}">
              <span>${sevMark(r.band)}</span>
              <span style="min-width:0">
                <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:baseline">
                  <span style="font-weight:600;font-size:calc(15px*var(--scale))">${esc(r.title)}</span>
                  ${flag}${bclPill}
                  <span class="do-qa"><span class="pill" data-investigate="${esc(r.id)}">Investigate</span></span>
                </div>
                ${causeHtml(r.cause_parts)}
              </span>
              <span style="text-align:right">${stateTag(r.state)}</span>
            </button>`;
  }).join('')}
        </div>
        ${(hidden > 0 || S.more > 5) ? `<button type="button" class="more" data-more>${hidden ? `▾ +${hidden} more issues` : '▴ Show fewer'}</button>` : ''}
        ${S.page && !recovered ? renderTimeline() : ''}
        ${emptyTriage ? `<div class="view-pad" role="status"><strong>No issues to triage in this snapshot.</strong>
          ${count('new') ? ` ${count('new')} first seen in 48h, not Regressed, are outside triage.` : ''}
          ${count('Needs recheck') ? ` <button type="button" class="pill" data-filt="Needs recheck">${count('Needs recheck')} need recheck</button>` : ''}
          ${count('Verifying') ? ` <button type="button" class="pill" data-filt="Verifying">${count('Verifying')} await verification</button>` : ''}</div>` : ''}
        ${S.page && !emptyTriage && !hero && list.length === 0 ? `<div style="padding:12px 0;color:var(--sub)">No issues match · ${chips.length} filter${chips.length === 1 ? '' : 's'}</div>` : ''}
      </div>
    </div>
    ${selRow ? renderPane(selRow) : (showRail ? renderRail() : '')}
  </div>`;
}

function renderIssue() {
  const rows = allIssues();
  const r = rows.find((x) => x.id === S.shared.sel) ;
  if (!r) return `<div class="view-pad">No matching issue in this snapshot.</div>`;
  const bcl = bclOn() && r.bcl;
  return `<div class="do-fade">
    <div style="padding:12px 20px;border-bottom:1px solid var(--line);background:var(--panel)">
      <div style="display:flex;gap:8px;font-size:1rem;color:var(--sub)">
        <button type="button" data-tab="inbox" style="color:var(--blue)">← Inbox</button>
        <span>/ ${esc(r.project)} /</span><span class="mono">${esc(r.id)}${bcl ? ` · ${esc(r.bcl.round)}` : ''}</span>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:14px;align-items:baseline;margin-top:6px">
        <span style="font-size:calc(22px*var(--scale));font-weight:650">${esc(r.title)}</span>
        ${sevMark(r.band)} ${stateTag(r.state)}
      </div>
      ${causeHtml(r.cause_parts)}
    </div>
    <div class="view-pad">
      <div class="factor"><span style="color:var(--sub)">Score</span><span class="v">${esc(r.score)}/100</span></div>
      <div class="factor"><span style="color:var(--sub)">Band</span><span class="v">${esc(r.band)}</span></div>
      <div class="factor"><span style="color:var(--sub)">Last seen</span><span class="v">${timeHtml(r.last_seen) || 'Not recorded'}</span></div>
      ${bcl ? `<div class="factor"><span style="color:var(--sub)">PR / round</span><span class="v">${joinPresent([
    r.bcl.pr != null ? `#${r.bcl.pr}` : '',
    r.bcl.round ? esc(r.bcl.round) : '',
    r.bcl.phase ? esc(r.bcl.phase) : '',
  ])}</span></div>` : ''}
      ${renderEvidence()}<p><strong>Next:</strong> ${esc(S.evidence?.next_step || r.next_action)}</p>
    </div>
  </div>`;
}

function renderCoverage() {
  const coverage = S.page?.coverage;
  const sources = coverage?.sources || [];
  return `<div class="view-pad"><div class="view-title">Source coverage</div>
    ${!S.shared.proj ? `<p>Last successful collection: ${timeHtml(coverage?.last_collection_at) || 'not recorded'}.</p>` : `<p>${esc(S.shared.proj)} only</p>`}
    ${sources.some(s => s.status === 'deferred') ? '<p>Scheduled scans skip protected checkouts and storage. Run a foreground scan on this Mac to update deferred sources. Reload snapshot does not start a scan.</p>' : ''}
    ${sources.map(s => `<div class="src-row"><span>${esc(s.source)}</span><span>Last event: ${timeHtml(s.last_event_at) || 'not recorded'}<br>Source read: ${timeHtml(s.checked_at) || 'not recorded'}</span><span>${esc(s.status === 'healthy_idle' ? 'On demand · no recent activity' : s.status === 'quiet' ? 'Read · no events yet' : s.status)}</span></div>`).join('') || 'No source coverage reported.'}
  </div>`;
}

function renderActivity() {
  const rows = allIssues();
  const groups = [
    ['New', '✦', 'var(--ink)', rows.filter((r) => r.flag === 'New')],
    ['Regressed', '↻', 'var(--red)', rows.filter((r) => r.flag === 'Regressed')],
    ['Needs decision', '◆', 'var(--amber)', rows.filter((r) => r.state === 'Needs decision')],
    ['Needs recheck', '▲', 'var(--amber)', rows.filter((r) => r.state === 'Needs recheck')],
    ['Verifying', '◐', 'var(--sub)', rows.filter((r) => r.state === 'Verifying')],
  ].filter((g) => g[3].length);
  return `<div class="do-fade view-pad">
    <div style="display:flex;align-items:center;margin-bottom:6px"><span class="view-title">Snapshot activity</span></div>
    ${groups.map(([g, icon, c, rs]) => `<button type="button" class="act-row" data-filt="${g === 'New' ? 'new' : g === 'Regressed' ? 'regressed' : g}">
      <span aria-hidden style="width:22px;text-align:center;color:${c}">${icon}</span>
      <span style="font-weight:600;min-width:130px">${esc(g)}</span><span>${rs.length}</span>
      <span style="color:var(--sub);overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(rs[0].title)}${rs.length > 1 ? ` +${rs.length - 1}` : ''}</span>
    </button>`).join('')}
    ${fontCtl()}
  </div>`;
}

function renderInline() {
  const sh = S.shared;
  const hero = heroFromSnapshot();
  const rest = listFromSnapshot({...sh, sort: 'priority'});
  const stale = S.page?.coverage?.stale;
  const bcl = bclOn();
  if (!hero) return `<div class="card">${renderCoverageNotice()}<div class="view-pad">${rest.length
    ? 'No issue is ready to prioritize.'
    : 'No issues match.'} <button class="btn" type="button" data-expand>Open Inbox</button></div></div>`;
  return `<div class="card">
    <div class="top-row" style="background:var(--panel);border-bottom:1px solid var(--line)">
      <span class="brand">Developer Observability</span>
      ${stale ? `<span class="pill"><span style="color:var(--amber);font-weight:600">▲ stale</span></span>` : ''}
      ${fontCtl()}
      <button type="button" class="pill" data-expand title="Fullscreen">⤢</button>
    </div>
    <div style="padding:14px 16px;border-bottom:1px solid var(--line)">
      <div style="display:flex;gap:10px;flex-wrap:wrap">${sevMark(hero.band)} ${stateTag(hero.state)}</div>
      <div class="hero-title" style="font-size:calc(20px*var(--scale));margin-top:4px" data-hero-title>${esc(hero.title)}</div>
      ${hero.cause ? `<div style="font-size:1rem;margin-top:4px">${esc(hero.cause)}</div>` : ''}
      ${causeHtml(hero.cause_parts)}
      <div style="font-size:1rem;color:var(--sub);margin-top:2px">${joinPresent([
    hero.impact ? esc(hero.impact) : '',
    hero.last_seen ? `Last ${timeHtml(hero.last_seen)}` : '',
    bcl && hero.bcl ? joinPresent([
      hero.bcl.pr != null ? `PR #${hero.bcl.pr}` : '',
      hero.bcl.round ? esc(hero.bcl.round) : '',
    ]) : '',
  ])}</div>
      ${hero.next_action && hero.next_action !== hero.primary_action && hero.state !== 'Resolved'
      ? `<p class="hero-cause">${esc(hero.next_action)}</p>` : ''}
    <div style="margin-top:10px"><button type="button" class="btn primary" data-open="${esc(hero.id)}" data-expand>${esc(hero.state === 'Resolved' ? 'View evidence' : hero.primary_action || hero.next_action || 'Open')} →</button></div>
    </div>
    <div style="padding:0 16px">
      ${rest.slice(0, 3).map((r) => `<button type="button" data-open="${esc(r.id)}" data-expand style="display:flex;gap:12px;align-items:flex-start;padding:10px 0;border-bottom:1px solid var(--line);cursor:pointer;width:100%;text-align:left;background:none;border-left:0;border-right:0;border-top:0;color:inherit">
        <span style="width:112px;flex-shrink:0">${sevMark(r.band)}</span>
        <span style="flex:1;min-width:0"><div style="font-weight:600">${esc(r.title)}</div>${causeHtml(r.cause_parts)}</span>
      </button>`).join('')}
      <button type="button" class="more" data-expand>+${Math.max(0, rest.length - 3)} more issues ⤢</button>
    </div>
    ${!sh.proj ? `<div class="footer">Collected ${timeHtml(S.page?.coverage?.last_collection_at) || 'at an unknown time'}</div>` : ''}
  </div>`;
}

const knownProjects = new Set();
const wide = matchMedia('(min-width: 1280px)');
let opener = null;

function render() {
  const el = root();
  const changed = S.shared.tab === 'changes';
  const active = document.activeElement;
  const expanded = el.querySelector('dialog details')?.open;
  const focus = el.contains(active) ? [...active.attributes].find(a => a.name.startsWith('data-')) : null;
  const editing = active?.matches?.('[data-search]');
  const caret = editing ? active.selectionStart : null;
  const body = changed ? ''
    : S.shared.tab === 'issue' ? renderIssue()
    : S.shared.tab === 'coverage' ? renderCoverage()
    : S.shared.tab === 'usage' ? '<div class="view-pad">Open <button type="button" class="btn" data-tab="changes">Changes</button> for recorded PR job usage. Inbox findings do not report token usage.</div>'
    : S.shared.tab === 'activity' ? renderActivity()
    : renderInbox();
  el.classList.toggle('inbox-aux', changed);
  el.innerHTML = S.shared.card && S.page && S.list === 'Ready' ? renderInline() :
    `${topBar()}<div class="inbox-status" role="status">${esc(S.error || (S.list === 'Loading' ? 'Loading snapshot…' : ''))}</div>${body}${changed ? '' : '<div class="footer">Published snapshot <button type="button" data-card style="color:var(--blue)">· ⤢ Inline card</button></div>'}`;
  const box = el.querySelector('[data-list]');
  if (box && S.shared.y) box.scrollTop = S.shared.y;
  const dialog = el.querySelector('dialog');
  if (dialog) {
    if (expanded && dialog.querySelector('details')) dialog.querySelector('details').open = true;
    if (wide.matches) dialog.show();
    else { dialog.showModal(); dialog.querySelector('[data-close]')?.focus({preventScroll:true}); }
    dialog.addEventListener('cancel', ev => { ev.preventDefault(); closeDrawer(); });
  }
  if (focus && (!dialog || wide.matches || active.closest?.('dialog'))) {
    const node = [...el.querySelectorAll(`[${focus.name}]`)].find(n => n.getAttribute(focus.name) === focus.value);
    node?.focus({preventScroll:true});
    if (editing) node?.setSelectionRange(caret, caret);
  }
}

const loadSnapshot = createInboxLoader(fetchInbox);
async function loadPage() {
  const view = S.shared.filt === 'Resolved' ? 'recovered' : 'open';
  const scope = {proj:S.shared.proj, sort:view === 'recovered' ? 'latest' : S.shared.sort, view};
  const same = S.scope === JSON.stringify(scope) && S.page;
  if (!same) S.page = null;
  S.list = 'Loading';
  S.error = null;
  ++S.drawerReq;
  S.evidence = null;
  render();
  const result = await loadSnapshot(scope);
  if (!result) return;
  S.list = result.error ? 'Error' : 'Ready';
  if (result.error) {
    S.error = S.page ? 'Reload failed. Showing the last loaded snapshot. Try Reload snapshot again.'
      : 'Unable to load Inbox. Try Reload snapshot again.';
  } else {
    const page = result.page;
    S.page = page;
    S.scope = JSON.stringify(scope);
    for (const p of page.projects || []) knownProjects.add(p);
    if (S.shared.proj) knownProjects.add(S.shared.proj);
    S.shared.snapshot = page.snapshot_id;
    if (!S.explicitBcl) S.shared.bcl = Boolean(page.bcl_available);
    syncUrl();
  }
  render();
  if (S.page && S.shared.sel) openIssue(S.shared.sel, false);
}

function setFilter(filt, extra = {}) {
  const wasRecovered = S.shared.filt === 'Resolved';
  ++S.drawerReq;
  S.evidence = null;
  S.drawer = 'Closed';
  S.foc = 0;
  S.more = 5;
  patchShared({sel:null, filt, ...(filt === 'Resolved' ? {since:false, day:null, rail:null} : {}), ...('proj' in extra ? {day:null} : {}), ...extra});
  if (wasRecovered !== (filt === 'Resolved') || 'proj' in extra || 'sort' in extra) loadPage();
  else render();
}

async function openIssue(id, setTab) {
  const req = ++S.drawerReq;
  if (!S.page) return;
  S.evidence = null;
  S.drawer = 'Loading';
  patchShared({sel: id, ...(setTab ? {tab: 'inbox'} : {})});
  render();
  try {
    const ev = await fetchEvidence(id, S.page?.snapshot_id || S.shared.snapshot);
    if (req !== S.drawerReq) {
      return;
    }
    S.evidence = ev;
    S.drawer = 'Loaded';
    render();
  } catch (e) {
    if (req !== S.drawerReq) return;
    S.evidence = null;
    S.evidenceError = e.message === 'snapshot_changed' ? 'The snapshot changed. Reload before inspecting again.' : 'Unable to load evidence for this issue.';
    S.drawer = 'Error';
    render();
  }
}

function closeDrawer() {
  S.drawerReq += 1;
  S.drawer = 'Closed';
  S.evidence = null;
  patchShared({sel: null, tab:S.shared.tab === 'issue' ? 'inbox' : S.shared.tab});
  render();
  const box = root()?.querySelector('[data-list]');
  (opener && [...root().querySelectorAll('[data-open]')].find(n => n.dataset.open === opener) || box)?.focus();
}

function onClick(ev) {
  const t = ev.target.closest('[data-tab],[data-open],[data-close],[data-filt],[data-proj],[data-scale],[data-bcl-toggle],[data-url-toggle],[data-sort],[data-since],[data-chip-clear],[data-timeline-toggle],[data-day],[data-more],[data-investigate],[data-search],[data-card],[data-expand],[data-rail-kind],[data-reload]');
  if (!t || !root().contains(t)) return;
  ev.stopPropagation();
  if ('reload' in t.dataset) { loadPage(); return; }
  if (t.dataset.tab) {
    const tab = t.dataset.tab;
    if (tab !== 'issue' && tab !== 'inbox') {
      ++S.drawerReq;
      S.evidence = null;
    }
    patchShared({tab, ...(!['issue','inbox'].includes(tab) ? {sel:null} : {})});
    showChanges(tab === 'changes', tab === 'changes', S.shared.proj);
    render();
    return;
  }
  if (t.dataset.open) {
    opener = t.dataset.open;
    openIssue(t.dataset.open, true);
    root().querySelector('[data-close]')?.focus({preventScroll:true});
    if (t.dataset.expand != null) {
      patchShared({card: false});
      render();
    }
    return;
  }
  if (t.dataset.investigate) {
    openIssue(t.dataset.investigate, true);
    return;
  }
  if (t.dataset.close != null) {
    closeDrawer();
    return;
  }
  if (t.dataset.filt) {
    setFilter(S.shared.filt === t.dataset.filt ? 'triage' : t.dataset.filt, {tab:'inbox'});
    return;
  }
  if ('proj' in t.dataset) {
    setFilter(S.shared.filt, {proj: (S.shared.proj === t.dataset.proj ? null : t.dataset.proj) || null, rail:null});
    return;
  }
  if (t.dataset.scale) {
    scale(Number(t.dataset.scale));
    return;
  }
  if (t.dataset.bclToggle != null) {
    if (!S.page?.bcl_available) return;
    const next = !S.shared.bcl;
    S.explicitBcl = true;
    patchShared({bcl: next});
    try { localStorage.setItem('devobs-bcl', next ? '1' : '0'); } catch {}
    render();
    return;
  }
  if (t.dataset.urlToggle != null) {
    S.urlOpen = !S.urlOpen;
    render();
    return;
  }
  if (t.dataset.sort != null) {
    if (S.shared.filt !== 'Resolved') setFilter(S.shared.filt, {sort:S.shared.sort === 'priority' ? 'latest' : 'priority'});
    return;
  }
  if (t.dataset.since != null) {
    patchShared({since: !S.shared.since});
    S.foc = 0;
    render();
    return;
  }
  if (t.dataset.chipClear) {
    const k = t.dataset.chipClear;
    if (k === 'filt') return setFilter('triage');
    if (k === 'proj') return setFilter(S.shared.filt, {proj:null, rail:null});
    if (k === 'day') patchShared({day: null});
    if (k === 'rail') patchShared({rail: null});
    render();
    return;
  }
  if (t.dataset.railKind) {
    const next = {kind: t.dataset.railKind, value: t.dataset.railValue || ''};
    const cur = S.shared.rail;
    const same = cur && cur.kind === next.kind && cur.value === next.value;
    patchShared({rail: same ? null : next, sel: null, tab: 'inbox'});
    S.drawer = 'Closed';
    ++S.drawerReq;
    S.evidence = null;
    S.foc = 0;
    render();
    return;
  }
  if (t.dataset.timelineToggle != null) {
    S.timelineOpen = !S.timelineOpen;
    render();
    return;
  }
  if (t.dataset.day != null) {
    const d = Number(t.dataset.day);
    patchShared({day: S.shared.day === d ? null : d});
    S.timelineOpen = true;
    render();
    return;
  }
  if (t.dataset.more != null) {
    const size = listFromSnapshot(S.shared).length;
    S.more = S.more < size ? S.more + 20 : 5;
    render();
    return;
  }
  if (t.dataset.card != null) {
    patchShared({card: true});
    render();
    return;
  }
  if (t.dataset.expand != null) {
    patchShared({card: false});
    render();
  }
}

function onKey(ev) {
  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === 'k' && S.shared.tab === 'inbox') {
    const search = root().querySelector('[data-search]');
    if (search) { ev.preventDefault(); search.focus(); }
    return;
  }
  if (ev.key === 'Escape') {
    if (root().querySelector('dialog:modal')) return;
    if (S.shared.sel) {
      closeDrawer();
      ev.preventDefault();
    }
    return;
  }
  const box = root()?.querySelector('[data-list]');
  if (!box || document.activeElement !== box) return;
  const k = ev.key.toLowerCase();
  if (k !== 'j' && k !== 'k' && k !== 'enter') return;
  ev.preventDefault();
  const rows = [...box.querySelectorAll('.do-row')];
  if (!rows.length) return;
  if (k === 'enter') {
    const id = rows[S.foc]?.dataset.open;
    if (id) openIssue(id, true);
    return;
  }
  S.foc = Math.max(0, Math.min(rows.length - 1, S.foc + (k === 'j' ? 1 : -1)));
  if (S.shared.sel && rows[S.foc]) openIssue(rows[S.foc].dataset.open, true);
  else render();
  root().querySelectorAll('.do-row')[S.foc]?.scrollIntoView({block: 'nearest'});
}

function onInput(ev) {
  if (ev.target?.dataset?.search == null && !ev.target?.matches?.('[data-search]')) return;
  patchShared({q: ev.target.value || ''});
  // debounce-free filter for small pages
  render();
}

function onScroll(ev) {
  const box = ev.target.closest?.('[data-list]');
  if (!box) return;
  patchShared({y: box.scrollTop});
}

S.shared = parseUrl();
const stored = (() => { try { return localStorage.getItem('devobs-bcl'); } catch { return null; } })();
if (!new URL(location.href).searchParams.has('bcl') && stored !== null) S.shared.bcl = stored === '1';
S.explicitBcl = new URL(location.href).searchParams.has('bcl') || stored !== null;
showChanges(S.shared.tab === 'changes', S.shared.tab === 'changes', S.shared.proj);
root().addEventListener('click', onClick);
root().addEventListener('input', onInput);
root().addEventListener('scroll', onScroll, true);
root().addEventListener('change', ev => {
  if (ev.target.matches('[data-mobile-view]')) setFilter(ev.target.value);
  if (ev.target.matches('[data-mobile-project]')) setFilter(S.shared.filt, {proj:ev.target.value || null, rail:null});
});
document.addEventListener('keydown', onKey);
if (http) window.addEventListener('popstate', () => {
  S.shared = parseUrl(false);
  showChanges(S.shared.tab === 'changes', S.shared.tab === 'changes', S.shared.proj);
  loadPage();
});
loadPage();
}
