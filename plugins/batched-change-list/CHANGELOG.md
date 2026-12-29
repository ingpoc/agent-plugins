## 0.2.4

- When `bcl` is not on PATH, AGENTS.md, README.md, and SKILL.md name this plugin's `bin/bcl`. A missing `--data` tracker prints adopt guidance instead of a traceback.

## 0.2.3

- `bcl record` snapshots a repository that has no commits yet. A failed snapshot undoes only that record's finding and check, using a receipt taken under the tracker lock at write time. A concurrent tracker write stays, including a later outcome on the same finding. When live is still exactly that write, the receipt also restores the pre-write tracker bytes captured under the same lock. If the undo sidecar is missing, the generation stamped on the finding at write time still identifies that record. A successful snapshot removes that generation from live state and from the saved copy together. A snapshot commit that already landed is not rolled back.

## 0.2.2

- `bcl status --summary` prints a compact agent view under 2 KB. The HTML change-list page stays the developer viewer.
- Stage snapshots reuse the page the batch just rendered, and an adopted in-repo tracker is located from the registry without repeating `git rev-parse` and `git remote`.

## 0.2.1

- `bcl install-local` no longer recreates `~/.agents/skills/batched-change-list`. Plugins are the only source; the command prints a pointer to `plugins/batched-change-list/AGENTS.md`.

## 0.2.0

- Agent operating text is `SKILL.md`. Per-step references are gone. `principles.md` is the skill-refine editor file (template base plus five BCL lines) and `SKILL.md` links it once. Thresholds stay in `workflow_definition.json`. The Plan row defers dependents before `bcl plan`, and `scripts/check.py` rejects a returned `plan-fix.md`, a deferral that follows `bcl plan`, and a negated `bcl plan` / `bcl job` / `bcl fix` substring.

## 0.1.99

- Agent-facing text keeps one home per claim. Layout, type size, contrast, the status-flag essay, and the ship-versus-hold paragraph that `release.md` repeated are gone. Render tests, `bcl --help`, and `gate.md` plus `workflow_definition.json` own those rules. `scripts/check.py` rejects the deleted sentences if they return.

## 0.1.98

- A page load scans installed plugins at package roots only. It no longer walks inside those trees, which held the first byte past the live viewer's read.

## 0.1.97

- Lane moves, the gate count, stage prerequisites, and the checked-in statechart are now checked as foralls. Three holes stay recorded: raw status `done` skips the move table, changing a lane's finding ids skips that check, and duplicate job ids already in history stay.

## 0.1.96

- Filed findings that can be stated as a property now have a forall-style test. Screenshot identity, review-brief deltas, status deltas, blocked carry, the Closes line, record's exit code, add during verification, the sticky strip, type size, contrast, trails, and the needs-you queue are covered. Findings that are a single live session or a one-time repair stay listed as skipped.

## 0.1.95

- Removed dead code only. The page still shows stage time, not the unused plan-duration helper.
- Two jobs started together wait while a snapshot is still copying the live tracker back to the in-repo file. A start that already reserved the lane is accepted again instead of failing that lane as already running.

## 0.1.94

- `bcl status`, `bcl start`, and `bcl record` check the viewer with one byte of the page and do not run `git ls-remote` or scan installed plugins to do it. A real page load still syncs.
- `bcl` applies tracker edits in the current process. The separate `manage_findings.py` process was spending the call on import.

## 0.1.93

- Verify rejects a screenshot that matches an earlier one. A passing recheck needs a before and after pair, the before shot must be the earlier one when a shot is already stored, and the after shot is checked against that finding's done_when (BCL-214).
- `bcl brief` generates a review brief from stored state. A re-review sends only the log paths and the failing excerpt since the last verdict, with token counts for the full resend and for the delta (BCL-215).

## 0.1.92

- The skill page is the loop and its commands. Standing rules load from `references/standing-rules.md`, and version notes stay in this changelog (BCL-212).
- `bcl status` prints a short view. `bcl status --delta` prints only findings and lanes that changed. `bcl status --full` keeps the long lane text (BCL-212).
- Verified lanes can merge and roll over while a blocked finding is carried to the next list. A blocked lane is not in flight. When every other counted finding is verified and the report count is met, that blocked finding does not hold the merge or rollover gate (BCL-213).

## 0.1.91

- Change-list text stays at least 15px at every text-size setting. The Default, Larger, and Largest controls never go below that, and a smaller browser default is floored there too (BCL-220).
- Secondary text, including the muted color, the eyebrow, and issue ids, meets a 4.5:1 contrast ratio on the surfaces it sits on (BCL-221).
- A lane trail shows a failure it has events for and does not label anything as the root cause (BCL-222).
- The Needs you queue leads with the finding title, or with the one-line cause when the title is empty (BCL-223).
- Blocked and regressed lanes and issue cards start expanded with a cause line (BCL-224).

## 0.1.90

- The workflow strip stays pinned with the stage tabs, including the current stage, the round, and the fixes count. On a narrow width the round and the fixes count stay on screen while the steps scroll sideways (BCL-209).
- `bcl record` for a finding that was never added exits non-zero, prints `finding-not-found`, and names `manage_findings.py add` (BCL-210).
- Adding a finding while verification is active renders the page when `--render` is set. Without it, the error names the exact `add --render` command (BCL-211).
- The repository check now requires both a filed finding and a `Closes:` line. Either one alone fails (BCL-205).

