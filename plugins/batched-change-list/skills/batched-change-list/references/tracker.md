# Tracker operations

Every mutation must either finish its snapshot and report success or exit nonzero with a recovery action. A missing home worktree or capture leaves the live tracker and unsnapshotted marker intact; restore the missing item and retry before merge. A viewer start must confirm it serves the report; on failure, inspect the named log and retry. Do not count a failed or empty command as verification.

Viewer restarts require a matching instance, process and tracker identity. A legacy or stale viewer whose ownership cannot be verified is never signalled; inspect its state and stop it safely before retrying.

Set `SKILL_DIR` to the absolute batched-change-list skill directory. To compare a prior PR's committed page, run `python3 "$SKILL_DIR/scripts/previous_report.py" PR_NUMBER /absolute/path/to/new-report.html` from the repository. It searches available local Git refs, prints the source commit, and refuses to overwrite a file. A missing report requires fetching the relevant refs or checking the PR number. This historical snapshot is not current verification.

Adopt an in-repo tracker once with `bcl --data FINDINGS.json adopt`. The live JSON is authoritative under `$BCL_STATE_DIR/<repo>/<list-id>.json` (`~/.agents/state/batched-change-list` by default); the registry records the home worktree and JSON/HTML snapshot paths. Tests must set `BCL_STATE_DIR` to a temporary directory. The in-repo JSON and HTML are snapshots for review; they are not the live source after adopt. Ordinary stages refresh both snapshots and commit them only when the workflow stage or rollover cycle changes, in the home worktree; `bcl --data LIVE snapshot` saves pending batch changes or prints `nothing to save`. A second worktree must use the live path, or an in-repo snapshot that still matches it. Provide `tracking.pull_request.label`, `tracking.pull_request.url`, and `tracking.worktree` where applicable.

Use `plugins/batched-change-list/bin/bcl --data FINDINGS.json <stage>` for workflow stages. Commands resolve the live file. `plan --plan PLAN.json` records the current cycle and loop round. When the round counter is wrong, `bcl correct-round --round N --reason "why"` moves it forward only (never by hand), and the change is kept in `tracking.round_corrections`. `update-plan-group` accepts status, Codex, and verify updates. Install requires a nonempty current-cycle plan, and Verify requires Install to have been reached. `bcl install-hooks` adds repository pre-commit and pre-push report freshness checks.

The [Collect intake](collect.md) reads open IDs and recorded job costs without starting the viewer. Costs cover finished jobs in the current plan. Summed job seconds can overlap, and unknown token fields stay null. `get` omits large inline screenshots unless you pass `--include-evidence`. `bcl archive-history [--through-cycle N]` moves earlier verification and Introspect history into the archive.

Set `SKILL_DIR` to the absolute `batched-change-list` skill directory before running these recovery commands. Prefer `bcl` for workflow stages; use `manage_findings.py` only for audit, compact, list/get, evidence, and batch writes that `bcl` does not wrap.

```sh
python3 "$SKILL_DIR/scripts/manage_findings.py" audit /absolute/path/findings.json
python3 "$SKILL_DIR/scripts/manage_findings.py" compact /absolute/path/findings.json --render /absolute/path/change-list.html
python3 "$SKILL_DIR/scripts/manage_findings.py" list /absolute/path/findings.json
python3 "$SKILL_DIR/scripts/manage_findings.py" get /absolute/path/findings.json ISSUE-02
python3 "$SKILL_DIR/scripts/manage_findings.py" add /absolute/path/findings.json /absolute/path/new-finding.json
python3 "$SKILL_DIR/scripts/manage_findings.py" update /absolute/path/findings.json ISSUE-02 /absolute/path/patch.json
python3 "$SKILL_DIR/scripts/manage_findings.py" record-evidence /absolute/path/findings.json ISSUE-02 /absolute/path/evidence.json
python3 "$SKILL_DIR/scripts/manage_findings.py" batch /absolute/path/findings.json /absolute/path/operations.json --render /absolute/path/change-list.html
python3 "$SKILL_DIR/scripts/manage_findings.py" delete /absolute/path/findings.json ISSUE-02
python3 "$SKILL_DIR/scripts/manage_findings.py" get /absolute/path/change-list.html ISSUE-02
python3 "$SKILL_DIR/scripts/manage_findings.py" get /absolute/path/legacy-list.html ISSUE-02 --collection primary
```

Operate on the live file (or a test copy under `BCL_STATE_DIR`), not a stale in-repo snapshot.

A finding may carry `agent` with `name`, `harness`, `session`, and `since`. The loop writes it when a finding moves into plan, fix, or review, and removes it when the finding is fixed or blocked. Do not type it. A tracker without `agent` is still valid. Merged pull requests that contain a `Closes: BCL-1 / DO-2` line are applied by `bcl sync`.

`update` applies a JSON Merge Patch: nested objects merge, arrays replace, `null` removes a field, and `id` cannot change. JSON mutations validate the whole findings file before an atomic write; deleting the last finding is supported. HTML mutations replace only the selected embedded array, so use the JSON source whenever it exists and keep any separately authored summaries in sync.

