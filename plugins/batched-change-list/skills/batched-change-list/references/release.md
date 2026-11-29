# Release checks

Before pushing or installing a release, run `bcl release-check --ids ID` for each finding shipped in this version (repeat `--ids` as needed). A named lane is included only after its fix and review pass; other in-flight lanes remain listed until included or deferred/parked with a reason.

For a lane release, run presuite with `CI=1 python3 scripts/check.py --jobs 6 --changed-since <last released commit or origin/main>` and record which plugins ran in the presuite job. Merge to main and Origin CI still run the full suite, so the gate is unchanged.

After `bcl install-local`, or any install of a newly shipped tool version, run `bcl release-check`. It also lists counted failures whose tool-recorded fault kind (cut-off or incomplete review, quota-out) makes them tool faults, and `ambiguous` legacy rows whose old reason text cannot tell a cut-off from a CHANGES reply; reviewer text is never classified. The only uncount path is `bcl unblock --ids ID --reason "why" --tool-fault ATTEMPT`; name an ambiguous row only after you read its reply. Leave real code failures counted. This sort is not Introspect and not rollover: a new list still carries existing `failing` and `blocked` statuses until this check runs.

Parking several overflow lanes in one batch is checked against the final plan, so a single intermediate count cannot refuse a park that lands under the cap. A deferred or parked lane is not in flight for a release of other finished lanes. A finished fix that still needs review enters review in the next round.

Each round ships its verified fixes as a patch version. The merge and rollover threshold applies only to rollover and merging the previous PR, not to holding a finished round from shipping. `bcl hotfix --ids ID --by APPROVER --reason "why"` records a one-lane tool-bug mini-round with the approver, the reason, and the release-check output, and it replaces ad hoc release exceptions.

Use direct admission for a concrete existing-workflow defect with one owner, a
bounded scope, a reversible patch, and a focused acceptance check. If the
scope or intended outcome changes materially, use normal BCL planning. Run
`bcl --data TRACKER hotfix --hotfix-spec FILE --by OWNER --reason REASON`.
The JSON spec requires `title`, `base_head` (full PR SHA), `paths` (explicit
repository-relative files or directories), `reproduction`, `acceptance`,
`recovery`, and `authorization_ref` (a short reference to the owner's
decision for the work). The worktree and open PR must match the starting head.
Direct admission records a planned hotfix in the tracker without creating a
finding or affecting gate counts. The admission record does not grant authority
to install, merge, roll over, or override a gate.

For a direct hotfix ID, record passing candidate checks with `bcl --data TRACKER
hotfix --hotfix-id ID --hotfix-proof FILE`. The JSON contains the full candidate
`head`, `verifier`, `focused_ref`, and `suite_ref`. Supply references to actual
passing results for that commit. BCL checks ancestry, the committed patch's
scope, and worktree cleanliness outside the managed tracker and report. Only
those two generated paths are excluded from the product patch check.

Record the separate owner decision with `bcl --data TRACKER hotfix --hotfix-id
ID --hotfix-authority FILE`. The JSON contains `head`, `owner`, `decision_ref`,
and `actions` containing `merge` and `rollover`. Include `override_gate` only
when the owner explicitly authorized it. The head must match both the recorded
verification and the remote PR. A replacement verification clears the old
decision. These commands record evidence and do not execute a release.

After the authorized PR actually merges, use `bcl --data TRACKER merged
--hotfix-id ID` to record its remote merge receipt. BCL matches the merged PR
head against the verified and authorized SHA before recording anything. If it
needs a gate override, use `--force --reason DECISION_REF` with the recorded
owner decision and `override_gate` action. Repeating receipt capture for the
same merge does not create a second hotfix record.

With the successor PR and linked worktree ready, use `bcl --data TRACKER
rollover --hotfix-id ID --new-pr N --worktree NAME`. For a new registration,
BCL checks the worktree's remote PR head and that it descends from the recorded
merge. The same request returns the registered tracker on retry. A different
successor for the same merge is refused. Start Collect on the returned tracker
to publish its viewer.

On Origin, `bcl --data TRACKER hotfix --hotfix-id ID --hotfix-resume` uses the
recorded decision to merge the exact verified head with passing CI. It rechecks
Origin before trying again after an ambiguous response. It records the merge,
finds or creates the draft successor using a deterministic branch name, and
publishes the successor viewer. It records completion only after checking the
viewer against the successor tracker. Rerun the same command after a transient
failure. Head drift, failed CI, or conflicting successor lineage requires review.