## 0.1.89

- The repository check passes a pull request that has either a filed finding or a `Closes:` line. It does not require both (BCL-205).
- `bcl start` adopts a viewer already listening on the repo's saved port. A port held by anything else still fails, and the port never moves. Merge shuts that viewer down before signalling it, and the next serve waits until that port stops accepting connections, then binds it immediately. The suite walks start, collect, record, merge, rollover, and the viewer following the new list (BCL-206).
- The change-list header and its pull-request line wrap at 390px. The stage bar stays one scrolling row (BCL-207).

## 0.1.88

- The change-list page keeps a thin sticky stage bar under the header: Collect, Plan and fix, Review, Verify, Merge, Rollover, with the current stage highlighted. Issues stay under that bar. Workflow detail stays in Workflow and plan (BCL-204).

## 0.1.87

- A merged list whose registry has `rollover_pending` accepts `bcl record` so a verified outcome is stored before rollover. `bcl status` and tracker `get` stay readable. Other stages stay blocked.

## 0.1.86

- Grok Build's session id and agent name win when both Grok and Cursor session variables are set.
- Collect and a newly added finding record the agent. A fixed or blocked finding still clears that record.
- `bcl record FINDING-ID --outcome verified|wont-fix|blocked --note TEXT` stores a verification outcome.
- `bcl rollover` accepts a merged list whose registry has `rollover_pending`. Stage commands keep the repo viewer on the active list at the same port.

## 0.1.85

- `bcl sync` reads merged pull requests and marks findings named on a `Closes: BCL-1 / DO-2` line fixed, recording the pull request and merge commit. The same pull requests do not write again. A page load, session start or stop, and the git hook run it. There is no timer.
- A finding records the agent that moved it into plan, fix, or review, and the page shows that name beside the stage. The record is cleared when the finding is fixed or blocked. Older trackers without it still render.

## 0.1.84

- A single-app list opens on issue groups and remembers that choice only for this list; a list that names two plugins still offers By plugin (BCL-199).
- The issue card leads with why it matters and what done looks like. Workflow and the plan stay under Workflow and plan, and issue titles wrap instead of being cut off (BCL-200).
- `manage_findings.py add` keeps a stopped or completed verification run closed. A check is added only while that run is still active (BCL-203).

## 0.1.83

- Concurrent job finishes no longer double-apply a landed receipt when a sibling snapshot races: finish-job is idempotent for the same exit code, and job writes retry snapshots without re-batching (BCL concurrent finish flake).

## 0.1.82

- Routes the skill through four steps, keeps Introspect optional, and adds install-and-verify and resumable post-merge closeout commands behind the existing gates.
- Adds read-only open issue and recorded job cost reporting.
- Finalizes jobs that exit at a usage limit even when a Codex token-count record has null info (BCL-195).

## 0.1.81

- Adds direct hotfix admission without finding or verified-fix credit, binds proof and owner authority to the exact candidate head, and resumes merge and rollover without duplicate successors.
- Shows bounded hotfix progress in the BCL viewer.

## 0.1.80

- Current-install checks no longer inherit historical verification; guarded recovery restores affected lane history (BCL-202).

## 0.1.79

- Concurrent jobs can reuse a healthy viewer without failing its ownership check (BCL-191).
- The viewer shows open and settled lane counts and keeps navigation text readable (BCL-192).
- A lane stops after two consecutive plan reviews request changes; an owner can unblock it to retry (BCL-197).

## 0.1.78

- `bcl unblock --reason` now reopens a lane that was parked after blocking on two counted failures: it records the owner override, clears the park fields and returns the lane to planned, so its next plan review and fix can start. A plainly parked lane is still refused (BCL-194).

## 0.1.77

- A viewer file counts as running only when its own health check answers with its recorded identity, so a dead per-list viewer file whose process id was reused no longer reserves a port; old files are ignored, not deleted (BCL-187).
- A lane whose fix passed and is waiting for review reads Fix passed · review next instead of Paused · needs resume; a recorded pause still reads Paused (BCL-193).

## 0.1.76

- Lanes keep a failed-first, root-cause and fix-verified trail: `bcl report-step -- failed_first|root_cause TEXT` (arguments after `--` now reach the batch, which now dispatches report-step) records the step with its job and commit and emits issue_failed_first/root_cause_identified, and a passed verification adds fix_verified; the viewer shows a Trail row (BCL-179). A review accepts the fix job's `--model` as the implementer, so a lane fixed without Codex no longer needs a Codex session id (BCL-181).
- `bcl link-pr --pr-url URL` links a list started before its PR existed, and `bcl merged --pr-url URL` links and merges in one write, so such lists can be closed officially (BCL-184). `bcl repair-merged [--dry-run]` clears a merged list's leftover install.running entries and closes an active verification_run without retargeting the PR or taking over the viewer (BCL-190).
- The registry is written atomically under its own lock and every caller updates it read-modify-write inside that lock, so concurrent bcl processes no longer overwrite each other's entries (BCL-186).

## 0.1.75

