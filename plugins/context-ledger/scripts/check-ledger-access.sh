#!/bin/bash
set -euo pipefail
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PACKAGE_ROOT=$(CDPATH= cd -- "$HERE/.." && pwd)
data=${CONTEXT_LEDGER_DATA:-$HOME/.context-ledger}
remote=0
while [ $# -gt 0 ]; do
  case "$1" in
    --data)
      if [ -z "${2:-}" ]; then
        printf '%s\n' '{"ok":false,"error":{"code":"INVALID_ARGUMENT","retryable":false,"message":"--data requires a directory"}}' >&2
        exit 1
      fi
      data=$2
      shift 2
      ;;
    --remote)
      remote=1
      shift
      ;;
    *)
      printf '%s\n' '{"ok":false,"error":{"code":"INVALID_ARGUMENT","retryable":false,"message":"unknown argument"}}' >&2
      exit 1
      ;;
  esac
done
case "$data" in
  /*) ;;
  *)
    printf '%s\n' '{"ok":false,"error":{"code":"INVALID_ARGUMENT","retryable":false,"message":"ledger data root must be absolute"}}' >&2
    exit 1
    ;;
esac
if [ -e "$data" ] && [ ! -d "$data" ]; then
  printf '%s\n' '{"ok":false,"error":{"code":"LEDGER_UNBOUND","retryable":false,"message":"ledger data root is not a directory"}}' >&2
  exit 1
fi
if [ -f "$data/binding.json" ]; then
  CL_BINDING="$data/binding.json" python3 - <<'PY'
import json
import os
import sys
from pathlib import Path

binding = Path(os.environ["CL_BINDING"])
try:
    payload = json.loads(binding.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    sys.stderr.write("binding.json is not readable JSON\n")
    sys.exit(1)
ledger = payload.get("ledger_dir") if isinstance(payload, dict) else None
if not isinstance(ledger, str) or not ledger.startswith("/"):
    sys.stderr.write("ledger_dir is not an absolute path\n")
    sys.exit(1)
db = Path(ledger) / "ledger.sqlite3"
if db.is_symlink() or not db.is_file():
    sys.stderr.write(f"ledger unreachable at {db}\n")
    sys.exit(1)
try:
    with db.open("rb") as handle:
        handle.read(1)
except OSError:
    sys.stderr.write(f"ledger unreachable at {db}\n")
    sys.exit(1)
sys.stdout.write("ok local\n")
PY
  exit 0
fi
if [ "$remote" -eq 0 ]; then
  printf '%s\n' '{"ok":false,"error":{"code":"LEDGER_UNBOUND","retryable":false,"message":"no local binding"}}' >&2
  exit 1
fi
if [ -z "${CONTEXT_LEDGER_MCP_TOKEN:-}" ]; then
  printf '%s\n' '{"ok":false,"error":{"code":"LEDGER_UNBOUND","retryable":false,"message":"--remote requires CONTEXT_LEDGER_MCP_TOKEN"}}' >&2
  exit 1
fi
if [ -z "${CONTEXT_LEDGER_MCP_URL:-}" ]; then
  printf '%s\n' '{"ok":false,"error":{"code":"LEDGER_UNBOUND","retryable":false,"message":"--remote requires an explicit CONTEXT_LEDGER_MCP_URL"}}' >&2
  exit 1
fi
python3 - <<'PY'
import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse

url = os.environ.get("CONTEXT_LEDGER_MCP_URL", "").strip()
parsed = urlparse(url)
if parsed.scheme not in {"http", "https"} or not parsed.hostname:
    sys.stderr.write('{"ok":false,"error":{"code":"INVALID_ARGUMENT","retryable":false,"message":"CONTEXT_LEDGER_MCP_URL must be an http(s) URL with a host"}}\n')
    sys.exit(1)
raw_timeout = os.environ.get("CONTEXT_LEDGER_MCP_TIMEOUT", "").strip()
if raw_timeout == "":
    timeout = 5.0
else:
    try:
        timeout = float(raw_timeout)
    except ValueError:
        sys.stderr.write('{"ok":false,"error":{"code":"INVALID_ARGUMENT","retryable":false,"message":"CONTEXT_LEDGER_MCP_TIMEOUT is not a positive number"}}\n')
        sys.exit(1)
    if timeout <= 0 or timeout != timeout or timeout == float("inf"):
        sys.stderr.write('{"ok":false,"error":{"code":"INVALID_ARGUMENT","retryable":false,"message":"CONTEXT_LEDGER_MCP_TIMEOUT is not a positive number"}}\n')
        sys.exit(1)
token = os.environ.get("CONTEXT_LEDGER_MCP_TOKEN", "")
payload = json.dumps({"jsonrpc": "2.0", "id": "health", "method": "ping"}).encode("utf-8")


def probe() -> str | None:
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            body = resp.read()
            content_type = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as exc:
        status = exc.code
        body = exc.read()
        content_type = exc.headers.get("Content-Type", "") if exc.headers else ""
        if status == 401:
            return "UNAUTHORIZED ledger at %s" % parsed.hostname
    except Exception:
        return "ledger unreachable at %s" % parsed.hostname
    if status < 200 or status >= 300 or not body.strip():
        return "ledger unreachable at %s (HTTP %s)" % (parsed.hostname, status)
    messages = []
    try:
        text = body.decode("utf-8")
        if "text/event-stream" in content_type.lower():
            for event in text.replace("\r\n", "\n").split("\n\n"):
                data_lines = []
                for line in event.splitlines():
                    if line.startswith("data:"):
                        value = line[5:]
                        if value.startswith(" "):
                            value = value[1:]
                        data_lines.append(value)
                if data_lines:
                    parsed_body = json.loads("\n".join(data_lines))
                    if isinstance(parsed_body, dict):
                        messages.append(parsed_body)
        else:
            parsed_body = json.loads(text)
            if isinstance(parsed_body, dict):
                messages.append(parsed_body)
            elif isinstance(parsed_body, list):
                messages.extend(item for item in parsed_body if isinstance(item, dict))
    except (UnicodeError, json.JSONDecodeError):
        return "ledger unreachable at %s (probe failed)" % parsed.hostname
    if any(item.get("id") == "health" and "result" in item and "error" not in item for item in messages):
        return None
    return "ledger unreachable at %s (HTTP %s probe failed)" % (parsed.hostname, status)


failure = probe()
if failure is not None:
    failure = probe()
if failure is not None:
    sys.stderr.write(failure + "\n")
    sys.exit(1)
sys.stdout.write("ok remote\n")
PY
