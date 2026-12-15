// Publish atomically: the filter rail covers the whole snapshot, not just page one.
export function createInboxLoader(fetchPage) {
  let generation = 0;
  return async scope => {
    const request = ++generation;
    try {
      const page = await fetchPage(scope);
      if (request !== generation) return null;
      if (page.kind !== 'inbox_page' || page.format !== 'full' || !page.snapshot_id) throw new Error('invalid_page');
      const rows = [...page.rows];
      const seen = new Set();
      let cursor = page.paging?.cursor;
      while (cursor) {
        if (seen.has(cursor)) throw new Error('invalid_cursor');
        seen.add(cursor);
        const next = await fetchPage(scope, cursor);
        if (request !== generation) return null;
        if (next.snapshot_id !== page.snapshot_id || next.scope_digest !== page.scope_digest) throw new Error('snapshot_changed');
        rows.push(...next.rows);
        cursor = next.paging?.cursor;
      }
      return {page:{...page, rows}};
    } catch (error) {
      return request === generation ? {error} : null;
    }
  };
}

export function inboxRail(rows, coverage) {
  const bands = ['Critical','High','Medium','Low']
    .map(band => ({band,count:rows.filter(r => r.band === band).length})).filter(b => b.count);
  const checks = new Map();
  let oldest = null;
  for (const row of rows) {
    const check = row.cause_parts?.check;
    if (check && check !== '-' && check !== '—') checks.set(check, (checks.get(check) || 0) + 1);
    if (Number.isFinite(Date.parse(row.last_seen)) && (!oldest || Date.parse(row.last_seen) < Date.parse(oldest.last_seen))) oldest = row;
  }
  return {
    bands,
    failing_checks: [...checks].sort((a,b) => b[1] - a[1]).slice(0, 4).map(([check,count]) => ({check,count})),
    oldest_open: oldest ? {issue_id:oldest.id,last_seen:oldest.last_seen} : null,
    coverage_gaps: (coverage?.sources || []).filter(s => !['collected', 'healthy_idle'].includes(s.status)),
  };
}