- Each repo keeps one bookmarkable viewer port: chosen once from a deterministic slot that never takes another repo's saved port, saved at adoption or first viewer start, recovered from the repo's own viewer file after a registry repair (old per-list files never decide or veto it), and reused by every new list, rollover, restart and upgrade; an occupied port, two saved ports for one repo, or a port saved by another repo fail instead of moving, and serve.py needs an explicit `--port` (BCL-185).

## 0.1.74

- A rejected Codex reviewer model is recorded as a named model_rejected tool fault; the lane stays in review with a passed fix so a later review can record a Grok Bot verdict, after one Astra 6.2 retry (PR120-r5-codex-reviewer-model-fallback). A second plan review, or a fourth post-fix review, is refused until remaining items are filed as standalone findings, and a finding cannot be added to a lane under review (BCL-121).

## 0.1.73

- Job and stage events are written for a per-round view, with Codex tokens bound by a verified open-file stamp and a named gap when the source is missing; a review records the last verdict-starting block, keeps a complete CHANGES result on a nonzero exit or a missing Must-fix heading, and does not hang if a descendant retains a pipe (BCL-177, BCL-149 slice).

## 0.1.72

- Stage timestamps follow the lane's real progress, including a same-ID replan, and a finished review shows "Review passed" rather than "Paused · needs resume"; plan writes cannot supply `stage_entered_at`; review guides assign version and changelog bumps to integration (BCL-157, BCL-103). Parked and deferred lanes stay parked when another lane is updated.

## 0.1.71

- Fresh lane worktrees can be planned with `--dry-run` and created without writing the live list (`--no-record`); the next job from that worktree records the name; a fresh name replaces one existing `-rN` marker; a blocked lane can be parked for a later round with a reason and stays blocked until unblock (BCL-175, BCL-179, BCL-180).

## 0.1.70

- One lane-state table: lane states, moves and named groups are declared once in the workflow definition and every writer, the release check, the page and the chart read it; plan writes cannot claim protected runtime state, new lanes drop pending defaults, and verify admission and prerequisite checks follow the named groups (BCL-145).

## 0.1.69

- Release guidance: a lane release runs presuite scoped with `check.py --changed-since <last release>` and records which plugins ran; merge to main and Origin CI still run the full suite (BCL-176).

## 0.1.68

- `bcl snapshot` saves a pending tracker copy on its own: it saves the live list, renders the page, commits when the saved copy differs, and clears the pending mark (BCL-142).

## 0.1.67

- A new round starts cleanly: plan and fix jobs are refused after the round's introspect until the next plan is recorded; verified lanes stay verified and need not be re-planned; `bcl refresh-worktrees` gives each unverified lane a fresh worktree at the list head with its commits replayed, naming conflicting files; rollover carries gated lanes so the next list must plan them under the same id (BCL-158).
- `bcl fix-order --ids A --ids B --reason` records the fix order (who, when, why), shown on the page in that order; `bcl plan` refuses two open lanes whose declared `files` overlap (BCL-151).
- The fast pre-push gate checks the state chart from the pushed commit whenever the change-list skill changes, deletes included (BCL-134).

## 0.1.66

- Only a post-fix review's declared CHANGES counts toward the two-failure lane cap. A failed fix job is recorded as an uncounted attempt and the lane stays in fix; three failed jobs in a row still block it (BCL-163).
- The repository's pre-commit and post-merge hooks regenerate the state chart when its sources change, so a stale chart no longer fails the pre-push suite (BCL-155).
- The issue list has a By plugin | By group toggle. By plugin shows one row per plugin with its open and verified counts, its plan groups nested inside and its verified issues in a Done row (BCL-167).

## 0.1.65

- One pre-push suite per lane through `scripts/check.py`; fix jobs run only the lane's tests, and lanes shipping together share one suite job (BCL-162).
- Install readiness is `bcl release-check`: `set-activity install` and `set-stage install` refuse a lane without a passed fix, review and pre-push suite, or while another lane is in flight; the separate install-session check is gone (BCL-154).
- `add` refuses an entry that looks like an open issue unless `--new` is passed; `--into ID` appends it to that issue instead (BCL-164).
- The change-list page groups the issue list by plan group, one collapsed row per group with its issue count, and folds verified issues into a Done section (BCL-165).

## 0.1.64

- A lane gets one plan review. After it, a review CHANGES reply with ROOT CAUSE and FAILING TEST sections opens the next fix, and a further plan review is refused; a reply without them keeps the old plan-review route (BCL-153).

## 0.1.63

- Lane status is derived at render from the job receipt: a live job shows its phase, a dead unfinished one shows `Interrupted · resume at <phase>`, and a fix or review lane with no job shows `Paused · needs resume`. Chips, rows, the tally and `bcl status` share one state, and settled lanes keep their outcome (BCL-150).
- `bcl pause --reason` and `bcl resume` pause the round and refuse new job, review, install and verify starts; repeats change nothing. Stale shows only for a live job with no heartbeat or progress past the limit (BCL-150).

## 0.1.62

- The gate badge shows the rollover target as the main count (for example 7/16) with the report gate as a secondary line (BCL-141).
- The repository check runs at most six test processes by default, so timing tests stop failing under load (BCL-146).
- The review chip sits under Review, not Install; the state chart is regenerated to match.

