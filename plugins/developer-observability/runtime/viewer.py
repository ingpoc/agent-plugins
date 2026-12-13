"""Local loopback browser viewer for the existing observability dashboard.

One saved port per project, never the reserved Samantha port. The page is the
MCP App dashboard; tools are the same backend used by the stdio server.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

RESERVED_PORTS = {8765}
PORT_FLOOR = 8780
STATE_NAME = "viewer-ports.json"
ALLOWED_TOOLS = {
    "observability_dashboard",
    "observability_projects",
    "observability_issues",
    "observability_inbox",
    "observability_hotfix",
    "observability_inspect_issue",
    "observability_version_scopes",
    "observability_recommendation",
    "observability_decide",
    "observability_round",
    "observability_usage_efficiency",
}
ROOT = Path(__file__).resolve().parents[1]


def state_path(state_dir=None):
    base = Path(state_dir or os.environ.get("DEVOBS_VIEWER_STATE")
                or Path.home() / ".local/share/developer-observability")
    return base.expanduser() / STATE_NAME


def load_ports(path):
    try:
        data = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {}
    except ValueError:
        return {}
    ports = data.get("ports") if isinstance(data, dict) else None
    if not isinstance(ports, dict):
        return {}
    return {str(key): int(value) for key, value in ports.items()
            if isinstance(value, int) and not isinstance(value, bool)}


def save_ports(path, ports):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ports": ports}, indent=2) + "\n")


def _bind(port):
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    return sock


def allocate_port(project, requested=None, state_dir=None, opener=_bind):
    """Return a loopback port for this project, reusing a saved one when it is still free."""
    if requested is not None:
        if requested in RESERVED_PORTS:
            raise ValueError("reserved_port: the Samantha service port cannot be used")
        if requested < 1 or requested > 65535:
            raise ValueError("invalid_port")
    path = state_path(state_dir)
    ports = load_ports(path)
    key = str(project or "default")
    candidates = []
    if requested is not None:
        candidates.append(requested)
    saved = ports.get(key)
    if saved is not None and saved not in RESERVED_PORTS and saved not in candidates:
        candidates.append(saved)
    if requested is None:
        start = PORT_FLOOR
        for port in range(start, 65535):
            if port not in RESERVED_PORTS and port not in candidates:
                candidates.append(port)
            if len(candidates) > 64:
                break
    last_error = None
    for port in candidates:
        if port in RESERVED_PORTS:
            continue
        try:
            sock = opener(port)
        except OSError as error:
            last_error = error
            continue
        ports[key] = port
        save_ports(path, ports)
        return port, sock
    raise OSError(f"no_free_port: could not bind a loopback viewer port ({last_error})")


VIEWER_FLAG = "<script>window.DEVOBS_VIEWER=true;</script>"
VIEWER_MARKER = "<!--DEVOBS_VIEWER-->"


def dashboard_html():
    html = (ROOT / "ui" / "dashboard.html").read_text()
    if "window.DEVOBS_VIEWER=true" in html:
        return html
    if VIEWER_MARKER in html:
        return html.replace(VIEWER_MARKER, VIEWER_MARKER + VIEWER_FLAG, 1)
    if "<head>" in html:
        return html.replace("<head>", "<head>" + VIEWER_FLAG, 1)
    return VIEWER_FLAG + html




def usage_payload(query):
    """Official per-job and per-round token totals for the GET usage API."""
    if str(ROOT / "runtime") not in __import__("sys").path:
        __import__("sys").path.insert(0, str(ROOT / "runtime"))
    if str(ROOT / "runtime" / "backend") not in __import__("sys").path:
        __import__("sys").path.insert(0, str(ROOT / "runtime" / "backend"))
    from issue_trail import official_usage_series
    value = lambda key, default=None: query.get(key, [default])[0]
    jobs = []
    try:
        from backend.round_view import build_round
        payload = build_round(value("project", "agent-plugins"), pr=value("pr", "current"),
                              round_id=value("round"))
        jobs = list(payload.get("jobs") or [])
        if not jobs:
            for lane in payload.get("lanes") or payload.get("groups") or []:
                jobs.extend(lane.get("jobs") or [])
    except Exception:
        jobs = []
    series = official_usage_series(jobs)
    series["grok"] = {"status": "not_captured", "per_job": [], "per_round": []}
    try:
        from collector.grok_usage import database_path, read_jobs
        series["grok"] = read_jobs(database_path())
    except Exception:
        pass
    try:
        from collector.usage_efficiency import summarize
        series["efficiency"] = summarize()
    except Exception:
        series["efficiency"] = {"status": "unavailable"}
    return series


def issues_payload(query):
    """Resolve the GET API query through the same issue state model as MCP."""
    if str(ROOT / 'runtime') not in __import__('sys').path:
        __import__('sys').path.insert(0, str(ROOT / 'runtime'))
    from backend.issue_state import build_issues
    value = lambda key, default=None: query.get(key, [default])[0]
    return build_issues(value('project', 'agent-plugins'), value('pr', 'current'), value('scope', 'now'),
                        value('from'), value('to'), value('state'), round_id=value('round'), run=value('run'),
                        issue_id=value('issue'), include=value('include'))


def inbox_payload(query, *, wire: bool = False):
    """Global read-only Inbox (BCL + findings), same ranking as observability_inbox.

    When compact=1 and wire=True, returns the exact budgeted UTF-8 JSON string so the
    HTTP handler can send those bytes without re-dumping with default separators.
    """
    if str(ROOT / 'runtime') not in __import__('sys').path:
        __import__('sys').path.insert(0, str(ROOT / 'runtime'))
    from backend import unified_issues
    import server as server_module
    value = lambda key, default=None: query.get(key, [default])[0]
    project = value('project', 'all') or 'all'
    compact = str(value('compact', '0')).lower() in {'1', 'true', 'yes'}
    cursor = value('cursor')
    limit = value('limit', '40')
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 40
    collected = server_module.collected_dir(server_module.load_config())
    payload = unified_issues.build_inbox(project=project, collected_dir=collected)
    if compact:
        packed = unified_issues.compact_inbox(
            payload, limit=max(1, min(limit, 20)), cursor=cursor,
        )
        # Exact budgeted serialization — same bytes counted by compact_inbox
        raw = packed.get('json')
        if not isinstance(raw, str):
            raw = unified_issues._compact_serialize(packed['structured']).decode('utf-8')
        if len(raw.encode('utf-8')) >= 3000:
            packed = unified_issues.compact_inbox(payload, limit=3, cursor=cursor)
            raw = packed.get('json') or unified_issues._compact_serialize(packed['structured']).decode('utf-8')
        if wire:
            return raw
        return packed['structured'] if isinstance(packed.get('structured'), dict) else __import__('json').loads(raw)
    return unified_issues.paginate_inbox(
        payload, limit=max(1, min(limit, 100)), cursor=cursor,
    )


def tool_payload(name, arguments):
    if str(ROOT / 'runtime') not in __import__('sys').path:
        __import__('sys').path.insert(0, str(ROOT / 'runtime'))
    import server as module

    if name not in ALLOWED_TOOLS:
        raise ValueError("unknown_tool")
    return getattr(module, name)(**(arguments or {}))


class ViewerHandler(BaseHTTPRequestHandler):
    server_version = "devobs-viewer/0.1"

    def log_message(self, *_):
        pass

    def _send(self, content, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content if isinstance(content, bytes) else content.encode())

    def do_GET(self):
        request = urlsplit(self.path)
        path = request.path
        port = self.server.server_address[1]
        if self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            self.send_error(403)
            return
        if path == "/api/health":
            # Presence of the route is not data freshness; clients must read freshness fields.
            try:
                from importlib import metadata
                version = metadata.version("mcp")
            except Exception:
                version = "unknown"
            plugin_version = "unknown"
            try:
                plugin_version = json.loads((ROOT / "plugin.json").read_text()).get("version", "unknown")
            except Exception:
                pass
            self._send(json.dumps({
                "ok": True,
                "service": "developer-observability-viewer",
                "plugin_version": plugin_version,
                "mcp_dependency": version,
                "note": "ok means the viewer process answered; check freshness on /api/projects before treating findings as current",
            }), "application/json; charset=utf-8")
            return
        if path == "/api/projects":
            query = parse_qs(request.query, keep_blank_values=False)
            include = query.get("include_coverage", ["false"])[0].lower() in {"1", "true", "yes"}
            try:
                if str(ROOT / "runtime") not in __import__("sys").path:
                    __import__("sys").path.insert(0, str(ROOT / "runtime"))
                import server as module
                payload = module.backend().projects(include_coverage=include)
                self._send(json.dumps(payload), "application/json; charset=utf-8")
            except (ValueError, OSError) as error:
                code = str(error).split(":", 1)[0]
                status = 400 if str(code).startswith("invalid_") else 500
                self._send(json.dumps({"error": code}), "application/json; charset=utf-8", status)
            return
        if path == "/api/tasks":
            query = parse_qs(request.query, keep_blank_values=False)
            value = lambda key, default=None: query.get(key, [default])[0]
            project = value("project", "agent-plugins")
            status_filter = value("status", "all")
            cursor = value("cursor")
            try:
                limit = int(value("limit", "20"))
            except (TypeError, ValueError):
                limit = 20
            try:
                if str(ROOT / "runtime") not in __import__("sys").path:
                    __import__("sys").path.insert(0, str(ROOT / "runtime"))
                import server as module
                payload = module.backend().tasks(project, status=status_filter, cursor=cursor, limit=limit)
                self._send(json.dumps(payload), "application/json; charset=utf-8")
            except (ValueError, OSError) as error:
                code = str(error).split(":", 1)[0]
                status = 400 if str(code).startswith("invalid_") else 404
                self._send(json.dumps({"error": code}), "application/json; charset=utf-8", status)
            return
        if path == "/api/usage":
            query = parse_qs(request.query, keep_blank_values=False)
            try:
                payload = usage_payload(query)
                self._send(json.dumps(payload), "application/json; charset=utf-8")
            except (ValueError, OSError) as error:
                code = str(error).split(":", 1)[0]
                status = 400 if str(code).startswith("invalid_") else 500
                self._send(json.dumps({"error": code}), "application/json; charset=utf-8", status)
            return
        if path == "/api/inbox":
            query = parse_qs(request.query, keep_blank_values=False)
            try:
                compact = str((query.get('compact') or ['0'])[0]).lower() in {'1', 'true', 'yes'}
                if compact:
                    # Send the exact budgeted UTF-8 body — do not re-dump with default separators
                    body = inbox_payload(query, wire=True)
                    self._send(body if isinstance(body, str) else json.dumps(body, separators=(',', ':'), ensure_ascii=False),
                               "application/json; charset=utf-8")
                else:
                    payload = inbox_payload(query)
                    self._send(json.dumps(payload), "application/json; charset=utf-8")
            except (ValueError, OSError) as error:
                code = str(error).split(':', 1)[0]
                from backend.unified_issues import ERROR_ALLOWLIST
                # Exact membership only — never leak opaque/token prefixes via invalid_<token>
                if code not in ERROR_ALLOWLIST:
                    code = 'inbox_unavailable'
                status = 400 if code in {'invalid_cursor', 'invalid_project'} else 500
                self._send(json.dumps({"error": code}), "application/json; charset=utf-8", status)
            return
        if path == "/api/inbox/evidence" or (path.startswith("/api/issues/") and (parse_qs(request.query, keep_blank_values=False).get("inbox") or [""])[0] in {"1", "true"}):
            query = parse_qs(request.query, keep_blank_values=False)
            issue_id = unquote(path[len("/api/issues/"):]) if path.startswith("/api/issues/") else (query.get("issue") or [""])[0]
            try:
                if str(ROOT / "runtime") not in __import__("sys").path:
                    __import__("sys").path.insert(0, str(ROOT / "runtime"))
                from backend import unified_issues
                payload = unified_issues.inbox_evidence(issue_id, project=(query.get("project") or ["all"])[0])
                self._send(json.dumps(payload), "application/json; charset=utf-8")
            except (ValueError, OSError) as error:
                from backend.unified_issues import ERROR_ALLOWLIST
                code = str(error).split(':', 1)[0]
                if code not in ERROR_ALLOWLIST:
                    code = 'inbox_unavailable'
                status = 404 if code in {'issue_not_found', 'invalid_issue'} else 400
                self._send(json.dumps({"error": code}), "application/json; charset=utf-8", status)
            return
        if path == "/api/issues" or path.startswith("/api/issues/"):
            query = parse_qs(request.query, keep_blank_values=False)
            if path.startswith("/api/issues/"):
                # One issue with its full trail and per-job usage, same scope rules as the list.
                query["issue"] = [unquote(path[len("/api/issues/"):])]
            try:
                # Namespaced Inbox ids (project:ID or col-/sto-) route to inbox evidence
                issue_token = (query.get("issue") or [""])[0]
                if issue_token and (":" in issue_token or issue_token.startswith(("col-", "sto-", "id-"))):
                    if str(ROOT / "runtime") not in __import__("sys").path:
                        __import__("sys").path.insert(0, str(ROOT / "runtime"))
                    from backend import unified_issues
                    payload = unified_issues.inbox_evidence(
                        issue_token, project=(query.get("project") or ["all"])[0],
                    )
                    self._send(json.dumps(payload), "application/json; charset=utf-8")
                    return
                payload = issues_payload(query)
                self._send(json.dumps(payload), "application/json; charset=utf-8")
            except (ValueError, OSError) as error:
                from backend.unified_issues import ERROR_ALLOWLIST
                code = str(error).split(':', 1)[0]
                if code not in ERROR_ALLOWLIST and code not in {
                    'invalid_scope', 'invalid_state', 'invalid_time_window', 'invalid_run',
                    'invalid_issue', 'invalid_include', 'tracker_unavailable', 'unknown_project',
                }:
                    code = 'backend_unavailable'
                status = 400 if code.startswith('invalid_') and code in {
                    'invalid_scope', 'invalid_state', 'invalid_time_window', 'invalid_run',
                    'invalid_issue', 'invalid_include',
                } else 404
                self._send(json.dumps({"error": code}), "application/json; charset=utf-8", status)
            return
        if path in ("/", "/dashboard"):
            self._send(dashboard_html(), "text/html; charset=utf-8")
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        self.send_error(404)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        port = self.server.server_address[1]
        if path != "/tool" or self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            self.send_error(403)
            return
        origin = self.headers.get("Origin")
        if origin not in {None, f"http://127.0.0.1:{port}", f"http://localhost:{port}"}:
            self.send_error(403)
            return
        size = int(self.headers.get("Content-Length", "0") or 0)
        if not 0 < size <= 20000:
            self.send_error(400)
            return
        try:
            params = json.loads(self.rfile.read(size))
        except ValueError:
            self.send_error(400)
            return
        name = params.get("name")
        if name not in ALLOWED_TOOLS:
            self.send_error(403)
            return
        result = tool_payload(name, params.get("arguments") or {})
        body = json.dumps(result.model_dump(by_alias=True, exclude_none=True)).encode()
        self._send(body, "application/json")


def serve(project, port=None, state_dir=None, server_class=ThreadingHTTPServer):
    bound, sock = allocate_port(project, requested=port, state_dir=state_dir)
    sock.close()
    httpd = server_class(("127.0.0.1", bound), ViewerHandler)
    return httpd, f"http://127.0.0.1:{bound}/"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Serve the observability dashboard on a fixed loopback port")
    parser.add_argument("--project", default="agent-plugins", help="project id used to remember the port")
    parser.add_argument("--port", type=int, help="override the saved port; the reserved Samantha port is refused")
    parser.add_argument("--state-dir", help="where the per-project port map is stored")
    args = parser.parse_args(argv)
    httpd, url = serve(args.project, port=args.port, state_dir=args.state_dir)
    print(url, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
