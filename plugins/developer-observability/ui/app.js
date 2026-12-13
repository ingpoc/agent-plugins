import {App} from '@modelcontextprotocol/ext-apps';

const http = Boolean(globalThis.DEVOBS_VIEWER);
const app = http ? null : new App({name: 'Developer observability', version: '0.1.55'});
const root = () => document.getElementById('app');
const errEl = () => document.getElementById('error');

const STATES = new Set(['Active', 'Needs recheck', 'Needs decision', 'Verifying', 'Resolved']);
const FLAGS = new Set(['New', 'Regressed']);
const SEV_N = {Critical: 4, High: 3, Medium: 2, Low: 1};
const GLYPH = {Active: '●', 'Needs recheck': '▲', 'Needs decision': '◆', Verifying: '◐', Resolved: '✓'};
const TABS = ['inbox', 'changes', 'activity', 'coverage', 'usage', 'issue'];
const FILTS = new Set(['all', 'new', 'regressed', 'Needs decision', 'Needs recheck', 'Verifying', 'Active', 'Resolved']);

const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]));

const initialShared = () => ({
  sel: null, filt: 'all', proj: null, day: null, bcl: false, tab: 'inbox',
  y: 0, since: false, sort: 'priority', q: '', snapshot: null, card: false,
});

/** Host / List / Drawer machines with shared scope generation (design §3.8). */
function createStore() {
  return {
    host: 'Booting', // Booting | Bound | Disconnected
    list: 'Idle', // Idle | Loading | Ready | Appending | Error
    drawer: 'Closed', // Closed | Loading | Loaded | Error
    generation: 0,
    requestId: 0,
    drawerReq: 0,
    discarded: 0,
    scale: 1,
    urlOpen: false,
    more: false,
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

function tool(name, args) {
  return app.callServerTool({name, arguments: args}).then((r) => {
    const d = r.structuredContent ?? JSON.parse(r.content?.find((x) => x.type === 'text')?.text ?? '{}');
    if (r.isError || d.error) throw Error(d.error || 'tool_error');
    return d;
  });
}

async function fetchInbox(params) {
  const q = new URLSearchParams();
  q.set('format', 'full');
  q.set('limit', '20');
  if (params.project) q.set('project', params.project);
  if (params.cursor) q.set('cursor', params.cursor);
  if (http) {
    const res = await fetch(`/api/inbox?${q}`);
    const data = await res.json();
    if (data.error) throw Error(data.error);
    return data;
  }
  return tool('observability_inbox', {
    project_id: params.project || undefined,
    limit: 20,
    format: 'full',
  });
}

async function fetchEvidence(issueId, snapshotId) {
  if (http) {
    const q = new URLSearchParams({issue: issueId});
    if (snapshotId) q.set('snapshot_id', snapshotId);
    if (S.shared.proj) q.set('project', S.shared.proj);
    const res = await fetch(`/api/inbox/evidence?${q}`);
    const data = await res.json();
    if (data.error) throw Error(data.error);
    return data;
  }
  return tool('observability_inspect_issue', {
    project_id: S.shared.proj || 'agent-plugins',
    issue_id: issueId,
    inbox: true,
    snapshot_id: snapshotId,
  });
}

function parseUrl() {
  const q = new URL(location.href).searchParams;
  const sh = initialShared();
  if (q.get('view') && TABS.includes(q.get('view'))) sh.tab = q.get('view');
  if (q.has('issue')) sh.sel = q.get('issue');
  if (q.has('f')) {
    const raw = q.get('f').replace(/-/g, ' ');
    const mapped = [...FILTS].find((f) => f.toLowerCase() === raw.toLowerCase()) || raw;
    if (FILTS.has(mapped)) sh.filt = mapped;
  }
  if (q.has('p')) sh.proj = q.get('p');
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
  if (sh.filt !== 'all') p.push(`f=${encodeURIComponent(String(sh.filt).split(' ').join('-').toLowerCase())}`);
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
  const next = urlOf(S.shared);
  if (`${location.pathname}${location.search}` !== next) history.replaceState(null, '', next);
}

function patchShared(p) {
  S.shared = {...S.shared, ...p};
  syncUrl();
}

function causeText(parts) {
  if (!parts) return '-';
  const sig = parts.signature || '-';
  const check = parts.check || '-';
  const n = parts.count ?? 0;
  const diff = parts.diff || '-';
  return `${sig} · ${check} · ×${n} · ${diff}`;
}

function sevMark(band) {
  const n = SEV_N[band] || 1;
  const crit = band === 'Critical' ? ' critical' : '';
  return `<span class="sev${crit}" aria-label="Severity ${esc(band)}"><span aria-hidden>${'■'.repeat(n)}${'□'.repeat(4 - n)}</span> ${esc(band)}</span>`;
}

function stateTag(state) {
  const c = (state === 'Needs recheck' || state === 'Needs decision') ? 'var(--amber)'
    : state === 'Resolved' ? 'var(--green)' : 'var(--sub)';
  return `<span class="state-tag${reducedMotion() ? '' : ' do-fade'}" style="color:${c}"><span aria-hidden>${GLYPH[state] || '●'}</span> ${esc(state)}</span>`;
}

function bclOn() {
  return Boolean(S.shared.bcl && S.page?.bcl_available);
}

function allIssues() {
  const page = S.page;
  if (!page) return [];
  const rows = [...(page.rows || [])];
  if (page.hero) {
    const heroAsRow = {
      id: page.hero.id,
      rank: 1,
      title: page.hero.title,
      project: page.hero.project,
      score: page.hero.score,
      band: page.hero.band,
      state: page.hero.state,
      flag: page.hero.flag,
      last_seen: page.hero.last_seen,
      next_action: page.hero.next_action || page.hero.primary_action,
      cause_parts: page.hero.cause_parts,
      bcl: page.hero.bcl,
      cause: page.hero.cause,
      impact: page.hero.impact,
      primary_action: page.hero.primary_action,
      _hero: true,
    };
    if (!rows.some((r) => r.id === heroAsRow.id)) rows.unshift(heroAsRow);
  }
  return rows;
}

function pass(r, sh) {
  if (sh.filt === 'new' && r.flag !== 'New') return false;
  if (sh.filt === 'regressed' && r.flag !== 'Regressed') return false;
  if (sh.filt !== 'all' && sh.filt !== 'new' && sh.filt !== 'regressed' && r.state !== sh.filt) return false;
  if (sh.proj && r.project !== sh.proj && r.project?.toLowerCase() !== String(sh.proj).toLowerCase()) return false;
  if (sh.q) {
    const hay = `${r.title} ${r.id}`.toLowerCase();
    if (!hay.includes(sh.q.toLowerCase())) return false;
  }
  return true;
}

function ranked(rows, sort) {
  const a = [...rows];
  if (sort === 'latest') {
    return a.sort((x, y) => String(y.last_seen).localeCompare(String(x.last_seen)) || (y.score - x.score));
  }
  return a.sort((x, y) => (x.rank - y.rank) || (y.score - x.score) || (x.id < y.id ? -1 : 1));
}

function heroOf(rows, sh) {
  const top = ranked(rows, 'priority');
  const flagged = top.filter((r) => r.flag === 'New' || r.flag === 'Regressed');
  return sh.since && flagged.length ? flagged[0] : top[0];
}

function fontCtl(withIds = false) {
  const ids = withIds
    ? [' id="smaller"', ' id="larger"']
    : ['', ''];
  return `<span style="display:inline-flex;gap:4px">
    <button class="pill" type="button"${ids[0]} data-scale="-0.1" title="Smaller text">A−</button>
    <button class="pill" type="button"${ids[1]} data-scale="0.1" title="Larger text">A+</button>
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
  const stale = S.page?.coverage?.stale;
  const staleN = (S.page?.coverage?.sources || []).filter((s) => s.status === 'stale').length;
  const actN = allIssues().filter((r) => r.flag === 'New' || r.flag === 'Regressed').length;
  const cur = sh.tab === 'issue' ? 'inbox' : sh.tab;
  const nav = [
    ['inbox', 'Inbox', ''],
    ['changes', 'Changes', ''],
    ['activity', 'Activity', actN ? String(actN) : ''],
    ['coverage', 'Coverage', stale ? `▲ ${staleN}` : ''],
    ['usage', 'Usage', ''],
  ];
  return `<div class="top">
    <div class="top-row">
      <span class="brand">Developer Observability</span>
      ${stale ? `<button type="button" class="pill" data-tab="coverage"><span class="badge stale">▲ ${staleN} stale</span></button>` : ''}
      ${fontCtl(true)}
      <button type="button" class="pill${S.urlOpen ? ' active' : ''}" data-url-toggle title="Same state in the browser viewer">↗ Viewer</button>
    </div>
    <div class="tabs" role="tablist">
      ${nav.map(([k, label, badge]) => `<button type="button" class="tab" role="tab" data-tab="${k}" aria-current="${k === cur ? 'page' : 'false'}">${label}${badge ? ` <span class="badge${k === 'coverage' && stale ? ' stale' : ''}">${esc(badge)}</span>` : ''}</button>`).join('')}
    </div>
    ${S.urlOpen ? `<div class="url-bar do-fade"><span class="mono" style="color:var(--ink)">${esc(`127.0.0.1:8780${urlOf(sh)}`)}</span></div>` : ''}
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
      <div class="label">${since ? 'Top new or regressed' : 'Top issue'}</div>
      <span style="margin-left:auto">${sevMark(band)} <span style="color:var(--sub)">· ${esc(hero.score)}</span></span>
      ${stateTag(hero.state)}
    </div>
    <div class="hero-title" data-hero-title>${esc(hero.title)}</div>
    <div class="hero-cause">${esc(hero.cause || '')}</div>
    <div class="cause" style="margin-top:4px">${esc(causeText(hero.cause_parts))}</div>
    <div style="display:flex;flex-wrap:wrap;gap:16px;margin-top:10px;color:var(--sub);font-size:1rem">
      <span style="color:var(--ink);font-weight:600">${esc(hero.impact || '')}</span>
      <span>Last ${esc(hero.last_seen || '')}</span>
      <span>${esc(hero.project)}${bcl ? ` · PR ${hero.bcl.pr != null ? '#' + hero.bcl.pr : '—'} · ${esc(hero.bcl.round)}` : ''}</span>
    </div>
    <div style="margin-top:14px"><button type="button" class="btn primary" data-open="${esc(hero.id)}">${esc(hero.primary_action || hero.next_action || 'Open')} →</button></div>
  </div>`;
}

function renderGlance() {
  const c = S.page?.counts || {new: {value: 0, delta: 0}, regressions: {value: 0, delta: 0}, needs_decision: {value: 0, delta: 0}};
  const items = [
    ['new', 'New since last look', c.new],
    ['regressed', 'Regressions', c.regressions],
    ['Needs decision', 'Need a decision', c.needs_decision],
  ];
  return `<div class="glance" data-glance>${items.map(([f, label, cd]) => {
    const active = S.shared.filt === f;
    const delta = f !== 'Needs decision' && cd.delta > 0 ? `<span style="margin-left:auto;color:var(--sub)">+${cd.delta}</span>` : '';
    return `<button type="button" class="glance-item" data-filt="${esc(f)}" aria-pressed="${active}">
      <span class="glance-n">${cd.value}</span><span>${esc(label)}</span>${delta}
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
    <button type="button" class="timeline-head" data-timeline-toggle>
      <span style="color:var(--sub)">${open ? '▾' : '▸'}</span>
      <span style="font-weight:600">Timeline</span>
      ${spark}
      <span style="color:var(--sub)">${today} failures today · ${total} in 7 d</span>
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
  const ev = S.evidence;
  return `<aside class="do-detail do-pane" data-selected-issue="${esc(row.id)}">
    <div style="display:flex;align-items:center;gap:8px">
      <div class="label">Issue</div>
      <button type="button" aria-label="Close" data-close style="margin-left:auto;color:var(--sub);margin-bottom:6px">✕</button>
    </div>
    <div class="pane-title">${esc(row.title)}</div>
    <div style="margin:4px 0 8px"><span class="mono">${esc(row.id)}${bcl ? ` · ${esc(row.bcl.round)}` : ''}</span></div>
    <div style="display:flex;flex-wrap:wrap;gap:12px;margin-bottom:6px">${sevMark(row.band)} ${stateTag(row.state)}</div>
    ${bcl ? `<div style="font-size:1rem;color:var(--sub);margin-bottom:6px">PR ${row.bcl.pr != null ? '#' + row.bcl.pr : '—'} · ${esc(row.bcl.round)} · ${esc(row.bcl.phase)}</div>` : ''}
    <div class="cause">${esc(causeText(row.cause_parts))}</div>
    <div class="factors">
      <div class="label">Why ${esc(row.score)}/100</div>
      <div class="factor"><span style="color:var(--sub)">Band (snapshot)</span><span class="v">${esc(row.band)}</span></div>
      <div class="factor"><span style="color:var(--sub)">Score</span><span class="v">${esc(row.score)}</span></div>
      <div class="factor"><span style="color:var(--sub)">Last seen</span><span class="v">${esc(row.last_seen)}</span></div>
    </div>
    <div class="factors">
      <div class="label">Evidence</div>
      <div style="font-size:1rem">${esc(ev?.summary || row.cause || 'Observed')}</div>
      <details style="margin-top:6px"><summary style="cursor:pointer;color:var(--blue)">Timeline · ${esc((ev?.events || []).length || 1)}</summary>
        <div class="do-open" style="margin-top:4px;font-size:1rem">${(ev?.events || [{at: row.last_seen, text: 'latest'}]).map((e) =>
    `<div style="display:flex;gap:10px"><span class="mono">${esc(e.at || '')}</span><span>${esc(e.text || e.outcome || '')}</span></div>`).join('')}</div>
      </details>
    </div>
    <div class="factors">
      <div class="label">Next</div>
      <div style="font-size:1rem;margin-bottom:8px">${esc(row.next_action || '-')}</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button type="button" class="btn primary" data-investigate="${esc(row.id)}">Investigate</button>
        <button type="button" class="btn" data-tab="issue">Open detail →</button>
      </div>
    </div>
  </aside>`;
}

function renderInbox() {
  const sh = S.shared;
  const rows = allIssues();
  const hero = heroOf(rows, sh) || S.page?.hero;
  let list = ranked(rows, sh.sort).filter((r) => r.id !== hero?.id && pass(r, sh));
  if (sh.since) list = [...list.filter((r) => r.flag), ...list.filter((r) => !r.flag)];
  if (bclOn()) list = [...list.filter((r) => r.bcl), ...list.filter((r) => !r.bcl)];
  // day filter uses timeline index — issues without per-day data pass when day unset
  if (sh.day !== null && sh.day !== undefined && S.page?.timeline?.[sh.day]) {
    // Keep list when timeline day selected; server may refine later. Soft filter: prefer flagged that day via last_seen prefix.
    const day = S.page.timeline[sh.day].day;
    const dayHits = list.filter((r) => String(r.last_seen || '').startsWith(day));
    if (dayHits.length) list = dayHits;
  }
  const shown = S.more ? list : list.slice(0, 5);
  const hidden = Math.max(0, list.length - shown.length);
  const selRow = sh.sel ? rows.find((r) => r.id === sh.sel) : null;
  const views = [['all', 'All open'], ['new', 'New'], ['regressed', 'Regressions'], ['Needs decision', 'Needs decision'], ['Needs recheck', 'Needs recheck'], ['Verifying', 'Verifying']];
  const count = (f) => rows.filter((r) => (f === 'all' ? true : f === 'new' ? r.flag === 'New' : f === 'regressed' ? r.flag === 'Regressed' : r.state === f)).length;
  const projects = S.page?.projects || [];
  const chips = [];
  if (sh.filt !== 'all') chips.push([sh.filt === 'new' ? 'New' : sh.filt === 'regressed' ? 'Regressed' : sh.filt, 'filt']);
  if (sh.proj) chips.push([sh.proj, 'proj']);
  if (sh.day !== null && sh.day !== undefined) chips.push([S.page?.timeline?.[sh.day]?.day || String(sh.day), 'day']);

  const grp = (r) => (r.bcl ? `PR ${r.bcl.pr != null ? '#' + r.bcl.pr : '—'} · ${r.bcl.round}` : 'No round');

  return `<div class="do-body${selRow ? ' det' : ''}">
    <nav class="do-nav" aria-label="Views">
      <div class="label">Views</div>
      ${views.map(([f, label]) => `<button type="button" class="nav-item" data-filt="${esc(f)}" aria-current="${sh.filt === f}">${esc(label)}<span class="n">${count(f)}</span></button>`).join('')}
      <div style="height:14px"></div>
      <div class="label">Projects</div>
      ${projects.map((p) => `<button type="button" class="nav-item" data-proj="${esc(p)}" aria-current="${sh.proj === p}">${esc(p)}<span class="n">${rows.filter((r) => r.project === p).length}</span></button>`).join('')}
    </nav>
    <div class="do-main">
      <div class="do-main-inner">
        <div class="hero-glance">${renderHero(hero)} ${renderGlance()}</div>
        ${renderTimeline()}
        <div class="toolbar">
          <input value="${esc(sh.q)}" data-search placeholder="Search ⌘K" aria-label="Search issues"/>
          <span class="do-sm"><span class="pill">Views ▾</span></span>
          <button type="button" class="pill" data-sort>Sort: ${sh.sort === 'priority' ? 'Priority' : 'Latest'} ⇅</button>
          <button type="button" class="pill${sh.since ? ' active' : ''}" data-since aria-pressed="${sh.since}">Since last look</button>
          ${chips.map(([c, kind]) => `<button type="button" class="pill active" data-chip-clear="${kind}">${esc(c)} ✕</button>`).join('')}
          <span style="margin-left:auto;display:inline-flex;gap:14px;align-items:center">${bclSwitch()}<span style="color:var(--sub);font-size:1rem">J K</span></span>
        </div>
        <div class="list-box" tabindex="0" aria-label="Issues. J and K move, Enter opens." data-list>
          ${shown.map((r, pos) => {
    const head = bclOn() && (pos === 0 || grp(shown[pos - 1]) !== grp(r));
    const flag = sh.since && r.flag ? `<span style="color:${r.flag === 'Regressed' ? 'var(--red)' : 'var(--amber)'};font-weight:600;font-size:1rem">${r.flag === 'Regressed' ? '↻ Regressed' : '✦ New'}</span>` : '';
    const bclPill = bclOn() && r.bcl ? `<span class="pill">${esc(r.bcl.round)} · ${esc(r.bcl.phase)}</span>` : '';
    const anim = sh.since && r.flag && !reducedMotion() ? ' do-new' : '';
    return `${head ? `<div class="grp-head">${esc(grp(r))}</div>` : ''}
            <button type="button" class="do-row${anim}${S.foc === pos ? ' do-foc' : ''}" data-open="${esc(r.id)}" data-pos="${pos}" aria-selected="${r.id === sh.sel}">
              <span>${sevMark(r.band)}</span>
              <span style="min-width:0">
                <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:baseline">
                  <span style="font-weight:600;font-size:calc(15px*var(--scale))">${esc(r.title)}</span>
                  <span class="mono">${esc(r.id)}</span>
                  ${flag}${bclPill}
                  <span class="do-qa"><span class="pill" data-investigate="${esc(r.id)}">Investigate</span></span>
                </div>
                <div class="cause">${esc(causeText(r.cause_parts))}</div>
              </span>
              <span style="text-align:right">${stateTag(r.state)}</span>
            </button>`;
  }).join('')}
        </div>
        ${(hidden > 0 || S.more) ? `<button type="button" class="more" data-more>${S.more ? '▴ Show fewer' : `▾ +${hidden} more issues`}</button>` : ''}
        ${list.length === 0 ? `<div style="padding:12px 0;color:var(--sub)">No issues match · ${chips.length} filter${chips.length === 1 ? '' : 's'}</div>` : ''}
      </div>
    </div>
    ${selRow ? renderPane(selRow) : ''}
  </div>`;
}

function renderIssue() {
  const rows = allIssues();
  const r = rows.find((x) => x.id === S.shared.sel) || heroOf(rows, S.shared);
  if (!r) return `<div class="view-pad">No issue</div>`;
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
      <div class="cause">${esc(causeText(r.cause_parts))}</div>
    </div>
    <div class="view-pad">
      <div class="factor"><span style="color:var(--sub)">Score</span><span class="v">${esc(r.score)}/100</span></div>
      <div class="factor"><span style="color:var(--sub)">Band</span><span class="v">${esc(r.band)}</span></div>
      <div class="factor"><span style="color:var(--sub)">Last seen</span><span class="v">${esc(r.last_seen)}</span></div>
      ${bcl ? `<div class="factor"><span style="color:var(--sub)">PR / round</span><span class="v">${r.bcl.pr != null ? '#' + r.bcl.pr : '—'} · ${esc(r.bcl.round)} · ${esc(r.bcl.phase)}</span></div>` : ''}
      <div style="margin-top:12px"><button type="button" class="btn primary" data-investigate="${esc(r.id)}">Investigate</button></div>
    </div>
  </div>`;
}

function renderChanges() {
  const bcl = bclOn();
  const sets = [['Hook review', 'Auto-derived', '26'], ['PR #132', bcl ? 'BCL · R1' : 'Linked', '33'], ['Uncommitted', '', '4'], ['Unattributed', '', '2']];
  return `<div class="do-fade view-pad">
    <div class="view-title">Change sets</div>
    <div style="font-size:1rem;color:var(--sub);margin:2px 0 10px">26 reported · 8 accepted · <span style="color:var(--amber)">▲ attribution incomplete</span></div>
    ${sets.map(([a, b, n]) => `<div class="factor"><span>${esc(a)}${b ? ` <span style="color:var(--sub)">· ${esc(b)}</span>` : ''}</span><span class="v" style="color:var(--sub)">${esc(n)}</span></div>`).join('')}
    ${fontCtl()}
  </div>`;
}

function renderCoverage() {
  const sources = S.page?.coverage?.sources || [];
  const stale = S.page?.coverage?.stale;
  const bcl = bclOn();
  const vis = sources.filter((s) => bcl || !/bcl/i.test(s.source));
  return `<div class="do-fade view-pad">${vis.map((s) => {
    const flag = s.status === 'stale' || s.status === 'none';
    return `<div class="src-row"><span style="font-weight:600">${esc(s.source)}</span><span style="color:var(--sub)"></span>
      <span style="text-align:right;color:${flag && stale ? 'var(--amber)' : 'var(--sub)'}">${flag ? `▲ ${esc(s.status)}` : '—'}</span></div>`;
  }).join('') || '<div style="color:var(--sub)">No coverage rows</div>'}${fontCtl()}</div>`;
}

function renderUsage() {
  const rows = [['PR jobs', '16', '0/16'], ['Grok Build', '74', '?'], ['Cursor', '8', '?']];
  return `<div class="do-fade view-pad">
    <div class="grid3" style="color:var(--sub);padding-bottom:4px"><span>Task</span><span style="text-align:right">Jobs</span><span style="text-align:right">Tokens measured</span></div>
    ${rows.map(([a, b, c]) => `<div class="grid3"><span>${esc(a)}</span><span style="text-align:right">${esc(b)}</span><span style="text-align:right;color:var(--amber)">▲ ${c === '?' ? 'unknown' : esc(c)}</span></div>`).join('')}
    ${fontCtl()}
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
    <div style="display:flex;align-items:center;margin-bottom:6px"><span class="view-title">Since last look</span><span style="margin-left:auto"><button type="button" class="btn">Mark seen</button></span></div>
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
  const rows = ranked(allIssues(), 'priority');
  const hero = heroOf(rows, sh);
  const rest = rows.filter((r) => r.id !== hero?.id);
  const stale = S.page?.coverage?.stale;
  const bcl = bclOn();
  if (!hero) return '<div class="card view-pad">No issues</div>';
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
      <div style="font-size:1rem;margin-top:4px">${esc(hero.cause || '')}</div>
      <div class="cause">${esc(causeText(hero.cause_parts))}</div>
      <div style="font-size:1rem;color:var(--sub);margin-top:2px">${esc(hero.impact || '')} · Last ${esc(hero.last_seen)}${bcl && hero.bcl ? ` · PR ${hero.bcl.pr != null ? '#' + hero.bcl.pr : '—'} · ${esc(hero.bcl.round)}` : ''}</div>
      <div style="margin-top:10px"><button type="button" class="btn primary" data-open="${esc(hero.id)}" data-expand>${esc(hero.primary_action || hero.next_action || 'Open')} →</button></div>
    </div>
    <div style="padding:0 16px">
      ${rest.slice(0, 3).map((r) => `<button type="button" data-open="${esc(r.id)}" data-expand style="display:flex;gap:12px;align-items:flex-start;padding:10px 0;border-bottom:1px solid var(--line);cursor:pointer;width:100%;text-align:left;background:none;border-left:0;border-right:0;border-top:0;color:inherit">
        <span style="width:112px;flex-shrink:0">${sevMark(r.band)}</span>
        <span style="flex:1;min-width:0"><div style="font-weight:600">${esc(r.title)}</div><div class="cause">${esc(causeText(r.cause_parts))}</div></span>
      </button>`).join('')}
      <button type="button" class="more" data-expand>+${Math.max(0, rest.length - 3)} more issues ⤢</button>
    </div>
    <div class="footer">Fixture data</div>
  </div>`;
}

function render() {
  document.documentElement.style.setProperty('--scale', String(S.scale));
  const el = root();
  if (!el) return;
  if (S.shared.card) {
    el.innerHTML = renderInline();
    return;
  }
  const body = S.shared.tab === 'inbox' ? renderInbox()
    : S.shared.tab === 'issue' ? renderIssue()
    : S.shared.tab === 'changes' ? renderChanges()
    : S.shared.tab === 'coverage' ? renderCoverage()
    : S.shared.tab === 'usage' ? renderUsage()
    : S.shared.tab === 'activity' ? renderActivity()
    : renderInbox();
  el.innerHTML = `${topBar()}${body}<div class="footer">Fixture / snapshot data <button type="button" data-card style="color:var(--blue)">· ⤢ Inline card</button></div>`;
  const box = el.querySelector('[data-list]');
  if (box && S.shared.y) box.scrollTop = S.shared.y;
}

function invalidateScope(extra = {}) {
  S.generation += 1;
  S.drawer = 'Closed';
  S.evidence = null;
  S.more = false;
  S.foc = 0;
  patchShared({sel: null, ...extra});
  loadPage(true);
}

async function loadPage(replace) {
  const gen = ++S.generation;
  const req = ++S.requestId;
  S.list = replace || S.list === 'Idle' || S.list === 'Error' ? 'Loading' : 'Appending';
  S.error = null;
  try {
    const page = await fetchInbox({
      project: S.shared.proj,
      snapshot: S.shared.snapshot,
    });
    if (gen !== S.generation || req !== S.requestId) {
      S.discarded += 1;
      return;
    }
    if (page.kind !== 'inbox_page' || page.format !== 'full') throw Error('invalid_page');
    if (!page.schema_version || !page.snapshot_id || !page.band) throw Error('invalid_page');
    // Prefer snapshot bcl_available default for BCL switch when unset in URL and storage
    if (!new URL(location.href).searchParams.has('bcl')) {
      try {
        const stored = localStorage.getItem('devobs-bcl');
        if (stored === '1' || stored === '0') S.shared.bcl = stored === '1';
        else S.shared.bcl = Boolean(page.bcl_available);
      } catch {
        S.shared.bcl = Boolean(page.bcl_available);
      }
    }
    S.page = page;
    S.shared.snapshot = page.snapshot_id;
    S.list = 'Ready';
    S.host = 'Bound';
    syncUrl();
    render();
    if (S.shared.sel) openIssue(S.shared.sel, false);
  } catch (e) {
    if (gen !== S.generation) return;
    S.list = 'Error';
    S.error = e.message || String(e);
    const node = errEl();
    if (node) {
      node.hidden = false;
      node.textContent = `Unable to load inbox · ${S.error}`;
    }
    render();
  }
}

async function openIssue(id, setTab) {
  const req = ++S.drawerReq;
  S.drawer = 'Loading';
  patchShared({sel: id, ...(setTab ? {tab: 'inbox'} : {})});
  render();
  try {
    const ev = await fetchEvidence(id, S.page?.snapshot_id || S.shared.snapshot);
    if (req !== S.drawerReq) {
      S.discarded += 1;
      return;
    }
    S.evidence = ev;
    S.drawer = 'Loaded';
    render();
  } catch (e) {
    if (req !== S.drawerReq) return;
    S.evidence = {summary: e.message || 'error', events: []};
    S.drawer = 'Error';
    render();
  }
}

function closeDrawer() {
  S.drawerReq += 1;
  S.drawer = 'Closed';
  S.evidence = null;
  patchShared({sel: null});
  render();
  const box = root()?.querySelector('[data-list]');
  box?.focus();
}

function onClick(ev) {
  const t = ev.target.closest('[data-tab],[data-open],[data-close],[data-filt],[data-proj],[data-scale],[data-bcl-toggle],[data-url-toggle],[data-sort],[data-since],[data-chip-clear],[data-timeline-toggle],[data-day],[data-more],[data-investigate],[data-search],[data-card],[data-expand]');
  if (!t) return;
  if (t.dataset.tab) {
    if (t.dataset.tab === 'inbox' && S.shared.tab === 'issue') patchShared({tab: 'inbox'});
    else if (t.dataset.tab === 'issue') patchShared({tab: 'issue'});
    else patchShared({tab: t.dataset.tab, sel: t.dataset.tab === 'inbox' ? S.shared.sel : S.shared.sel});
    render();
    return;
  }
  if (t.dataset.open) {
    openIssue(t.dataset.open, true);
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
    const f = t.dataset.filt;
    patchShared({filt: S.shared.filt === f ? 'all' : f, tab: 'inbox'});
    S.foc = 0;
    render();
    return;
  }
  if (t.dataset.proj) {
    patchShared({proj: S.shared.proj === t.dataset.proj ? null : t.dataset.proj});
    invalidateScope({});
    return;
  }
  if (t.dataset.scale) {
    const next = Math.min(1.4, Math.max(1, Math.round((S.scale + Number(t.dataset.scale)) * 10) / 10));
    S.scale = next;
    try { localStorage.setItem('devobs-scale', String(next)); } catch {}
    render();
    return;
  }
  if (t.dataset.bclToggle != null) {
    if (!S.page?.bcl_available) return;
    const next = !S.shared.bcl;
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
    patchShared({sort: S.shared.sort === 'priority' ? 'latest' : 'priority'});
    render();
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
    if (k === 'filt') patchShared({filt: 'all'});
    if (k === 'proj') patchShared({proj: null});
    if (k === 'day') patchShared({day: null});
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
    S.more = !S.more;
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
  if (ev.key === 'Escape') {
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
  rows[S.foc]?.scrollIntoView({block: 'nearest'});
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

function boot() {
  try {
    const stored = localStorage.getItem('devobs-scale');
    if (stored) S.scale = Math.min(1.4, Math.max(1, Number(stored) || 1));
  } catch {}
  S.shared = parseUrl();
  S.host = 'Booting';
  document.addEventListener('click', onClick);
  document.addEventListener('keydown', onKey);
  document.addEventListener('input', onInput);
  document.addEventListener('scroll', onScroll, true);
  if (http) loadPage(true);
  else {
    app.ontoolresult = () => {};
    app.connect().then(() => loadPage(true)).catch((e) => {
      const node = errEl();
      if (node) {
        node.hidden = false;
        node.textContent = e.message;
      }
    });
  }
}

boot();
