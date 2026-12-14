# Remote Context Ledger

One server, `context-ledger`. `find`, `get`, `save`, `record`, `append_event`, and `browse`.

`serve` chooses the transport:

- `binding.json` present: local stdio (Mini agents).
- Else a token (`CONTEXT_LEDGER_MCP_TOKEN`, a real `CONTEXT_LEDGER_MCP_CLIENT_TOKEN`, or keychain service `context-ledger.mcp` account `bearer_token`): stdio bridge to `serve-http`. Default URL is `DEFAULT_URL` in `bin/remote_bridge.py`. Override with `CONTEXT_LEDGER_MCP_URL`.
- Else the process stays up. `initialize` and `tools/list` succeed. Every `tools/call` returns immediately `{"state":"unavailable","code":"LEDGER_UNAVAILABLE","retryable":false}`. No data directory is created. Fail open.

Box Grok Bots and Cursor cloud call MCP `find` on this server. The connector stays connected when the ledger is missing or will not open; it does not exit and restart. Probe and request share one 5 second deadline (`CONTEXT_LEDGER_MCP_TIMEOUT`). Nothing is retried. Never print the token. Never start a second ledger.

`serve-http` listens on 127.0.0.1, requires `CONTEXT_LEDGER_MCP_TOKEN` (32+ characters), and answers 401 without `Authorization: Bearer`. Owner scripts: `scripts/remote/serve-http.sh` and `scripts/remote/tunnel.sh`.

On a release, update the local client, loopback viewer, and remote listener from the same tagged package. Verify the listener version with an authenticated MCP initialization and compare its read-only card count and stats with the local tool and viewer. The binding and ledger directory must stay unchanged; a successful HTTP response alone does not prove release parity.

Every attempt line has `attempt_id`, `caller`, `ms` (probe included), `outcome`, `path`, `reason`, `spawn`, `doc_tokens`, and `eligible` (the direct-find denominator). `tokens` is bytes/4 of a returned body, or null. A helper line sets `parent_id` to the direct `attempt_id`.
