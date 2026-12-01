# Trim (opt-in de-bloat)

Call only when the owner says the list, skill, or BCL process feels bloated — thrash, duplicate paths, or tokens spent without moving a finding. Does **not** replace [Introspect](introspect.md) after Verify.

## Displacement

Replaces ad-hoc “we should clean this up” sessions. Does not add a new `bcl` stage or gate.

## Steps

1. Freeze HEAD (`git rev-parse --short HEAD`). All later proof must stay on that revision until a cut lands.
2. From the last real run (receipt, wall, child thrash, release-check friction), name **one** biggest avoidable cost. List keepable outcomes from that run (verified fixes, passing acceptances, receipts) and **retain them** — a wasteful path does not justify discarding counted work. Exception: if a live child is clearly off-router / thrashing hard with no progress, **stop it immediately**, keep only what already landed, and cut that waste now — do not wait for a doomed path to finish.
3. Cut in order only as far as needed: **delete → simplify → merge → optimize → automate**. Prefer delete. Every add names what it displaces. Do not revert keepable outcomes to “start clean”; cut the path and prove on the next run.
4. Land the cut with a named acceptance (red then green). Point fix jobs at [implementer-fast-path.md](implementer-fast-path.md).
5. Two consecutive e2e passes on that **same** revision (lean acceptances + full Collect→report when the defect is workflow-shaped), building on retained outcomes.
6. Fresh independent review: `VERDICT: NO_WORTHWHILE_CHANGE` (or land the named Must-fix and repeat from step 1 on the new HEAD).
7. Write keep/defer reasons for leftovers out of scope. Stop.

## Done when

Trim is accepted only when all of these hold:

1. Owner-triggered (not auto every round).
2. One biggest avoidable cost named from a real prior run; keepable outcomes from that run retained (or explicitly none).
3. Cut landed with a named acceptance (red then green); adds name what they displace.
4. Two consecutive e2e passes on the same frozen HEAD after the cut.
5. Fresh independent review: `VERDICT: NO_WORTHWHILE_CHANGE` (else land Must-fix and restart on the new HEAD).
6. Every leftover candidate has an explicit keep/defer reason.
7. No skill tour / full suite unless the acceptance named it; Introspect not replaced.

## Stop rules

- No second skill tour; no full suite unless the acceptance names it.
- Do not discard verified/keepable outcomes because the run that produced them was inefficient — remove the waste and prove on the next run.
- Do stop a live agent that is clearly going out of the way / thrashing hard; cut that waste immediately rather than letting tokens burn.
- Do not auto-run Trim every round — that is bloating.
- Introspect stays the after-Verify record; Trim is the heavier measured campaign when Introspect is not enough.

## Principles check

Subtract first; encode lessons in structure; small verifiable units; done only after real check.