## 0.1.61

- `release-check --ids` counts a lane as settled once its fix and review passed and a presuite passed for every finding in the lane; a running or failed presuite, an unnamed lane finding, or an unfinished fix or review still blocks, and the output keeps its keys (BCL-136).
- Restored the two legacy viewer command tests (BCL-138).
- Skill: principles.md (skill-refine base plus bcl lines), read only when editing the skill, replacing the duplicate references/principles.md (its debugging and test rules now sit in plan-fix.md); Introspect skill edits name the principles they were checked against.

## 0.1.60

- A new round can be planned while carried lanes have counted failures: their requested pending or deferred status is kept and only their failure and review history is carried; dropping such a lane is still refused (BCL-143).

## 0.1.59

- Plan writes accept every review state that review jobs record (running, blocked, changes_requested), so a lane whose review asked for changes can be deferred or carried and new lanes can be added; install still needs a passed review and unknown states are still refused (BCL-135).

## 0.1.58

- Deleted unused commands: `bcl sync-main` (never run, BCL-123) and `bcl merge` (BCL-126); the README no longer lists them and a reference test rejects either name in the docs. Legacy viewer-record handling stays (BCL-124 deferred: removing it would orphan live viewers without an instance id).
- Quieter, faster tests: five review-verdict CLI tests are one table-driven test (BCL-128), and tracker snapshot commits run quietly, so suite output drops from about 290 to 59 lines while git errors still reach stderr (BCL-129).

## 0.1.57

- Skill release checks: before a release, include or defer in-flight lane fixes; after shipping, re-sort open failures so stale tool-fault blocks do not linger. A failed review or check is classified as a tool or code fault before it is counted. The old model-escalation ladder stays gone; quota-out and cut-off notes sit with the classify-before-count rule, and the review guide restores the quota-out fallback order (Codex, then free OpenCode, then ask the owner; BCL-86).
- `bcl release-check` lists in-flight lanes and refuses a clear ship while any remain. `bcl resort-failures` lists counted failures that current rules treat as tool faults, and `--apply --reason` uncounts them. Incomplete (cut-off) reviews are recorded as tool faults and are not counted; a reply whose first line is `VERDICT: CHANGES` but lacks a Must-fix section still counts as a code failure, so a malformed reviewer cannot loop a lane forever; three tool faults in a row block the lane until a reasoned unblock. Re-sorting uses the tool-recorded fault kind, never reason text; legacy incomplete-review rows are listed as ambiguous and uncounted only when named with `--tool-fault`, and `release-check` on an unadopted tracker exits 2. A reviewer that exits nonzero without a declared CHANGES verdict is a tool fault; plan-review cut-offs count toward the block, which needs three consecutive tool-fault jobs; a tool fault never re-blocks a lane an owner unblocked.

## 0.1.56

- Lane retry admission, plan-review receipts, and repeat-failure blocking now share deduplicated lane history; same-lane plan edits preserve it, and restore-main checks cover plan, group, and finding writes.

## 0.1.55

- A plan review's CHANGES keeps the lane's fix waiting for a passed plan review and is no longer counted toward the two-failure block (0.1.54 blocked lanes whose plan was only being refined).

## 0.1.54

- `bcl unblock` restores blocked lanes and lets the owner exclude tool-fault attempts from failure counts.

## 0.1.53

- Review replies with the Must-fix value on the heading line (`Must-fix: none`, `**Must-fix:**`) are read correctly; a section ends at the next heading or `Label:` line. 0.1.52 recorded such a PASS as incomplete.

## 0.1.52

- `bcl job` owns every lane step: `--phase plan_review|fix|review|presuite` runs the real command as its child, and the tracker refuses out-of-order steps (fix needs a plan; review needs a finished fix; presuite needs a passed or skipped review; a new fix voids earlier passes) (BCL-101, BCL-102).
- Strict review verdict: only a reply whose first line is `VERDICT: PASS` or `VERDICT: CHANGES` with a Must-fix section counts; cut-off or quoted verdicts are recorded as incomplete and fail (BCL-104).
- Changes requested sends the lane back to fixing instead of showing "Fix failed"; the page shows plan review and its model, review passed, and interrupted only for a dead job (BCL-102).
- Failure counter: each failed review or check is counted once per lane; the next fix needs a passed plan review, and a second failure blocks the lane with its reason. Replaces 0.1.51's `--failing-test`/`--evidence` retry flags (BCL-105).
- Every gate override (`--force` on batch set-stage, rollover, merged, machine load) needs a one-line `--reason` before anything is written (BCL-107).
- `bcl install` refuses a lane whose verify script is missing; verify commands share one validator and are refused before any reservation (BCL-96).
- `bcl cleanup --run-id ID --outcome ...` records teardown apart from verdicts; Introspect `fixed inline` items need a proof (BCL-97, BCL-106).
- `bcl archive-history` moves earlier cycles' run and Introspect history into the archive (BCL-108, partial: unstamped legacy rows stay).
- Docs drop rules the tool now enforces; review docs say version and changelog belong to integration (BCL-103).

## 0.1.51

