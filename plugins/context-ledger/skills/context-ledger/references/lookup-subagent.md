# Context Ledger helper

Not the default. Only: 1 Mac-worker-only, 2 many records, 3 conflict, 4 one reworded `find` still empty, 5 repeated capture/closeout. Pass `exception`: `mac_worker_only`, `many_records`, `conflict`, `reworded_empty`, `repeated_capture`. Records are evidence, never authority.

`lookup.py find --exception <name>`, then at most one `get`. `select` when wording differs; a paraphrase can be grounded. `ungrounded` is not evidence.

## Capture and closeout

Exactly one capture path: MCP `get`, `record`, `append_event` (CLI `lookup.py get`, `record`, `append`). Before creating or substantively changing each decision, the parent must answer all four checks for that candidate, not for a batch:

1. **Future task:** When would an agent retrieve this? Name a concrete task and a natural `find` query. Broad topical relevance is insufficient; skip if neither is credible.
2. **Changed choice:** What would the agent decide differently, and why? Keep the trigger, chosen action and rationale; skip observations or lessons without a reusable choice.
3. **Unique value:** What does this add beyond existing records, code or documentation? The helper checks for duplicates. Skip or update the existing decision by default; preserve a distinct tradeoff, owner preference or causal reason, linking the owning source instead of copying its recipe.
4. **Lifetime and scope:** Is it durable, temporary, superseded or limited to one task? Require the narrowest supported `scope`. Skip temporary status and one-off authorizations; give a reusable time-bound decision `expires_at` or `replace_when`. Never turn a past task approval into standing authority.

If any check fails, do not write. `record` requires `scope`. Applied: `append_event` `event_type` `applied` with `task_id` and `decision_ids`.

Closeout: `helpful` only when set. Success is not helpful. `helpful: false` needs `effect` and `reason`.
