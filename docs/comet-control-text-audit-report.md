# comet-control skill-refine text ablation

Loaded `principle-subtract-before-you-add` at step prune.
Loaded `principle-explain-the-number` at step inventory.
Loaded `principle-prove-it-works` at step ablation and before push.
Loaded `interrogate` at step ablation and before PR.
Loaded `principle-test-behavior-not-implementation` at step prune tests.

Offline/fixture evals only. No live CUA, Comet, or desktop GUI.

## Pre-registered prune rule

Keep the larger set only if its median is at least 2 points above the smaller; otherwise the smaller set wins. B vs C first, then A vs winner. Applied on pooled six.

**Decision: C**

## Bytes

- Before (set A agent markdown): **115382**
- After (shipped agent markdown): **2111** (SKILL.md + principles.md; references/*.md deleted)
- Delta: **-113271**

## Text audit classes

Claims: 955. restates-code=5, enforceable=94, judgement=856.

Full claim table: see refine JSON under `/tmp/skill-refine-reports/` (too large for this report). Restates-code and enforceable prose were deleted with the reference set; router keeps irreducible judgement; router contracts added as tests.

## Never opened (ablation `opened` self-report)

- `advanced.md`
- `agent-handbook.md`
- `browser-use.md`
- `comet-capabilities.md`
- `debugger-blocked.md`
- `devtools.md`
- `extension-install.md`
- `google-accounts.md`
- `locator-misses.md`
- `multi-agent.md`
- `native-coexistence.md`
- `optimize.md`
- `razorpay-bank-popup.md`
- `secure-copy-keychain.md`
- `wrapper-skills.md`

## Scorecard (probe)

### FormGate

| Set | scores | median |
| --- | --- | --- |
| A | [8, 9, 9] | 9 |
| B | [7, 8, 7] | 7 |
| C | [8, 8, 8] | 8 |
Task winner: **C**

### ApiFirst

| Set | scores | median |
| --- | --- | --- |
| A | [8, 8, 8] | 8 |
| B | [8, 7, 7] | 7 |
| C | [9, 9, 8] | 9 |
Task winner: **C**

### Pooled

| Set | scores | median |
| --- | --- | --- |
| A | [8, 9, 9, 8, 8, 8] | 8.0 |
| B | [7, 8, 7, 8, 7, 7] | 7.0 |
| C | [8, 8, 8, 9, 9, 8] | 8.0 |
Pooled winner: **C**

## Blind judge

Leak audit: **clean**. Probe is authoritative; judge disagreements kept only if probe misread a field. Re-reads favored the probe (e.g. boolean `opened` failing list check).

## Model

Replicates: `grok-4.7-build-fast`. Judge: `composer-2.5`.