- A finding marked as a regression against main must sit in a lane that restores main first (`restores_main`); a redesign is its own finding (BCL-95).
- After a failed Verify, `bcl job --phase fix` needs `--failing-test` (already written in the lane) and `--evidence` (an existing record) before a retry (BCL-98).
- Protected rounds: at most 4 open lanes per round; `bcl job` and `bcl verify` check the machine load (`BCL_MAX_LOAD`, `--force` overrides); `bcl stop-verify --reason` stops a run and keeps verified fixes counted (BCL-99).
- Rewriting a plan keeps a gated lane's identity, findings and retry history across rounds; legacy histories sort by recorded time and deduplicate attempts and review bindings. Two counted failures require `bcl unblock --reason`, which records covered attempt IDs so a later same-second failure stays blocked; ambiguous failures also need a fresh passed plan review (BCL-95, BCL-98, BCL-99).

## 0.1.50

- bcl merged --force --reason "why" records an already merged PR when the merge gate reads short (for example a stopped run zeroed it); the one-line reason is kept with the forced gate overrides (BCL-92).
- bcl report --force now reaches the gate and overrides an unmet report gate, recording the override (BCL-93).
- After a failed shared check, bcl verify --shared --reason "why" reruns it once per failure and keeps the failed attempt; a shared or lane verify command that is a missing or non-executable script is refused before anything is recorded, and bcl install refuses such a lane script (BCL-91).

## 0.1.49

- bcl correct-round --round N --reason "why" moves a wrong round counter forward and keeps the correction in the list history; no hand edits (BCL-88).
- bcl install and bcl verify take --model; while a lane installs or verifies, the model column shows that model, or No model (scripted check) (BCL-89).
- bcl verify --reason "why" reruns the check of a failed lane once per round. The earlier failure and the reason are kept, and a refused rerun spends nothing (BCL-90).

## 0.1.48

- The Stale badge follows the latest recorded activity and the earliest running job heartbeat, so a fresh update clears it and an expired heartbeat still shows it; a lane waiting for quota shows Waiting for quota until the reset time instead of Stale (BCL-83, BCL-86).
- A new round plan after Introspect advances the round once every lane is closed, including failed lanes, and bcl verify marks its lanes as Verifying while it runs (BCL-84).
- The skill adds a repeat-failure ladder and a quota-out fallback for fixes and reviews (BCL-85, BCL-86).
- bcl job --model records who runs a job; the lane model column shows the current job's model, then the reviewer while in review, then the fix model (BCL-87).

## 0.1.47

- Tests that failed at random on a busy machine no longer start real viewers they do not need, wait for the viewer to answer before checking it, and prove each rejection with a real answer (BCL-82).

## 0.1.46

- Restarting a lane inside a round, for example after an early Introspect, keeps the same round number and adds no round history; the round only moves on when new work is planned after a finished round (BCL-81).

## 0.1.45

- The page header shows only the worktree name; the full path appears under Details. Rollover stores the name but still registers the exact path it was given, so two worktrees with the same name stay apart (BCL-75).
- The gate step turns green only when enough fixes are verified. The report exception for a list with nothing open is now a separate note on the page and a separate field in bcl status; bcl report and the documented gate count keep that exception (BCL-76).
- The workflow bar marks the stage the active lanes are in (the earliest one any lane is still in), so a round whose lanes are all in review shows Review; bcl status reports the same stage (BCL-80).

## 0.1.44

- Verification completion checks only the findings the run started with; findings added later read Not checked this install and never reopen a finished run. Dead unfinished fix, review and presuite jobs read Interrupted, resume needed, on the page and in bcl status; plan updates keep the lane phase (BCL-67).
- A legacy blocked row with no named blocker reads Not checked; rows that name a blocker still read Blocked (BCL-66).
- Skill description shortened to the 200 character limit (BCL-73); the skill shape test finds the installed skill-refine tool, with an environment override (BCL-74).

## 0.1.43

- scripts/check.py names the failing unittest IDs and the last 20 output lines of a failed test file; timing-sensitive verifier, lock and viewer tests no longer race under parallel load (BCL-64).
- bcl verify --shared runs repo-wide checks once per verification run; lane verify is refused after a failed shared check and is unchanged when none is recorded (BCL-65).
- Verification reasons, titles, summaries, impact and done-when must be plain words; test names, flags, field names, paths and hashes go to details, which the page shows only under Details. Legacy raw text moves under Details, the footer path is hidden in Details, and rows recorded before a fix existed read Not checked (BCL-66).

## 0.1.42

- bcl job --phase review --result FILE records passed only for a fresh first VERDICT: PASS line; CHANGES, a missing, stale or unreadable verdict records failed (BCL-57).
- Viewer leak guard runs per test module, so a leaking file fails alone and under scripts/check.py (BCL-58).
- Rollover sets the new list home from --worktree and clears the old plan; bcl status restarts a viewer whose report path moved (BCL-59).
- Stale shows only for overdue active lanes, never while idle (BCL-60).
- The header summarizes archived and parked items in words and shows the viewer version from its record (BCL-61).
- Carried findings show Not checked on a new list; a blocked check must name its external blocker (BCL-62).
- bcl merged stops that list viewer by its verified recorded pid; bcl stop-viewer does the same for one list (BCL-63).

