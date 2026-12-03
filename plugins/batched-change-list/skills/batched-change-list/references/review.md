# Review

Review each lane after its fix finishes with `bcl job --phase review --model NAME --result FILE -- COMMAND`. The first nonblank line must be `VERDICT: PASS` or `VERDICT: CHANGES`, and the Must-fix section must say `none` for PASS or name an item for CHANGES. Log leftover nits as new issues, not must-fix items. A passed fix already puts the lane in review, including a fix carried from the previous round.

Give the reviewer the frozen diff, exact finding IDs and acceptance checks, and existing receipts. Reuse a verdict for the same candidate and criteria. Use the longest supported wait for the existing job's completion signal. Record review delay separately from actual review and rework. The plugin version and changelog belong to integration, not to a lane-review must-fix.

When a review, fix, or check does not pass, classify the fault before it is counted. A tool fault (cut-off or incomplete verdict, quota-out, a broken check, or a runner crash) is recorded and not counted. A code fault (CHANGES, `not_fixed`, or a real test fail) is counted. After a counted failure, the next fix needs a passed plan review; a second counted failure blocks the lane (see [Plan and fix](plan-fix.md)). If a tool fault was already counted, uncount it with `bcl unblock --ids ID --reason "why" --tool-fault ATTEMPT`. Keep work that needs no model moving.

Quota-out fallback: fixes and reviews run on Codex first; if the Codex quota runs out, free OpenCode models (the latest, per the opencode-free-implementer skill) take the remaining fixes and reviews; if OpenCode is unavailable or out of quota too, stop and ask the owner. Block quota-out until the recorded `quota_wait_until` reset. Three tool faults in a row (plan reviews included) block the lane until `bcl unblock --reason`.

Run the repository's pre-push check once per lane, right before push, with `bcl job --phase presuite --ids ID [--ids ID] -- COMMAND`; lanes shipping together share one job. For agent-plugins, use `python3 scripts/prepush.py --files FILE...` on the reviewed diff (it drives `scripts/check.py`). Before that push on an open PR `N`, commit `docs/triage/pr-N-findings.json` (tracker `pull_request.url` → `/pull/N`) and `docs/triage/pr-N.html` from `render.py` with no `--live` (relative time anchors to `workflow.updated_at`), and put a `Closes:` line in the pull request body. CI requires both. When the pair is committed, CI still fails if the HTML drifts. Fix jobs run only the lane's tests. Required Origin CI tests the exact PR head and must pass before merge. Install still requires a passed pre-push check and independent review for each lane.

`check_install_sessions.py` validates the selected lane and review receipts before Install.

## Review brief

Generate the reviewer prompt from stored state with `bcl brief --ids ID`. The first review gets the stored finding text and the lane verify command. A later review gets only what changed since the last verdict: log paths and the failing excerpt, plus token counts for the full resend and for this delta. Send that delta. Do not paste the earlier logs or verdicts again.
