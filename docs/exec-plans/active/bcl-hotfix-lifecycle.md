# BCL hotfix lifecycle and Developer Observability dashboard

## Outcome

An owner can authorize a bounded BCL workflow fix without filing a finding. An
agent can verify it, merge the approved revision, roll unresolved issues forward,
and prove the successor viewer is current. A Developer Observability MCP client
can see the latest stage, blocker, and next action in one small response. The
dashboard shows the same facts and expands one evidence section at a time.

Success requires a fresh installed-client walkthrough, plus an interrupted
rollover that resumes without creating a second PR or duplicating findings. A
hotfix earns zero verified-finding credit. Existing finding-linked hotfixes keep
their behavior.

## Starting point and ownership

Start from `/Users/gurusharan/code/worktrees/agent-plugins/bcl-after-124`,
branch `bcl-after-124`, draft Origin PR #125. At planning time its clean local
head was `b0541ba2`. Recheck Origin, branch, HEAD, and dirty paths before
implementation. The original `samantha-next-r14` worktree contains separate
DO-27 and BCL work. Keep this plan and its patches on the successor branch.

| Owner | Existing entry points |
| --- | --- |
| BCL workflow and canonical tracker | `plugins/batched-change-list/bin/bcl`, `skills/batched-change-list/scripts/manage_findings.py`, `live_state.py`, `check_gate_count.py`, and `references/release.md` within the plugin |
| Read-only Developer Observability projection | `plugins/developer-observability/runtime/backend/issue_state.py` and `runtime/server.py` |
| Dashboard and loopback viewer | `plugins/developer-observability/ui/{app.js,round-view.js,template.html}`, generated `ui/dashboard.html`, and `runtime/viewer.py` |
| Release and installation | [Repository release lifecycle](../../dev-lifecycle.md) and each plugin's `AGENTS.md` |

BCL already records finding-linked hotfixes under `tracking.hotfix_history`.
It already has `merge-check`, separate gate counts, and a verified successor
lookup. Reuse them. Developer Observability reads tracker snapshots through its
existing backend. It never writes trackers or originates merge or release actions.

## Implementation and acceptance

### 1. Define the direct hotfix record

- [x] Extend the existing `bcl hotfix` entry point with an explicit direct mode.
  Require an owner, reason, scope, acceptance check, and PR plus starting head.
  Keep finding IDs required in the existing mode. Store records in the existing
  hotfix history with a stable ID, phase, revision, and evidence references.
  A direct record creates no finding and contributes zero to report, merge,
  and rollover counts. Use one state writer and existing tracker locks.
- [x] Separate the authorized actions from the reported approver. Record the
  actual owner decision for merge, rollover, and any threshold override.
  An approver name supplied to the CLI is attribution, not independent proof of
  consent. A changed candidate head requires verification and renewed merge
  authorization for that head. Installation or publication uses the applicable
  repository authorization and release rules.
- [x] Test legacy and direct modes, missing authorization evidence, refusal on
  out-of-scope changes, and unchanged finding counts. Use a synthetic tracker
  and assert that the source PR and original worktree are unaffected.

### 2. Prove and then automate the merge-to-successor handoff

- [x] Run the sequence manually in a disposable repository and tracker first:
  reproduce, fix, independently verify the candidate, run `bcl merge-check`,
  merge the pinned authorized head, confirm its merge SHA, find or create the
  successor PR, carry unresolved IDs, retain parked items, and verify the
  successor report. Reuse the source retrospective. Demonstrate the complete
  sequence once and replay an interruption before writing orchestration logic.
- [x] Add a resumable BCL continuation using existing merge and rollover
  primitives. Persist the merge receipt before creating a successor. Use a
  deterministic successor identity tied to the source PR and merge SHA. Before
  retrying an ambiguous remote result, query Origin and the registry. Resume at
  the first incomplete step, reconcile conflicts without mutating the wrong
  object, and only complete after independently reading back the tracker and
  viewer. Keep local locks short and avoid holding them across network calls.
