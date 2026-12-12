# Usage efficiency

After usage capture and task labels land, measure cache-hit rate and soft token budgets.

## Cache-hit rate per harness

`cache_hit_rate = cache_read_tokens / total_input_tokens`.

`total_input_tokens` is `uncached_input + cache_read + cache_write` when those official parts exist; otherwise Codex `input_tokens`. Rows without official input parts are omitted from the rate numerator and denominator.

## Per-job token budgets

Only rows with `kind`, `project`, and `backlog_id` all set and not `unknown` are budgeted. Soft defaults by kind: job 250k, coding 200k, routine 100k, review 150k, unknown 300k. A job is `over_budget` when its official total tokens exceed the kind budget.

## Read back

`bin/developer-observability usage-efficiency`, MCP `observability_usage_efficiency`, or `GET /api/usage` field `efficiency`.