While a verification run is active, add one finding and refresh the page with `manage_findings.py add DATA ENTRY.json --render PAGE.html`. Without `--render` the command changes nothing and prints that command with the tracker, entry, and page paths filled in. `bcl record` for an id that is not on the list exits non-zero, prints `finding-not-found`, and names this add step.

When adding a finding, write `summary`, `impact`, and `done_when` in plain words for a non-technical reader. Put commands, SHAs, counts, timestamps, and log quotes in `observed` or `details`. Add/update and batch warn on log-like summaries; add also warns when `summary` is missing. Add refuses an entry that shares most title, summary and recommendation words with an open finding and names the matches: append it with `--into ID` (batch `into`) or, for a different cause, pass `--new` (batch `new: true`).

`record-evidence` appends to the authoritative JSON only. Supply six nonempty string fields: `check`, `outcome`, `build`, `session`, `timestamp`, and `reference`; use `unknown` when a field is unavailable. Timestamps use ISO 8601 with a timezone. The manager retains the latest passing, failing, and blocked/inconclusive evidence, any record cited by `verification_refs`, and the only record for an outcome, dropping older unreferenced records on append. Records never change status automatically.

`finish-check` with outcome `blocked` requires a nonempty `blocker` field naming the external dependency; lack of a fix is not an external blocker.

For several changes, `batch` accepts an array of `add` (`entry`), `update` (`id`, `patch`), `delete` (`id`), or `record-evidence` (`id`, `record`) operations, plus the workflow actions `set-plan`, `update-plan-group`, `set-stage`, `set-activity`, `start-verification`, `start-check`, `finish-check`, `complete-verification`, `correct-check`, `correct-round` (`round`, `reason`), `rerun-verify` (`ids`, `reason`), `introspect`, `rollover`, `archive`, `park`, and `unpark`. `set-activity` for install or verify takes an optional `model` that the page's model column shows; without one it shows No model (scripted check). `archive` moves closed excluded findings to sibling `archive.json`, while `park` and `unpark` move blocked findings through sibling `parked.json`. Evidence timestamps must be ISO 8601 with a timezone or `unknown`. The JSON is validated and written once; `--render` renders once. Pass `--inventory /path/inventory.json` to `batch`, `compact`, or `scripts/render.py` to supply an inventory override. `scripts/render.py --live` discovers installed copies and uses the current time; `--now <ISO-8601>` injects a deterministic clock. With live discovery, stored versions are labeled `As recorded` only for plugin names no install was found for; the no-flag renderer remains deterministic. If the HTML write fails after the JSON write, rerun the renderer from the authoritative JSON.

`audit` warns about possible stale versions and duplicates; warnings are not proof. It fails on denied or oversized details, excess retained evidence, carry-over checks, archived findings, or JSON over 320 KiB. `compact` idempotently removes archived findings and process/history noise, trims details, and preserves IDs and statuses. Extend `DETAIL_DENY_PATTERNS` for new denied keys.

For BCL-202 false verification only, stop the run, then batch `{"action":"repair-false-verify-blocks","ids":["LANE-ID"],"reason":"why"}` with `--render`. IDs are lane IDs. Restores historical lane status, not current proof; requires independent blocked verify lanes, historical proof, inconclusive checks with the false record, no earlier not_fixed check in that run or dependency edges.

For the workflow timeline, use `batch --render` with `[{"action":"set-activity","stage":"plan_fix","ids":["ISSUE-01"],"now":"Inspecting the shared root cause"}]` as each phase or group step starts. This sets `tracking.workflow.stage`, marks the listed findings `in_progress`, and writes one timestamped `tracking.workflow.now` line inside Workflow and plan. For a closed finding such as `verified_fixed`, pass `"reopen":true` explicitly; otherwise the operation rejects the closed IDs without changing the tracker. Use `set-stage` with `null` when stopping or pausing. The timestamp reports when activity was recorded; it is not independent proof of work.

If stage update writes JSON but rendering fails, regenerate the same HTML from the authoritative JSON before relying on the timeline. After interruption, check the timestamp and explicitly set the resumed phase; never treat the old highlight as proof of an active agent.

`bcl merge --into ID --ids A --ids B --plan fields.json` rewrites the kept issue with the supplied title, summary, recommendation and done_when, records each absorbed issue as closed with a pointer to the kept one, updates plan groups, and refuses gated lanes. It works during an active verification run because it does not delete rows. At rollover, earlier-cycle verification and Introspect history — including leftover records that never stamped a cycle — move to the archive, so the live list keeps only the current cycle's runs and Introspect records.

`bcl link-pr --pr-url URL` records the pull request of a list started before its PR existed (`bcl merged --pr-url URL` links and merges in one step). `bcl repair-merged [--dry-run]` clears leftover `install.running` marks and an active verification run on a list already recorded as merged; it does not retarget pull requests, start or stop the viewer, or snapshot, and renders next to the live JSON.
