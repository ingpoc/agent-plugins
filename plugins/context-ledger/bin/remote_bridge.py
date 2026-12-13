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

from context_ledger.budget import CallBudget  # noqa: E402
from context_ledger.contracts import LedgerError  # noqa: E402
from context_ledger.route import claimed_reason  # noqa: E402
from context_ledger.unavailable import unavailable_body  # noqa: E402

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


def _arguments(message: dict) -> dict:
    params = message.get("params")
    args = params.get("arguments") if isinstance(params, dict) else None
    return args if isinstance(args, dict) else {}


def _caller(message: dict) -> str | None:
    actor = _arguments(message).get("actor")
    return actor if isinstance(actor, str) and actor else None


def _attempt(
    tool: str, state: str, budget: CallBudget, deadline_ms: int, tokens: int | None,
    *, caller: str | None, path: str = "direct", reason: int | None = None,
    escalate: str | None = None,
) -> None:
    sys.stderr.write(
        json.dumps(
            {
                "event": "attempt",
                "tool": tool,
                "caller": caller,
                "deadline_ms": deadline_ms,
                "ms": budget.elapsed_ms(),
                "state": state,
                "outcome": state,
                "tokens": tokens,
                "path": path,
                "reason": reason,
                "escalate": escalate,
                "spawn": 0,
                "doc_tokens": 0,
                "eligible": 1 if tool == "find" and path == "direct" else 0,
            },
            sort_keys=True,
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
    if timeout <= 0:
        raise TimeoutError("TIMEOUT")
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def _auth_code(body: bytes) -> str:
    try:
        code = json.loads(body.decode("utf-8")).get("error", {}).get("code")
    except (UnicodeError, json.JSONDecodeError, AttributeError):
        code = None
    if code in {"AUTH_MISSING", "AUTH_INVALID"}:
        return code
    return "UNAUTHORIZED"


def _confirmed(message: dict, escalate: str | None) -> tuple[str, int | None]:
    """Helper only when the response's escalate is the reason this call cited."""
    try:
        claimed = claimed_reason(_arguments(message))
    except LedgerError:
        return "direct", None
    if not claimed or claimed != escalate:
        return "direct", None
    from context_ledger.route import known_reason

    return "helper", known_reason(claimed)


def _unavailable_result(is_request: bool, req_id: object) -> None:
    if not is_request:
        _stderr("LEDGER_UNAVAILABLE", unavailable_body()["message"], retryable=False)
        return
    _stdout(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(unavailable_body())}],
                "isError": True,
            },
        }
    )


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
    budget: CallBudget,
    session: dict[str, str],
) -> str | None:
    """One probe. It spends the same deadline as the request that follows."""
    return _probe_ledger(url, token, budget.remaining(), session)


def _parsed_outcome(messages: list[dict], body: bytes) -> tuple[str, int | None, str | None]:
    """state, tokens, escalate from the JSON object. Not from a search of the raw text."""
    tokens = len(body) // 4 if body else None
    escalate = None
    state = "success"
    for item in messages:
        if "error" in item and "result" not in item:
            state = "error"
            continue
        result = item.get("result")
        if not isinstance(result, dict):
            continue
        parsed = None
        content = result.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    try:
                        parsed = json.loads(part["text"])
                    except json.JSONDecodeError:
                        state = "error"
                    break
        if parsed is None and isinstance(result.get("structuredContent"), dict):
            parsed = result["structuredContent"]
        if isinstance(parsed, dict):
            if isinstance(parsed.get("escalate"), str):
                escalate = parsed["escalate"]
            named = parsed.get("state")
            if named in {"unavailable", "timeout", "error", "empty", "success"}:
                state = named
            elif isinstance(parsed.get("matches"), list):
                state = "empty" if not parsed["matches"] else "success"
            elif parsed.get("ok") is False or result.get("isError"):
                state = "error"
        elif result.get("isError"):
            state = "error"
    return state, tokens, escalate


def _forward(message: dict, url: str, token: str, budget: CallBudget, session: dict[str, str]) -> None:
    req_id, is_request = _request_id(message)
    host = _host(url)
    deadline_ms = int(budget.seconds * 1000)
    tool = _tool_name(message)
    caller = _caller(message)

    def note(state: str, tokens: int | None, *, path: str = "direct", reason: int | None = None, escalate: str | None = None) -> None:
        if message.get("method") != "tools/call":
            return
        _attempt(tool, state, budget, deadline_ms, tokens, caller=caller, path=path, reason=reason, escalate=escalate)

    try:
        status, headers, body = _post(
            url,
            json.dumps(message).encode("utf-8"),
            token,
            budget.remaining(),
            session,
        )
    except Exception as exc:  # noqa: BLE001 — network failures must become a named JSON-RPC error
        cause = _cause(exc)
        note("timeout" if cause == "TIMEOUT" else "unavailable", None, escalate="no_local_reach" if cause != "TIMEOUT" else None)
        if cause == "TIMEOUT":
            _fail(is_request, req_id, cause, f"{cause} {host}", retryable=False)
        else:
            _unavailable_result(is_request, req_id)
        return
    _capture(headers, session)
    if status == 401:
        note("error", None)
        code = _auth_code(body)
        _fail(is_request, req_id, code, _auth_message(body), retryable=False)
        return
    if status == 202:
        note("error", None)
        _fail(is_request, req_id, "ACCEPTED", "ACCEPTED", retryable=False)
        return
    if not body.strip():
        note("error", None)
        _fail(is_request, req_id, "EMPTY", "EMPTY", retryable=False)
        return
    if status < 200 or status >= 300:
        note("error", None)
        _fail(is_request, req_id, "HTTP_ERROR", f"HTTP {status}", retryable=False)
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
    state, tokens, escalate = _parsed_outcome(messages, body)
    path, reason = _confirmed(message, escalate if state != "error" else None)
    note(state, tokens, path=path, reason=reason, escalate=escalate)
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
        budget = CallBudget(timeout)
        try:
            claimed_reason(_arguments(message))
        except LedgerError as exc:
            if message.get("method") == "tools/call":
                _attempt(
                    _tool_name(message), "error", budget, int(timeout * 1000), None,
                    caller=_caller(message),
                )
            req_id, is_request = _request_id(message)
            _fail(is_request, req_id, "INVALID_ARGUMENT", exc.message or "INVALID_ARGUMENT", retryable=False)
            continue
        if _is_find_call(message):
            failure = _ensure_ledger(url, token, budget, session)
            if failure is not None:
                timed_out = "TIMEOUT" in failure
                _attempt(
                    "find",
                    "timeout" if timed_out else "unavailable",
                    budget,
                    int(timeout * 1000),
                    None,
                    caller=_caller(message),
                    escalate=None if timed_out else "no_local_reach",
                )
                req_id, is_request = _request_id(message)
                if timed_out:
                    _fail(is_request, req_id, "TIMEOUT", failure, retryable=False)
                else:
                    _unavailable_result(is_request, req_id)
                continue
        _forward(message, url, token, budget, session)
    return 0


if __name__ == "__main__":
    sys.exit(main())
