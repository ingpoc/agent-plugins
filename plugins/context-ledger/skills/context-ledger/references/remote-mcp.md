# Remote Context Ledger

One server, `context-ledger`. `find`, `get`, `save`, `record`, `append_event`, and `browse`.

`serve` chooses the transport:

- `binding.json` present: local stdio (Mini agents).
- Else a token (`CONTEXT_LEDGER_MCP_TOKEN`, a real `CONTEXT_LEDGER_MCP_CLIENT_TOKEN`, or keychain service `context-ledger.mcp` account `bearer_token`): stdio bridge to `serve-http`. Default URL is `DEFAULT_URL` in `bin/remote_bridge.py`. Override with `CONTEXT_LEDGER_MCP_URL`.
- Else the process stays up. `initialize` and `tools/list` succeed. Every `tools/call` returns immediately `{"state":"unavailable","code":"LEDGER_UNAVAILABLE","retryable":false}`. No data directory is created. Fail open.

Box Grok Bots and Cursor cloud call MCP `find` on this server. The connector stays connected when the ledger is missing; it does not exit and restart. The bridge deadline defaults to 5 seconds (`CONTEXT_LEDGER_MCP_TIMEOUT`). A timeout is one attempt and is logged `timeout`. A fast refusal is retried once. Never print the token. Never start a second ledger.

`serve-http` listens on 127.0.0.1, requires `CONTEXT_LEDGER_MCP_TOKEN` (32+ characters), and answers 401 without `Authorization: Bearer`. Owner scripts: `scripts/remote/serve-http.sh` and `scripts/remote/tunnel.sh`.

Every attempt, including empty, timeout, error, and unavailable, is one JSON line on stderr: `event`, `tool`, `caller`, `deadline_ms`, `ms`, `state`, `tokens`. `tokens` is bytes/4 of a body that was returned, or null.
