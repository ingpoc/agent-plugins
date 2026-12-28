# Remote Context Ledger

One server, `context-ledger`. `find`, `get`, `save`, `record`, `append_event`, and `browse`.

`serve` chooses the transport:

- `binding.json` present: local stdio (Mini agents).
- Else the process stays up. `initialize` and `tools/list` succeed. Every `tools/call` returns immediately `{"ok":false,"error":{"code":"LEDGER_UNBOUND","retryable":false}}`. No data directory is created. No `binding.json` is written. Token, client-token, URL, and Keychain values do not open a bridge. Fail open.

Explicit remote use is `python bin/remote_bridge.py` with `CONTEXT_LEDGER_MCP_TOKEN`. Default URL is `DEFAULT_URL` in `bin/remote_bridge.py`. Override with `CONTEXT_LEDGER_MCP_URL`. Unbound MCP `serve` does not start that bridge.

`scripts/ledger_loop.py` remote mode is a separately configured transport: it sends a bearer token only when both `CONTEXT_LEDGER_MCP_TOKEN` and an explicit `CONTEXT_LEDGER_MCP_URL` are set. A token with no URL is not sent. That loop path is not an implicit fallback from unbound `serve`.

`scripts/check-ledger-access.sh` checks the local binding by default. Unbound, it returns `LEDGER_UNBOUND` and makes no network call, even when token or URL env vars are set. Remote probing runs only with `--remote`, `CONTEXT_LEDGER_MCP_TOKEN`, and an explicit `CONTEXT_LEDGER_MCP_URL`. It never falls back to the hardcoded default Mac endpoint.

The connector stays connected when the ledger is missing or will not open; it does not exit and restart. Probe and request share one 5 second deadline (`CONTEXT_LEDGER_MCP_TIMEOUT`) on the explicit bridge. Nothing is retried. Never print the token. Never start a second ledger.

`serve-http` listens on 127.0.0.1, requires `CONTEXT_LEDGER_MCP_TOKEN` (32+ characters), and answers 401 without `Authorization: Bearer`. Owner scripts: `scripts/remote/serve-http.sh` and `scripts/remote/tunnel.sh`.

On a release, update the local client, loopback viewer, and remote listener from the same tagged package. Verify the listener version with an authenticated MCP initialization and compare its read-only card count and stats with the local tool and viewer. The binding and ledger directory must stay unchanged; a successful HTTP response alone does not prove release parity.

Every attempt line has `attempt_id`, `caller`, `ms` (probe included), `outcome`, `path`, `reason`, `spawn`, `doc_tokens`, and `eligible` (the direct-find denominator). `tokens` is bytes/4 of a returned body, or null. A helper line sets `parent_id` to the direct `attempt_id`.