## 0.1.41

- Viewer-identity tests stop every viewer they start, and a suite-wide guard fails the run when any test leaves a viewer under its temp root (BCL-53, BCL-56).
- A failed lane Verify keeps its findings in progress with an inconclusive check, and a fix job can restart the failed lane after Introspect; the plan_fix check runs before the command starts (BCL-55).

## 0.1.40

- bcl job retries snapshot conflicts and keeps the child running when a heartbeat write fails; a passed fix shows Review, not Planned (BCL-50).
- The workflow strip keeps one row with the Review step and shows its Pre-push suite sublabel as separate text (BCL-51).
- test_bcl.py pins the temp home and no longer hardcodes process ids, so it passes under the full repo check (BCL-52).
- The viewer restarts when the installed scripts change even if the version is the same (BCL-53).
- bcl review starts with only the implementer session and a passed fix; install still requires the reviewer session or a one-file skip (BCL-54).

## 0.1.39

- Archive merged verified findings at rollover (and migrate an existing list) without changing the gate count; verification runs skip archived items.
- Record Introspect in introspect history instead of WF findings; migrate legacy WF Introspect records with their provenance.
- Park hardware-blocked findings in a parked file with what they need; parked items do not count and are not carried onto new lists.
- Hold rollover until the merge-previous-PR threshold is also met; report keeps its own gate; references name the gate fields instead of numbers.
- Let small independent docs or chart items share a round.
- Draw chart transitions as SVG paths with arrowheads and edge labels, verdict badges in both views, no markdown or overlapping labels.
- Add a Review stage (work-done review or one-file skip, then the pre-push suite) between Plan & fix and Install, read from the definition everywhere.
- Add bcl job: records a lane job, heartbeats while it runs and writes the lane result on exit, so the page is not Stale while work is live and Installing appears only after install starts.
- Stop test-owned viewers, resolve bin/bcl only inside the plugin, restart a viewer serving another worktree, and snapshot-commit only on stage change or rollover.

## 0.1.38

- Redesign the skill as an always-loaded rule set with a one-row-per-trigger reference router and step-local commands.
- Generate a real workflow statechart with Current/After views and Elon verdict badges.
- Add deterministic routing evals and read gate thresholds from workflow definition fields, including the separate merge-previous-PR threshold.

## 0.1.37

- Allow max Codex effort on current plan groups while keeping the about-4-issues size cap.
- Migrate a verified legacy viewer without instance identity onto a new port without shutdown; fail closed when a running viewer cannot be identified, and do not start a replacement.

## 0.1.36

- Windows-safe non-destructive viewer liveness probe in live_state, with Unix behaviour preserved.
- Named tests that Origin CI keeps running on draft pull requests and that plan-fix keeps the one-review-round policy.

## 0.1.35

- Draft Introspect sections from tracker-recorded work for review and editing before save; reject draft paths that alias the input or live tracker, including hard links and the in-repo snapshot, and refresh the skill statechart shape check to match the current skill text.

## 0.1.34

- Show one Verification-by-version row per version from the latest check with Checked, Expected, Observed, and Verdict because; reject empty reason parts, merge duplicate outcome records at write time, keep distinct checks distinct, and put earlier checks plus hashes, paths, timings, and the receipt under Details.

## 0.1.33

- Limit `bcl sync-main` stashing to leftover hook/check dirt, preserve unrelated work, and catch recreated hook dirt at previously stashed paths.
- Add `bcl install-local` for installing clean plugin copies into the `~/.agents`, Cursor, and Codex caches with old-copy cleanup and tree-hash checks; install only the skill subtree at the skill destination.

## 0.1.32

- Flag or split plan groups that are too large or set to Luna max; determine exemptions by status, not phase.
- Add `bcl sync-main` to merge main, resolve deleted skill references, re-render HTML, and stash hook/check dirt including changes created after the merge; refuse when `docs/triage/` is dirty.

## 0.1.31

- Use the lane outcome field for the visible issue status.
- Reload `render.py` when its contents change in a running viewer.

## 0.1.30

- Advance the plan round on `set-plan` after Introspect, even when the new plan still names the current round.
- Keep a finding's outcome separate from its lane plan state in the renderer.
- Require a tracked HTML report for every indexed triage tracker.
- Emit `data-definition-hash` on the generated skill statechart.

## 0.1.29

- Fix statechart initialization and assign each reference its specific load trigger.

## 0.1.28

- Keep the skill trigger map and workflow statechart current, and expose the numbered critical path and stage checks to skill-refine.

## 0.1.27

- Keep failed and blocked lanes from completing the Install workflow tick; report denied viewer PID probes during Plan without a traceback.
- Generate and shape-check a skill loading statechart with current and trigger-loaded views.

## 0.1.26

- Require every current group's stored verification command in Introspect coverage after Verify.

## 0.1.25

- Require a recorded passing review before install, except for one-file groups, and keep Install progress pending until lanes actually pass review and complete installation.
- Validate Introspect coverage against the current plan groups and reached stages; route stage checks through the workflow definition.

## 0.1.24

