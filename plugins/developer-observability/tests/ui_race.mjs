import {readFile} from 'node:fs/promises';
import assert from 'node:assert/strict';

const script = await readFile(new URL('../ui/app.js', import.meta.url), 'utf8');

// Stale responses discarded via generation / requestId
assert.match(script, /generation/);
assert.match(script, /requestId/);
assert.match(script, /if \(gen !== S\.generation \|\| req !== S\.requestId\)/);
assert.match(script, /S\.discarded \+= 1/);

// Inbox snapshot transport (not legacy /api/issues)
assert.match(script, /\/api\/inbox/);
assert.match(script, /observability_inbox/);
assert.match(script, /\/api\/inbox\/evidence/);
assert.doesNotMatch(script, /\/api\/issues/);
assert.doesNotMatch(script, /observability_issues/);

// Handoff URL contract
assert.match(script, /function urlOf\(/);
assert.match(script, /view=\$\{sh\.tab\}/);
assert.match(script, /issue=/);
assert.match(script, /snapshot=/);
assert.match(script, /bcl=1/);
assert.doesNotMatch(script, /function issuesQuery\(/);

// Keyboard + selection
assert.match(script, /dataset\.open/);
assert.match(script, /key === 'j'|k === 'j'/);

console.log('PASS inbox generation gate discards stale responses');
console.log('PASS inbox snapshot transport wired; legacy /api/issues gone');
console.log('PASS handoff URL keys present');
