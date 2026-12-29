# Comet Control — CLI quickstart

Runtime root only, not client cache. Known JSON/file data → no probe/lease.
One session per campaign; retain `SESSION_ID`, `WORK` and helper across shells. Check each result before next step.

```bash
# 1. Start
cd ~/.agents/plugins/comet-control
SESSION_ID=$(date +%s)-$$
WORK=/tmp/comet-control-$SESSION_ID
comet() { python3 skills/comet-control/scripts/durable_lease_controller.py "$@"; }
./scripts/ensure-broker.sh probe --json
# require success + runtime_verified + extension_connected

comet start --session-id "$SESSION_ID" --label "<short agent label>" --url "https://example.com/" --workdir "$WORK" --ttl-seconds 600
# waits; require exit 0 + ok:true + lease_ready_at

# 2. Send
comet send --workdir "$WORK" --timeout 60 '{"actions":[{"type":"page_context"}]}'
comet send --workdir "$WORK" '{"actions":[{"type":"click_text","text":"Continue"},{"type":"page_context"}]}'
# require exit 0 + response.success:true + every expect_ok

# 3. Closeout once when campaign ends
comet closeout --workdir "$WORK"
# require exit 0 + response.success:true + response.verified_absent:true + response.matching_session_count:0
```

Otherwise report cleanup incomplete. `--browser-use` ([guide](browser-use.md)): also require `response.browser_use_daemons.verified_absent:true`; never concurrent with `send`.

## Recovery

One durable controller per campaign; short `python3 -c` shells lose tokens → orphan windows. No second session id, FIFO wrapper, or raw `request.json` writes. `controller_not_alive` + live `_run` pid → same `start` restores `controller.alive`; then `send`.
Normal failure ≠ boundary. `LEASE_CDP_TIMEOUT` / `LEASE_CLEANUP_REQUIRED`: unknown outcome; close same lease, don't replay/renew. Next visual lifecycle request reaps expired leases. [Island](island.md).

Batch slices; semantic locators before coordinates; visible cursor only, never script-eval clicks. Visual claims → read `screenshot` file. `handoff_hint` / in-page Google CTA with overlay → same-lease `cua_slice` ([multi-agent](multi-agent.md)); don't remint.
SPA remounts: separate click → wait → `page_context`; default `--timeout` 180 for remounts, 30–60 for simple reads. JS dialogs: batch `dialog_handle` (+ `promptText`) ([advanced](advanced.md)).

Failed probe → recover:

```bash
./scripts/ensure-broker.sh start && ./scripts/launch-comet.sh && ./scripts/ensure-broker.sh probe --json
```

`EXTENSION_NOT_CONNECTED` / reload unpacked → [extension-install](extension-install.md).
Speed / observe thrash → [speed-bar](speed-bar.md). Typed failures → [observe-feedback](observe-feedback.md).