- Route each group's fix and review through the configured coding CLI; require implementer and reviewer session records before install, except review may be skipped for a marked one-file group.
- Require ordered, complete Introspect coverage of every performed step and expose tested session, coverage, and gate-count checks as scripts.
- Generate the skill loop and workflow strip from one workflow definition; show lane progress and merge state from tracker state.

## 0.1.23

- Require this round's Introspect, tagged with cycle and round, before returning to Plan & fix or entering Report & roll over after Install. An earlier round's record is not enough.
- Skill wording matches the page: run Introspect after every round's Verify. Drop the full-cycle definition and the skip for small follow-up cycles.
- After Install, leftover issue checks show as checks pending rather than an unqualified blocked lane. A completed check pass clears that blocker.
- Require Verify before recording Introspect, guard new-round `set-plan` returns while allowing current-round plan edits without rewinding the workflow stage, and preserve unrelated blocked lanes after checks pass.

## 0.1.22

- State the delivery, status and measurement outcomes used to judge the workflow.

## 0.1.21

- Reject concurrent verification starts for the same tracker while allowing verifier tracker writes.

## 0.1.20

- Reserve managed tracker writes through final verification prerequisite checks and command launch. Duplicate concurrent starts remain a tracked limitation.

## 0.1.19

- Reject stale verification updates, preserve failures and serialize cooperating tracker writes and snapshots. Writes and snapshots require `fcntl`; Windows support remains pending.
- Show four lane phases, distinguish issue and verification status, and explain uncertain verification dates and gate exclusions.
- Reject dependency cycles and attempts to start a lane before its prerequisites are verified. Verification must use the reviewed command recorded in the plan, and rejects common placeholder commands.
- Explain lane dots, avoid highlighting planned lanes as active, identify missing viewer version, and keep finding edits from refreshing the workflow activity clock.
- Status reads the live tracker without starting a viewer; concurrent browser connections no longer block the live report.
- Verification requires a known build and revision, and the timeline retains each recheck on the same build.
- The rollover count excludes introspection records; real page and process fixes still count. The redundant lane-status grid is removed.
- The skill handles feedback during every stage and links each step to its on-demand reference.
- Snapshot and viewer startup failures now report an error and preserve recovery information; the viewer is checked before success is reported.
- Viewer restarts verify the process, instance, and tracker identity before signalling; unverified legacy viewers require a safe manual stop.
- Recover a prior PR's committed page with `scripts/previous_report.py` for comparison.
- Issue pages show the finding's outcome separately from the last recorded plan state, so a parked failing issue still reads as failing.
- An issue's recorded build is visible alongside its verification history, with a clear message when no verification result is recorded.
- The duplicate lane-status list is collapsed, lane details include the saved verification command, and the narrow workflow no longer overlays its loop label on the steps.

## 0.1.18

- `bcl merged` records the merge commit and time, moves the workflow to Merged / Done, and retargets stacked open PRs to `main` when provider CLI access is available; otherwise it records and prints a TODO.
- `bcl rollover` writes a separate live list without changing the old list or viewer, resets carried `in_progress` findings to `untested`, and defers the new viewer until `bcl start` begins Collect.
- Viewer port selection reuses 53366 when free and unreserved (or already owned by the list); finding writes resolve captures from the report directory and can save status updates when a capture is missing.
- Plan groups are lanes (fix → review → install → verify): a group enters Install when its review passes, one review round per group with leftover nits logged as new issues, and groups that finish close together share a serialized build. Live verify uses the `verify.command` stored at Plan. The plan row shows each group's phase; the top timeline highlights the furthest phase any lane is in.
- An unmet Fixes gate no longer uses current-step emphasis; only the current stage (and a met gate) get that marker.
- A pending group's leftover verify state does not advance its plan row or the top timeline; the timeline only moves with a lane that has actually entered Install or Verify.
- A round runs only independent groups: dependents are marked deferred (not planned or failed) and moved to the next round, with a default cap of 3–4 parallel groups.

## 0.1.17

- Store adopted trackers outside git, snapshot stage changes only in the home worktree, and add a non-merging freshness guard.
- Start and restart a per-list live viewer from `bcl`; show viewer metadata in its live page footer.
- Replace the plan display with compact, responsive group rows.
- Count every `verified_fixed` finding toward the 15-fix gate, including WF- Introspect records and page-tool prefixes; only `tracking.rollover.excluded_ids` are omitted. A count at or above the threshold is always met.
- Put the linked PR, worktree, and installed agent-plugin chips in a compact top-right header block; hide non-collection plugins and drop the full-width tracking cards.
- Collapse the round plan (summary, group rows, Once-per-round tail) under the workflow timeline in a native `<details>` that stays closed by default and remembers open/closed in `localStorage` across live reloads.
- `bcl verify` and finding-status writes update each plan group's verify state to verified, failed, or partial with counts. Introspect closes the current plan.
- `bcl introspect --sections` requires four headings (delete, simplify, optimize, automate), always creates one `verified_fixed` WF- task, and links code follow-ups as separate non-WF issues.
- Compact `SKILL.md` to a per-step command table; workflow detail lives in per-step references plus `tracker.md` and `viewer.md`.

# Changelog: batched-change-list

## 0.1.16