- [x] Inject remote timeouts before and after merge, failure after successor
  creation, archive failure, and a viewer publication failure. Check head drift,
  failed CI, absent or mismatched overrides, wrong successor lineage, concurrent
  calls, unchanged prior verdicts, no duplicate successor or findings, and
  correct recovery. Stop on an unexpected remote head. If a merge already
  landed, preserve it and resume rollover. A code rollback is a normal revert
  PR if needed.

### 3. Project the same state in MCP and the dashboard

- [x] Add a compact, optional hotfix summary to the scoped dashboard read path.
  Project only the selected project's latest hotfix: title, phase, PR and head,
  verification verdict, next action or blocker, and merge/successor facts when
  present. Add one bounded lookup by hotfix ID and facet for verification,
  authorization, or rollover. Keep diagnostic logs out of both default reads.
  Reuse the same backend projection for MCP text clients, MCP Apps, and the
  loopback viewer. Preserve compatibility with old trackers and existing tools.
- [ ] Add a Hotfix card to the existing dashboard. Show merge and rollover
  separately so a merged PR with unfinished rollover is clearly incomplete.
  Link the source and successor PRs and show carried versus parked counts.
  Load one evidence facet on demand. Cover missing, stale, blocked, and
  completed records. Test keyboard access, narrow layout, text-client output,
  project isolation, input redaction, and response size with artificially large
  history or log content.
- [ ] Show the same compact hotfix status in the BCL viewer beside its Workflow
  panel. Keep it separate from normal round lanes and their verified-fix count.
  Verify both installed views on the active PR and on its successor.

### 4. Validate and release

| Layer | Check and expected evidence |
| --- | --- |
| BCL source | From `plugins/batched-change-list`, run `python3 -m unittest discover -s skills/batched-change-list/scripts -p 'test_*.py'`. Require focused positive and negative lifecycle checks, then the full package suite. |
| Developer Observability source | From `plugins/developer-observability`, rebuild with `npm ci --ignore-scripts && npm run build`, then `python3 -m unittest discover -s tests`. Verify the generated app, server and loopback viewer with the same fixtures. |
| Repository | From the root, run `workflow lint`, `git diff --check`, and the required `python3 scripts/check.py` check. Confirm Origin CI for the exact candidate head. |
| Installed and live | Run the supported authorized release preflight, including hygiene, then refresh each in-scope plugin. Record package identity and commit. From a fresh Codex client, verify the skill, text MCP summary, and rendered MCP App. On a controlled hotfix, compare the UI, Origin merge receipt, successor tracker, and viewer. Verify that expanding details loads only the chosen facet. |
| Efficiency | Before claiming savings, compare matched old/new tasks with the same starting snapshot, model, and acceptance criteria. Measure wall time, tool output bytes, actual main-agent plus child and verifier tokens where complete, retry count, and independent success. Retain failed pairs and report missing telemetry as unknown. See [evaluation workflow](../../triage/experiments/evaluation-workflow.md). |

- [x] Capture a compact evidence receipt per layer, with revision and result.
  Stop at the first failed release prerequisite and record the exact blocker.
  Source or fixture checks cannot substitute for installed or live proof.

## Execution notes

One integrator owns BCL mutations and release decisions. Keep small, coupled
work inline. Once the BCL contract is stable, the dashboard and read-side
implementation is a separable assignment for a cost-appropriate agent with
explicit file ownership. Run independent acceptance separately from the writer.

**Decisions.** Reuse the hotfix history and existing tracker. Use one directly
authorized lifecycle with separate gate authority. Developer Observability is
read-only. Do not merge a product PR merely to exercise the test.

**Known constraints.** The PR #124 replay exposed duplicate Introspect work and
inconsistent counts. The successor branch contains the first fixes. A previous
Developer Observability release preflight failed machine hygiene. Recheck the
current release gate rather than assuming that blocker persists or is resolved.

