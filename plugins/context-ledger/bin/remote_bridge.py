#!/usr/bin/env python3
"""Stdio JSON-RPC bridge to the remote Streamable HTTP ledger.

Reads one JSON-RPC message per stdin line and POSTs it to the serve-http URL.
Never logs the bearer token. Exits 0 on stdin EOF.
"""

from __future__ import annotations

import json
import os
import ssl
import sys
import time
import urllib.error
from pathlib import Path
import urllib.request
from urllib.parse import urlparse

_BIN = Path(__file__).resolve().parent
_ROOT = _BIN.parent
# bin/context_ledger.py is a module. With the plugin root already on PYTHONPATH,
# the script directory stays first and that module hides the package.
sys.path = [p for p in sys.path if os.path.abspath(p) != str(_BIN)]
sys.path.insert(0, str(_ROOT))

from context_ledger.route import choose_path  # noqa: E402

DEFAULT_URL = "https://gurusharan-mac-codex.taild2e98e.ts.net/mcp"
TOKEN_ENV = "CONTEXT_LEDGER_MCP_TOKEN"
URL_ENV = "CONTEXT_LEDGER_MCP_URL"
TIMEOUT_ENV = "CONTEXT_LEDGER_MCP_TIMEOUT"
PASSTHROUGH = ("Mcp-Session-Id", "Mcp-Protocol-Version")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Fail the request instead of forwarding Authorization to another URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


def _stderr(code: str, message: str, *, retryable: bool) -> None:
    sys.stderr.write(
        json.dumps(
            {
                "ok": False,
                "error": {"code": code, "retryable": retryable, "message": message},
            }
        )
        + "\n"
    )
    sys.stderr.flush()


def _stdout(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _host(url: str) -> str:
    return urlparse(url).hostname or "unknown-host"


def _fail_startup(code: str, message: str) -> int:
    _stderr(code, message, retryable=False)
    return 2


def _route(message: dict) -> tuple[str, int | None]:
    params = message.get("params")
    args = params.get("arguments") if isinstance(params, dict) else None
    name = args.get("exception") if isinstance(args, dict) else None
    if not isinstance(name, str) or not name:
        return "direct", None
    try:
        return choose_path(name)
    except Exception:
        return "direct", None


def _attempt(
    tool: str, state: str, started: float, deadline_ms: int, tokens: int | None,
    path: str = "direct", reason: int | None = None,
) -> None:
    ms = int((time.monotonic() - started) * 1000)
    sys.stderr.write(
        json.dumps(
            {
                "event": "attempt",
                "tool": tool,
                "caller": "unnamed",
                "deadline_ms": deadline_ms,
                "ms": ms,
                "state": state,
                "tokens": tokens,
                "path": path,
                "reason": reason,
            }
        )
        + "\n"
    )
    sys.stderr.flush()


def _tool_name(message: dict) -> str:
    if message.get("method") == "tools/call":
        params = message.get("params")
        if isinstance(params, dict) and isinstance(params.get("name"), str):
            return params["name"]
    method = message.get("method")
    return method if isinstance(method, str) else "unknown"


def _timeout() -> float | None:
    raw = os.environ.get(TIMEOUT_ENV, "").strip()
    if raw == "":
        return 5.0
    try:
        value = float(raw)
    except ValueError:
        _fail_startup("INVALID_ARGUMENT", f"{TIMEOUT_ENV} is not a positive number")
        return None
    if value <= 0 or value != value or value == float("inf"):
        _fail_startup("INVALID_ARGUMENT", f"{TIMEOUT_ENV} is not a positive number")
        return None
    return value


def _url() -> str | None:
    raw = os.environ.get(URL_ENV)
    url = DEFAULT_URL if raw is None or raw.strip() == "" else raw.strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        _fail_startup("INVALID_ARGUMENT", f"{URL_ENV} must be an http(s) URL with a host")
        return None
    return url


def _request_id(message: dict) -> tuple[object, bool]:
    if "id" not in message or message["id"] is None:
        return None, False
    return message["id"], True


def _capture(headers, session: dict[str, str]) -> None:
    if headers is None:
        return
    for name in PASSTHROUGH:
        value = headers.get(name)
        if value:
            session[name] = value


def _parse_sse(body: bytes) -> list[dict]:
    text = body.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    messages: list[dict] = []
    for event in text.split("\n\n"):
        data_lines: list[str] = []
        for line in event.splitlines():
            if line.endswith("\r"):
                line = line[:-1]
            if line.startswith("data:"):
                value = line[5:]
                if value.startswith(" "):
                    value = value[1:]
                data_lines.append(value)
        if not data_lines:
            continue
        payload = "\n".join(data_lines).strip()
        if not payload or payload == "[DONE]":
            continue
        parsed = json.loads(payload)
        if isinstance(parsed, dict):
            messages.append(parsed)
        elif isinstance(parsed, list):
            for item in parsed:
                if not isinstance(item, dict):
                    raise json.JSONDecodeError("JSON-RPC message is not an object", payload, 0)
                messages.append(item)
        else:
            raise json.JSONDecodeError("JSON-RPC message is not an object", payload, 0)
    return messages


def _parse_json_body(body: bytes) -> list[dict]:
    parsed = json.loads(body.decode("utf-8"))
    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        messages: list[dict] = []
        for item in parsed:
            if not isinstance(item, dict):
                raise json.JSONDecodeError("JSON-RPC message is not an object", body.decode("utf-8"), 0)
            messages.append(item)
        return messages
    raise json.JSONDecodeError("JSON-RPC message is not an object", body.decode("utf-8"), 0)


def _rpc_error(req_id: object, message: str) -> None:
    _stdout(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32000, "message": message},
        }
    )


