# Gate

Before merge or rollover, run `bcl --data <live-tracker.json> merge-check`. It returns the remote PR head and CI verdict, BCL gate counts and exclusions, recorded overrides, pending IDs and the next action. It reads only. The plugin version and gate rules fingerprint identify the rules used if two copies disagree. Use `bcl status` when you need lane detail. A clear preflight still requires merge authorization and an unchanged head.

`check_gate_count.py` owns the gate counts used by the preflight and can check the merge gate without contacting the forge.

The gate counts `verified_fixed` findings on **this list** except IDs in `tracking.rollover.excluded_ids` and completed `WF-` records marked `fixed_in: Introspect`. Those records only document a review. Real process and page-tool findings still count, including older unresolved `WF-` findings.

The report gate is met when the count reaches `tracking.rollover_threshold` (default `gate.default_threshold` in `scripts/workflow_definition.json`), or when no counted findings remain open. A `blocked` finding still counts as open for that exception until it is parked or resolved. Rollover requires the count to reach the higher of the rollover threshold and `gate.merge_previous_pr_threshold`; it has no no-open-findings exception. Merging the previous PR also requires `gate.merge_previous_pr_threshold` and does not inherit the no-open-findings exception.

Verified lanes still merge and roll over when one finding is blocked. That finding is carried to the next list. The merge and rollover gates are met in that case when every other counted finding is verified or closed and the verified count has reached the report threshold. Any other open finding still holds the gate. A blocked lane is not in flight, so release-check stays clear for the verified lanes.

The workflow strip shows a green check only when the verified count reaches the threshold. The report no-open-findings exception may allow `bcl report` while the strip remains not met; the exception appears as a plain note. When the verified threshold is not met, the strip shows the amber gate arc and a solid return loop to Plan & fix. After Verify, if the gate fails, return to Plan & fix and increment `tracking.round`; `tracking.cycle` advances only on PR rollover. Round history records the fixed count and end time.

`bcl report` and rollover use the report/rollover gate; `bcl merged` uses `gate.merge_previous_pr_threshold` and does not inherit the no-open-findings exception. For a PR that already merged while the count reads short, `bcl merged --force --reason "why"` records the merge and the override. See [report-rollover.md](report-rollover.md).

Each round ships its verified fixes as a patch. The merge and rollover threshold is not a reason to hold those fixes back.
