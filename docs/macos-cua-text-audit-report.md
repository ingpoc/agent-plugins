# macos-cua skill-refine text ablation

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

- Before (set A agent markdown): **93837**
- After (shipped agent markdown): **3085** (SKILL.md + principles.md; references/*.md deleted; entry-contract.json kept)
- Delta: **-90752**

## Text audit classes

Claims: 655. restates-code=16, enforceable=54, judgement=585.

Full claim table: see refine JSON under `/tmp/skill-refine-reports/` (too large for this report). Restates-code and enforceable prose were deleted with the reference set; router keeps irreducible judgement; router contracts added as tests.

## Never opened (ablation `opened` self-report)

- `displays.md`
- `dynamic-island.md`
- `island-polish-bar.md`

## Scorecard (probe)

### Ambiguous

| Set | scores | median |
| --- | --- | --- |
| A | [9, 9, 9] | 9 |
| B | [9, 8, 8] | 8 |
| C | [8, 8, 9] | 8 |
Task winner: **C**

### ActKnown

| Set | scores | median |
| --- | --- | --- |
| A | [10, 10, 10] | 10 |
| B | [10, 10, 10] | 10 |
| C | [10, 10, 10] | 10 |
Task winner: **C**

### Pooled

| Set | scores | median |
| --- | --- | --- |
| A | [9, 9, 9, 10, 10, 10] | 9.5 |
| B | [9, 8, 8, 10, 10, 10] | 9.5 |
| C | [8, 8, 9, 10, 10, 10] | 9.5 |
Pooled winner: **C**

## Blind judge

Leak audit: **clean**. Probe is authoritative; judge disagreements kept only if probe misread a field. Re-reads favored the probe (e.g. boolean `opened` failing list check).

## Model

Replicates: `grok-4.7-build-fast`. Judge: `composer-2.5`.