def _fail(is_request: bool, req_id: object, code: str, message: str, *, retryable: bool) -> None:
    if is_request:
        _rpc_error(req_id, message)
        return
    _stderr(code, message, retryable=retryable)


def _cause(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError):
        reason = exc.reason
        if isinstance(reason, BaseException):
            return _cause(reason)
        return "UNREACHABLE"
    if isinstance(exc, TimeoutError):
        return "TIMEOUT"
    return "UNREACHABLE"


def _post(url: str, payload: bytes, token: str, timeout: float, session: dict[str, str]):
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **session,
    }
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
    if url.lower().startswith("https://"):
        handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def _auth_message(body: bytes) -> str:
    """The server's named auth error (AUTH_MISSING / AUTH_INVALID), never an empty result."""
    try:
        err = json.loads(body.decode("utf-8")).get("error") or {}
    except (UnicodeError, json.JSONDecodeError, AttributeError):
        err = {}
    code = err.get("code") or "UNAUTHORIZED"
    msg = err.get("message") or "check CONTEXT_LEDGER_MCP_TOKEN; this is an auth failure, not an empty result"
    return f"{code}: {msg}"


def _is_find_call(message: dict) -> bool:
    if message.get("method") != "tools/call":
        return False
    params = message.get("params")
    return isinstance(params, dict) and params.get("name") == "find"


def _probe_succeeded(status: int, headers, body: bytes) -> bool:
    """A matching JSON-RPC result. HTTP 200 with an error body is not healthy."""
    if status < 200 or status >= 300 or not body.strip():
        return False
    content_type = ""
    if headers is not None:
        content_type = headers.get("Content-Type", "") or ""
    try:
        if "text/event-stream" in content_type.lower():
            messages = _parse_sse(body)
        else:
            messages = _parse_json_body(body)
    except (UnicodeError, json.JSONDecodeError):
        return False
    return any(
        item.get("id") == "health" and "result" in item and "error" not in item
        for item in messages
    )


def _probe_ledger(url: str, token: str, timeout: float, session: dict[str, str]) -> str | None:
    """One reachability probe. None means the ledger answered ping. Never falls back."""
    payload = json.dumps({"jsonrpc": "2.0", "id": "health", "method": "ping"}).encode("utf-8")
    try:
        status, headers, body = _post(url, payload, token, timeout, session)
    except Exception as exc:  # noqa: BLE001 — network failures name the URL
        return f"ledger unreachable at {url} ({_cause(exc)})"
    _capture(headers, session)
    if status == 401:
        return f"UNAUTHORIZED ledger at {url}: {_auth_message(body)}"
    if _probe_succeeded(status, headers, body):
        return None
    if 200 <= status < 300:
        return f"ledger unreachable at {url} (HTTP {status} probe failed)"
    return f"ledger unreachable at {url} (HTTP {status})"