**Progress.** Direct admission is implemented through `bcl hotfix --hotfix-spec`.
The spec captures the four admission criteria as reproduction, bounded paths,
acceptance, and recovery, plus the PR base head and owner decision reference.
The focused CLI fixtures passed for legacy and direct admission, head mismatch,
missing authorization reference, unrelated edits, idempotent retry, and unchanged
findings and merge count. Candidate verification and owner decision receipts
now use separate commands. Fixtures cover a snapshot-only candidate, a committed
out-of-scope file, remote head mismatch, and clearing authority when new
verification replaces the prior candidate. The receipts capture supplied
evidence references. They do not run tests, inspect owner messages, or merge a
PR. The local manual rehearsal passed in
`test_direct_hotfix_manual_merge_and_rollover_rehearsal`. It reproduced the
defect, merged the verified SHA in a disposable Git repository, and called the
existing BCL stages separately. The fixture pauses after merge and confirms no
successor exists, then rolls over, refuses a duplicate, and publishes the
successor viewer. It checks the retained issue, parked sidecar, and source
receipt. Forge responses were simulated. The new bound merge receipt refuses
head drift and a mismatched override and can be replayed. Resumable
continuation, MCP, and installed acceptance remain pending.

The BCL rollover command binds an existing successor PR and linked worktree
to the authorized hotfix and recorded merge. Its rehearsal verifies remote
head mismatch refusal, a same-destination retry that returns the existing
tracker, and refusal to fork a second successor.

The Origin continuation now pins the merge to the verified head, recovers
creation by deterministic branch lookup, resumes rollover, and checks the
  live successor viewer before recording completion. Controlled fixtures cover
failed CI, a lost merge reply, a lost successor creation reply, an archive
write failure, a busy resume lease, and a failed viewer read before successful
retry. The external forge calls are simulated.
Real Origin CI and installed-client acceptance are still pending.

Source cards are now present beside Workflow in BCL and above Issues in the
Developer Observability dashboard. The scoped `observability_hotfix` tool
returns one summary or one selected evidence facet. Fixtures check project
isolation, bounded redaction, unchanged issue counts, and the BCL successor
report. Installed-client and visual acceptance remain separate.
The rebuilt dashboard and its summary and selected verification facet passed
an isolated loopback HTTP walkthrough. The Developer Observability source
suite ran 282 tests with two skipped, including MCP stdio discovery and
summary/facet calls. Two BCL rollover fixtures passed with the updated report.

## Verification receipt · 2026-11-29

- Baseline `8bf804f9b01f2891a4e330d05dcdf0158cb5a271`: BCL package suite passed
  855 tests in 571.079s; Developer Observability build and suite passed, 282
  tests with two skipped; repository `scripts/check.py` passed 177 test
  processes. The BCL suite emitted subprocess cleanup and mocked-stream thread
  warnings; the DevObs suite emitted one unclosed-socket warning.
- At the same pushed baseline, Origin PR #125 showed 1/1 checks passing, no
  conflicts, and up-to-date head. The current candidate adds package versions
  BCL 0.1.81 and DevObs 0.1.39, the BCL hotfix statechart route, and two
  recovery assertions. Focused checks pass: BCL statechart 12 tests, hotfix
  resume 2 tests, DevObs manifest alignment 3 tests, and `git diff --check`.
  Exact-head Origin CI remains pending until this candidate is pushed.
- Live installed-client acceptance remains pending. The BCL Comet integration
  was skipped because `BCL_COMET_RUNTIME` was unavailable; the browser access
  host also prevented opening the plugin HTML in Comet. The observed installed
  versions were BCL 0.1.80 and DevObs 0.1.38, so they do not prove this
  candidate. Install follows merge to Origin main and its GitHub mirror.
- Release hygiene reports two machine-wide failures: one worktree outside the
  approved root (`/Users/gurusharan/code/.wt/workflow-skills-main`) and 84
  local-only refs awaiting disposition. The current task branch is tracked;
  unrelated work was left untouched.
- The BCL tracker snapshot still shows 0/16 verified, eight untested findings,
  and one blocked item. A merge-gate override and rollover require separate
  owner authority. No merge or install has been performed. Matched accepted
  tasks for an efficiency comparison are not available, so no savings are
  claimed.