- `bcl fix`, `install`, and `verify` update and render the stage before running an optional command; Codex handoffs now require the page update at the start of each stage.
- Added recorded execution plans with deterministic parallel group rows and current-cycle Install / Install-before-Verify guards.
- Added the `bcl` stage command and idempotent repository `bcl install-hooks` backstop that chains existing hooks and checks rendered triage freshness.

## 0.1.15

- Added a configurable 15-fix rollover gate and round counter to the workflow strip, with a return loop to Plan & fix; rollover advances the cycle and starts the next list at Collect.
- The manager blocks report rollover before the gate unless `--force` is supplied, and records forced overrides.

## 0.1.14

- The live viewer fingerprints tracker and inventory inputs instead of rendered timestamps, so HEAD polls stay stable while those inputs are unchanged. Reload only after the fingerprint changes and preserve the selected issue and view position.

## 0.1.13

- Installed plugin versions are discovered from package manifests at live render time; stored versions remain labeled `As recorded` only when discovery cannot find that plugin.
- Workflow timestamps render in IST with a current render-time `Now` value; `render.py` accepts deterministic `--now` and opt-in `--live` inputs, and the data-backed viewer refreshes both on every request. Finding writes advance `Last reported` without changing the workflow stage.
- `plan_fix`, `install`, and `verify` require a logged finding in progress; `set-activity` marks its listed findings in progress before checking the gate.

## 0.1.12

- Issue page: "Verification by version" always shows in the main card, below Done when and above the collapsed Evidence section, never inside Evidence.
- Each version is a clean timeline row: version chip, coloured status chip (Fixed / Failing / Blocked / Inconclusive), one-line summary (click to expand), and a muted line with the install time in IST and the build.
- Suggested fix moves into Evidence as "Suggested fix · where to look" (agent-facing); the main card keeps What's wrong, Why it matters, Done when and Verification by version. The issue article carries `data-finding-id` and `data-status` for agents.
- Done when no longer falls back to log-like verification text; that text stays in the version timeline and Evidence. "Issues found" uses the same section heading style; the install-check badge no longer stretches full width.
- Repo check (`scripts/check.py`): the current `docs/triage/pr-N.html` must be byte-identical to a fresh `render.py` output of its tracker, so pages cannot be hand-edited.

## 0.1.11

- `introspect` adds its `WF-` task to an open verification run as pending, like `add`, so rendering no longer rejects it mid-run.
- Version bump after merging with 0.1.10 (readable issue detail); no other behavior change.

## 0.1.10

- Add plain-language finding summaries, impact and completion checks; show issue details in a readable hierarchy with one collapsed Evidence section.
- Warn when summaries are missing or look like logs; preserve detailed observations and verification evidence.

## 0.1.9

- `add` refuses `WF-` ids: the only way to create an Introspect task is the single `introspect` call, so one Introspect always means one task.

## 0.1.8

- One task per Introspect: `introspect` takes `issues` `[{issue, evidence, outcome: fixed|next_cycle}]` and creates a single `WF-` task listing them all (fixed when every issue was fixed during Introspect). Evidence is required for each issue. The task page shows them as an "Issues found" bulleted timeline (Fixed in green, Next cycle in amber), each with its evidence.
- `rollover` closes any open verification run into history, so the next list never shows a stale "Checked 0 of N".

## 0.1.7

- Introspect gate: after a full cycle (one that reached `install`), `set-stage`, `set-activity` or `rollover` to `report_rollover` fails until an `introspect` record exists. New batch action `{"action":"introspect","result":"<one line>"}`; a clean run is `"no issues"`. Small cycles that never reached install are not gated. Rollover clears the record for the next cycle.
- Introspect guidance: no evidence, no issue; small safe fixes are done during Introspect and logged as fixed `WF-` findings with `details.fixed_in`; larger ones become `WF-` findings for the next cycle.

## 0.1.6

- Add the Introspect stage between Verify and Report and roll over: the agent reviews the finished cycle, deletes, simplifies, optimizes or automates each slow, redundant or silently failing step, and records each as a `WF-` finding on the same tracker. Stage id `introspect` is accepted by `set-stage` and `set-activity` and shown in the stage bar.

## 0.1.5

- Add the `rollover` batch operation: at merge time one call excludes every verified-fixed finding, lists the rest as carried over, points the page header at the new PR and worktree, and sets the stage (it replaces five manual edits that left the header stale).
- Document the merge sequence: mark the PR ready, wait for the required CI check on the head, then merge (Origin: `--auto --expect-head` removes the wait loop), rename the worktree and restart the viewer on the new path.

## 0.1.4

- Add the Fast cycle (triage once, parallel fixes, one install and one combined live check per build) to fix-and-verify.

## 0.1.1

- Store optional merge authorization in the product repository’s agent instructions, where it survives plugin refreshes.

## 0.1.0

- First portable package: the `batched-change-list` skill with four references, `manage_findings.py`, `render.py`, `serve.py`, the HTML template, an example tracker and 32 tests.
- Portability: script commands are skill-relative (no `~/.agents/skills/...` paths), the six external principle links are replaced by bundled `references/principles.md`, and the package has no dependency on other skills.
- Merge policy moved out of the skill: this package ships no standing merge authorization. An owner records one in the product repository’s agent instructions; otherwise the skill proposes the merge and asks.