def _ensure_ledger(
    url: str,
    token: str,
    timeout: float,
    session: dict[str, str],
    state: dict[str, bool],
) -> str | None:
    state["ok"] = False
    failure = _probe_ledger(url, token, timeout, session)
    # A timeout already used the deadline. Retry only a fast refusal.
    if failure is not None and "TIMEOUT" not in failure:
        failure = _probe_ledger(url, token, timeout, session)
    return failure


def _forward(message: dict, url: str, token: str, timeout: float, session: dict[str, str]) -> None:
    req_id, is_request = _request_id(message)
    host = _host(url)
    started = time.monotonic()
    deadline_ms = int(timeout * 1000)
    tool = _tool_name(message)

    def note(state: str, tokens: int | None) -> None:
        if message.get("method") != "tools/call":
            return
        path, reason = _route(message)
        _attempt(tool, state, started, deadline_ms, tokens, path, reason)

    try:
        status, headers, body = _post(
            url,
            json.dumps(message).encode("utf-8"),
            token,
            timeout,
            session,
        )
    except Exception as exc:  # noqa: BLE001 — network failures must become a named JSON-RPC error
        cause = _cause(exc)
        note("timeout" if cause == "TIMEOUT" else "unavailable", None)
        _fail(is_request, req_id, cause, f"{cause} {host}", retryable=True)
        return
    _capture(headers, session)
    if status == 401:
        note("error", None)
        _fail(is_request, req_id, "UNAUTHORIZED", _auth_message(body), retryable=False)
        return
    if status == 202 or not body.strip():
        note("success", 0 if body is not None else None)
        return
    if status < 200 or status >= 300:
        note("error", None)
        _fail(is_request, req_id, "HTTP_ERROR", f"HTTP {status}", retryable=status >= 500)
        return
    content_type = ""
    if headers is not None:
        content_type = headers.get("Content-Type", "") or ""
    try:
        if "text/event-stream" in content_type.lower():
            messages = _parse_sse(body)
        else:
            messages = _parse_json_body(body)
    except (UnicodeError, json.JSONDecodeError):
        note("error", None)
        _fail(is_request, req_id, "INVALID_RESPONSE", "INVALID_RESPONSE", retryable=False)
        return
    text = body.decode("utf-8", errors="replace")
    state = "empty" if '"matches":[]' in text.replace(" ", "") or '"matches": []' in text else "success"
    note(state, len(body) // 4)
    for item in messages:
        _stdout(item)


def main() -> int:
    token = os.environ.get(TOKEN_ENV, "")
    if token.strip() == "":
        return _fail_startup("TOKEN_MISSING", "CONTEXT_LEDGER_MCP_TOKEN is empty; remote bridge cannot start")
    url = _url()
    if url is None:
        return 2
    timeout = _timeout()
    if timeout is None:
        return 2
    session: dict[str, str] = {}
    health = {"ok": False}
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            _stderr("PARSE_ERROR", "stdin line is not JSON", retryable=False)
            continue
        if not isinstance(message, dict):
            _stderr("PARSE_ERROR", "stdin line is not a JSON object", retryable=False)
            continue
        if _is_find_call(message):
            started = time.monotonic()
            failure = _ensure_ledger(url, token, timeout, session, health)
            if failure is not None:
                path, reason = _route(message)
                _attempt(
                    "find",
                    "timeout" if "TIMEOUT" in failure else "unavailable",
                    started,
                    int(timeout * 1000),
                    None,
                    path,
                    reason,
                )
                req_id, is_request = _request_id(message)
                _fail(is_request, req_id, "UNAVAILABLE", failure, retryable=True)
                continue
        _forward(message, url, token, timeout, session)
    return 0


if __name__ == "__main__":
    sys.exit(main())
