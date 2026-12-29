"""Live tracker registry and per-list viewer lifecycle."""
import errno, hashlib, json, os, re, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request, uuid
from contextlib import contextmanager
import tracker_lock
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SCRIPTS = Path(__file__).resolve().parent
STATE = Path(os.environ.get("BCL_STATE_DIR", Path.home() / ".agents/state/batched-change-list"))
_VIEWER_PROBE_TIMEOUT = 10
_LIVE_WRITES_ALLOWED = False


def default_live_root():
    return (Path.home() / ".agents/state/batched-change-list").resolve()


def allow_live_writes():
    """Permit writes to the real state dir in this process only (the bcl entrypoint)."""
    global _LIVE_WRITES_ALLOWED
    _LIVE_WRITES_ALLOWED = True


def is_live_state_path(path=None):
    root = default_live_root()
    try:
        resolved = Path(path if path is not None else STATE).resolve()
    except OSError:
        return False
    return resolved == root or resolved.is_relative_to(root)


def guard_live_state_write(path=None):
    """Refuse test and coding-job writes to ~/.agents/state/batched-change-list."""
    if not is_live_state_path(path):
        return
    if "unittest" in sys.modules or "pytest" in sys.modules:
        raise RuntimeError(
            "refusing to write the live BCL state from a test; set BCL_STATE_DIR to a temporary directory"
        )
    if not _LIVE_WRITES_ALLOWED:
        raise RuntimeError("refusing to write the live BCL state; use the bcl command")

class ViewerPIDProbeError(Exception):
    """A PID could not be checked because the process is not accessible."""

def _windows_pid_status(pid):
    """Return whether a Windows process is live, or None if it is unverifiable."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False if ctypes.get_last_error() == 87 else None  # ERROR_INVALID_PARAMETER
    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return None
        return exit_code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)

def _pid_is_running(pid, reject_unverifiable_pid=False):
    if os.name == "nt":
        running = _windows_pid_status(pid)
        if running is None:
            if reject_unverifiable_pid:
                raise ViewerPIDProbeError("[Errno 1] Operation not permitted")
            return True
        return running
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        if reject_unverifiable_pid:
            raise ViewerPIDProbeError("[Errno 1] Operation not permitted") from None
        return True

def safe_component(value):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(value)).strip(".-") or "list"

def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()

def repo_id(path, provider="gh"):
    root = git(path, "rev-parse", "--show-toplevel")
    remotes = git(root, "remote", "-v").splitlines()
    for wanted in (("origin", "github") if provider == "origin" else ("github", "origin")):
        for line in remotes:
            name, url, *_ = line.split()
            if name == wanted:
                match = (re.search(r"/codebase/([^/]+/[^/.]+)", url) or
                         re.search(r"(?:origin\.cursor\.com[:/])([^/]+/[^/.]+)", url)) if provider == "origin" else None
                match = match or re.search(r"(?:github\.com[:/])([^/]+/[^/.]+)", url)
                if match: return match.group(1).lower()
    common = Path(git(root, "rev-parse", "--git-common-dir"))
    common = (common if common.is_absolute() else root / common).resolve()
    return "local/" + hashlib.sha256(str(common).encode()).hexdigest()[:16]

def _list_number(record):
    try:
        return int(record.get("id"))
    except (TypeError, ValueError):
        return -1


def _record_stage(record):
    live = record.get("live")
    if not isinstance(live, str):
        return None
    try:
        tracking = json.loads(Path(live).read_text()).get("tracking") or {}
    except (OSError, ValueError):
        return None
    workflow = tracking.get("workflow") if isinstance(tracking, dict) else None
    return workflow.get("stage") if isinstance(workflow, dict) else None


def newest_live(port, fallback):
    """The list this repo viewer should serve, else the file the process was started with.

    An open list beats a merged one. A rollover that has not started beats a merged
    source. Otherwise the highest numeric id on this port wins. The port itself
    never changes.
    """
    fallback = Path(fallback)
    try:
        records = registry()
    except (OSError, ValueError):
        return fallback
    on_port = []
    for record in records.values():
        if not isinstance(record, dict) or record.get("viewer_port") != port:
            continue
        live = record.get("live")
        if not isinstance(live, str) or not Path(live).is_file():
            continue
        on_port.append(record)
    if not on_port:
        return fallback
    open_rows = [record for record in on_port
                 if not record.get("rollover_pending") and _record_stage(record) != "merged"]
    pending = [record for record in on_port
               if record.get("rollover_pending") and _record_stage(record) != "merged"]
    pool = open_rows or pending or on_port
    return Path(max(pool, key=_list_number)["live"])


def list_id(doc, source):
    tracking = doc.get("tracking", {})
    url = tracking.get("pull_request", {}).get("url", "")
    match = re.search(r"/pull/(\d+)", url)
    return match.group(1) if match else str(tracking.get("list_id") or Path(source).stem)


def archive_path(live):
    return Path(live).resolve().parent / "archive.json"


def parked_path(live):
    return Path(live).resolve().parent / "parked.json"


def registry():
    path = STATE / "registry.json"
    return json.loads(path.read_text()) if path.exists() else {}

def save_registry(value):
    """Atomic whole-file write; callers go through update_registry so the read-modify-write is locked."""
    path = STATE / "registry.json"
    guard_live_state_write(path)
    STATE.mkdir(parents=True, exist_ok=True)
    handle, tmp = tempfile.mkstemp(dir=STATE, prefix=".registry.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w") as output:
            output.write(json.dumps(value, indent=2) + "\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def update_registry(mutator):
    """BCL-186: read, change and write registry.json under one exclusive lock so concurrent commands keep every change."""
    path = STATE / "registry.json"
    guard_live_state_write(path)
    STATE.mkdir(parents=True, exist_ok=True)
    with tracker_lock.exclusive_lock(tracker_lock.registry_lock_path(path)):
        records = registry()
        result = mutator(records)
        save_registry(records)
        return result

def _same_path(left, right):
    left, right = Path(left), Path(right)
    if left.resolve() == right.resolve():
        return True
    try:
        return left.exists() and right.exists() and os.path.samefile(left, right)
    except OSError:
        return False

def _guard_output(path, protected):
    for label, source in protected:
        if source and _same_path(path, source):
            raise ValueError(f"refusing to write {path}: it aliases the {label} {source}")

PORT_RANGE = (50000, 60000)
# Never hand out the Samantha MCP (8765), Samantha (8766) or devobs viewer (8780) ports.
PROTECTED_PORTS = {8765, 8766, 8780}

def _viewer_states():
    states = {}
    folder = STATE / "viewers"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        if path.name.endswith(".viewer.json"):
            continue
        try:
            value = json.loads(path.read_text())
            port = int(value.get("port") or 0)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if port:
            states[path.stem] = {"port": port, "pid": value.get("pid"),
                                 "instance": value.get("instance"), "data": value.get("data")}
    return states

def _state_is_live(state):
    try:
        pid = state.get("pid")
        if not pid or not state.get("instance") or not state.get("data"):
            return False
        expected = {"pid": int(pid), "data": state["data"], "instance": state["instance"]}
        return _pid_is_running(expected["pid"]) and _viewer_responds(int(state["port"]), expected)
    except (ValueError, TypeError, OSError, KeyError, ViewerPIDProbeError):
        return False

def _project_port(repo, records=None):
    """Return the repo's one viewer port: chosen once, then never moved or shared.

    A saved registry port wins, then the repo's own per-repo viewer state (registry
    repair). A repo with neither gets a deterministic slot from its id, skipping ports
    another repo has saved and ports in use, so each repo keeps one bookmarkable address.
    Old per-list viewer files never decide or veto the repo's port; they only steer a
    fresh pick while their viewer is still running. A clash with another repo fails."""
    records = records if records is not None else registry()
    saved = {int(record["viewer_port"]) for record in records.values()
             if record.get("repo") == repo and record.get("viewer_port")}
    if len(saved) > 1:
        raise RuntimeError(f"{repo} has more than one saved viewer port {sorted(saved)}; keep one and retry")
    if saved:
        return saved.pop()
    slug = safe_component(repo.replace("/", "--"))
    repo_slugs = {safe_component(record["repo"].replace("/", "--")) for record in records.values() if record.get("repo")}
    taken = set(PROTECTED_PORTS) | {int(record["viewer_port"]) for record in records.values()
                                    if record.get("repo") != repo and record.get("viewer_port")}
    states = _viewer_states()
    own = states.get(slug)
    if own:
        if own["port"] in taken:
            raise RuntimeError(f"{repo} viewer port {own['port']} is saved by another repo; give one of them a new port and retry")
        return own["port"]
    # Only a fresh pick avoids other repos' viewer files and old per-list viewers still running.
    reserved = set(taken)
    for stem, state in states.items():
        if stem != slug and (stem in repo_slugs or _state_is_live(state)):
            reserved.add(state["port"])
    low, high = PORT_RANGE
    span = high - low
    start = int(hashlib.sha256(repo.encode()).hexdigest()[:8], 16) % span
    for offset in range(span):
        candidate = low + (start + offset) % span
        if candidate not in reserved and _port_is_free(candidate):
            return candidate
    raise RuntimeError(f"no free viewer port for {repo} in {low}-{high - 1}")

def _save_project_port(key, port):
    def save_port(records):
        record = records.get(key)
        if record is not None and not record.get("viewer_port"):
            record["viewer_port"] = port
    update_registry(save_port)

def report_paths(record, live):
    home = Path(record["home"])
    snapshot = home / record["snapshot"]
    base = snapshot.parent if home.exists() else live.parent
    page = home / record["html"] if home.exists() else STATE / "views" / (safe_component(record["repo"] + "--" + record["id"]) + ".html")
    _guard_output(page, (("tracker", live), ("snapshot", snapshot)))
    page.parent.mkdir(parents=True, exist_ok=True)
    if not page.exists():
        import render
        try:
            page.write_text(render.render(json.loads(live.read_text()), base))
        except FileNotFoundError as error:
            missing = Path(error.filename or "")
            if not missing.is_absolute() or not missing.resolve().is_relative_to(base.resolve()):
                raise
            print(f"warning: report capture is missing ({missing.relative_to(base.resolve())}); page render skipped", file=sys.stderr)
    return page, base

def scripts_identity():
    digest = hashlib.sha256()
    for path in sorted(path for path in SCRIPTS.rglob("*") if path.suffix in (".py", ".json")):
        digest.update(path.relative_to(SCRIPTS).as_posix().encode() + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()

def evidence_base(live):
    live = Path(live).resolve()
    if not live.is_relative_to(STATE.resolve()):
        return live.parent
    for record in registry().values():
        if Path(record["live"]).resolve() == live:
            return (Path(record["home"]) / record["snapshot"]).resolve().parent
    return live.parent

def _renamed_report_path(value, old_id, new_id, fallback):
    path = Path(value)
    name = re.sub(rf"(?<!\d){re.escape(str(old_id))}(?!\d)", str(new_id), path.name, count=1)
    if name == path.name:
        name = fallback
    return str(path.with_name(name))

def rollover_home(record, worktree):
    old_home = Path(record["home"])
    try:
        entries = git(old_home, "worktree", "list", "--porcelain").split("\n\n")
    except (OSError, subprocess.CalledProcessError):
        entries = []
    return next((Path(lines[0][9:]) for entry in entries if (lines := entry.splitlines())
                 and lines[0].startswith("worktree ")
                 and (Path(lines[0][9:]).name == str(worktree)
                      or f"branch refs/heads/{worktree}" in lines)), old_home.parent / worktree)


def register_rollover(record, live, document, worktree):
    new_id = list_id(document, live)
    new_key = f"{record['repo']}/{new_id}"
    records = registry()
    if new_key in records:
        raise ValueError(f"new list is already adopted: {new_key}")
    old_id = record["id"]
    target = STATE.resolve() / safe_component(record["repo"].replace("/", "--")) / f"{safe_component(new_id)}.json"
    guard_live_state_write(target)
    snapshot = _renamed_report_path(record["snapshot"], old_id, new_id, f"pr-{new_id}-findings.json")
    html = _renamed_report_path(record["html"], old_id, new_id, f"pr-{new_id}.html")
    if target.exists():
        raise ValueError(f"new live list already exists: {target}")
    home = rollover_home(record, worktree)
    for artifact in (home / snapshot, home / html):
        if artifact.exists():
            raise ValueError(f"new list report already exists: {artifact}")
    new_record = {**record, "id": new_id, "live": str(target), "snapshot": snapshot,
                  "html": html, "rollover_pending": True}
    new_record["home"] = str(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with target.open("xb") as output:
            created = True
            output.write((json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        def add_record(current):
            if new_key in current:
                raise ValueError(f"new list is already adopted: {new_key}")
            current[new_key] = new_record
        update_registry(add_record)
    except BaseException:
        if created:
            target.unlink(missing_ok=True)
        raise
    return new_key, new_record, target

def _port_is_free(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                return False
            raise
    return True

def _port_accepts(port):
    """True when a process is still accepting connections on the saved port."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False

def _wait_for_port(port):
    deadline = time.monotonic() + 2
    while _port_accepts(port) or not _port_is_free(port):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True

def locate(path, adopt=False, render_path=None):
    path = Path(path).resolve()
    records = registry()
    if path.is_relative_to(STATE.resolve()):
        for key, record in records.items():
            if Path(record["live"]).resolve() == path: return key, record, path
    if not adopt:
        # An adopted in-repo snapshot path is already keyed in the registry.
        # Re-running git rev-parse and remote -v on every CLI call was repeated
        # subprocess work for a lookup the registry already answered.
        for key, record in records.items():
            home = record.get("home") if isinstance(record, dict) else None
            snapshot = record.get("snapshot") if isinstance(record, dict) else None
            live = record.get("live") if isinstance(record, dict) else None
            if not (isinstance(home, str) and isinstance(snapshot, str) and isinstance(live, str)):
                continue
            try:
                if (Path(home) / snapshot).resolve() == path:
                    return key, record, Path(live).resolve()
            except OSError:
                continue
    try:
        raw = path.read_text()
    except FileNotFoundError:
        raise ValueError(
            "tracker file not found; copy skills/batched-change-list/examples/findings.json "
            "into the product repo, then run bcl --data <tracker.json> adopt"
        ) from None
    doc = json.loads(raw)
    repo = repo_id(path.parent); ident = list_id(doc, path)
    key = f"{repo}/{ident}"
    records = registry()
    if adopt:
        live = STATE.resolve() / safe_component(repo.replace("/", "--")) / f"{safe_component(ident)}.json"
        guard_live_state_write(live)
        if live.exists() or _same_path(path, live):
            raise ValueError(f"adoption destination already exists: {live}")
        live.parent.mkdir(parents=True, exist_ok=True)
        root = Path(git(path.parent, "rev-parse", "--show-toplevel")).resolve()
        html_path = Path(render_path).resolve() if render_path else path.with_suffix(".html")
        snapshot = root / path.relative_to(root)
        _guard_output(html_path, (("tracker", path), ("snapshot", snapshot)))
        with live.open("xb") as output:
            output.write(path.read_bytes())
        def adopt_record(current):
            current[key] = {"live": str(live), "snapshot": str(path.relative_to(root)),
                            "html": str(html_path.relative_to(root)), "home": str(root), "repo": repo, "id": ident,
                            "viewer_port": _project_port(repo, current)}
        try:
            update_registry(adopt_record)
        except BaseException:
            live.unlink(missing_ok=True)
            raise
        records = registry()
    record = records.get(key)
    if not record: return key, None, None
    return key, record, Path(record["live"]).resolve()

def _viewer_state_path(key, record):
    project = record.get("repo")
    return STATE / "viewers" / (safe_component(project.replace("/", "--") if project else key.replace("/", "--")) + ".json")

@contextmanager
def _viewer_state_lock(state, timeout=None):
    if timeout is None:
        timeout = _VIEWER_PROBE_TIMEOUT * 2
    lock_path = Path(state).with_suffix(".lock")
    deadline = time.monotonic() + timeout
    while True:
        try:
            with tracker_lock.exclusive_lock(lock_path, blocking=False):
                yield
                return
        except tracker_lock.LockBusyError:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"timed out waiting for viewer state lock: {lock_path}")
            time.sleep(min(0.05, max(0, deadline - time.monotonic())))

def _health_payload(port):
    """Identity from a viewer already bound to `port`, or None when it is not ours."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/__bcl_health", timeout=0.4) as response:
            if response.status != 200:
                return None
            payload = json.load(response)
    except (OSError, urllib.error.URLError, ValueError, TimeoutError):
        return None
    if not isinstance(payload, dict):
        return None
    pid, path, instance = payload.get("pid"), payload.get("path"), payload.get("instance")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    if not isinstance(path, str) or not path.strip() or not isinstance(instance, str) or not instance.strip():
        return None
    return {"pid": pid, "path": path, "instance": instance}

def _paths_match(left, right):
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return False

def _viewer_belongs_to_repo(project, data_path, live):
    if _paths_match(data_path, live):
        return True
    if not isinstance(project, str) or not project:
        return False
    for item in registry().values():
        if not isinstance(item, dict) or item.get("repo") != project:
            continue
        recorded = item.get("live")
        if isinstance(recorded, str) and _paths_match(recorded, data_path):
            return True
    return False

def _flag_value(args, flag):
    try:
        index = args.index(flag)
    except ValueError:
        return None
    if index + 1 >= len(args):
        return None
    return args[index + 1]

def _adopt_repo_viewer(port, project, live, plugin_version, page, base, scripts, state):
    """Record a viewer that already holds this repo's saved port. None leaves the occupied error in place."""
    payload = _health_payload(port)
    if payload is None or not _pid_is_running(payload["pid"]):
        return None
    try:
        raw = _process_arguments(payload["pid"])
    except (OSError, ValueError):
        return None
    if not raw or len(raw) < 3:
        return None
    args = [os.fsdecode(arg) for arg in raw]
    if not Path(args[0]).name.startswith("python") or Path(args[1]).name != "serve.py":
        return None
    if not _viewer_belongs_to_repo(project, payload["path"], live):
        return None
    data_arg = _flag_value(args, "--data")
    if data_arg is None or not _paths_match(data_arg, payload["path"]):
        return None
    try:
        data_path = Path(payload["path"]).resolve()
        report = str(Path(args[2]).resolve())
        serve_script = Path(args[1]).resolve()
    except OSError:
        return None
    base_arg = _flag_value(args, "--base")
    try:
        adopted_base = Path(base_arg).resolve() if base_arg else Path(base).resolve()
    except OSError:
        return None
    same_package = serve_script == (SCRIPTS / "serve.py").resolve()
    started = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%b %-d, %Y, %-I:%M %p IST")
    value = {"port": port, "pid": payload["pid"], "version": plugin_version if same_package else "",
             "instance": payload["instance"], "data": str(data_path), "report": report,
             "base": str(adopted_base), "scripts": str(SCRIPTS.resolve()) if same_package else str(serve_script.parent),
             "scripts_identity": scripts if same_package else "", "started_at": started}
    guard_live_state_write(state)
    state.write_text(json.dumps(value, indent=2) + "\n")
    return value

def ensure_viewer(key, record, live, plugin_version, reject_unverifiable_pid=False):
    state = _viewer_state_path(key, record)
    guard_live_state_write(state)
    state.parent.mkdir(parents=True, exist_ok=True)
    try:
        old = json.loads(state.read_text()) if state.exists() else {}
    except (OSError, ValueError):
        old = {}
    if (old.get("pid") and old.get("port") and old.get("instance") and old.get("data") and
            _pid_is_running(int(old["pid"]), reject_unverifiable_pid)):
        if _viewer_responds(int(old["port"]), old, raise_on_identity_mismatch=True):
            page, base = report_paths(record, live)
            scripts = scripts_identity()
            same_target = (old.get("report") == str(page.resolve()) and
                           old.get("base") == str(base.resolve()) and
                           old.get("scripts") == str(SCRIPTS.resolve()))
            same_live = Path(old.get("data", "")).resolve() == Path(live).resolve()
            if (same_live and old.get("version") == plugin_version and
                    old.get("scripts_identity") == scripts and same_target):
                return old
    with _viewer_state_lock(state):
        return _ensure_viewer_locked(key, record, live, plugin_version, reject_unverifiable_pid)

def _ensure_viewer_locked(key, record, live, plugin_version, reject_unverifiable_pid=False):
    project = record.get("repo")
    state = _viewer_state_path(key, record)
    guard_live_state_write(state)
    state.parent.mkdir(parents=True, exist_ok=True)
    old_state = state
    old = json.loads(state.read_text()) if state.exists() else {}
    if not old and project:
        project_lives = {Path(item["live"]).resolve() for item in registry().values()
                         if item.get("repo") == project and item.get("live")}
        for candidate in state.parent.glob("*.json"):
            if candidate == state:
                continue
            candidate_data = json.loads(candidate.read_text())
            if (candidate_data.get("instance") and candidate_data.get("data") and
                    Path(candidate_data["data"]).resolve() in project_lives):
                old_state = candidate
                old = candidate_data
                break
    running = False
    if old.get("pid"):
        running = _pid_is_running(int(old["pid"]), reject_unverifiable_pid)
    old_port = int(old.get("port", 0) or 0)
    if running:
        if not old.get("instance"):
            raise RuntimeError(f"cannot verify viewer ownership on port {old_port}; inspect its state before retrying")
        if not _viewer_responds(old_port, old):
            raise RuntimeError(f"cannot verify viewer ownership on port {old_port}; inspect its state before retrying")
        page, base = report_paths(record, live)
        scripts = scripts_identity()
        same_target = old.get("report") == str(page.resolve()) and old.get("base") == str(base.resolve()) and old.get("scripts") == str(SCRIPTS.resolve())
        same_live = Path(old.get("data", "")).resolve() == Path(live).resolve()
        if same_live and old.get("version") == plugin_version and old.get("scripts_identity") == scripts and same_target:
            return old
        shutdown_metadata = old_state.with_suffix(".viewer.json")
        request = urllib.request.Request(f"http://127.0.0.1:{old_port}/__bcl_shutdown", method="POST", headers={"X-BCL-Instance": old["instance"]})
        try:
            with urllib.request.urlopen(request, timeout=2) as response:
                if response.status != 204:
                    raise RuntimeError("viewer refused shutdown")
        except (OSError, urllib.error.URLError) as error:
            raise RuntimeError(f"viewer shutdown failed on port {old_port}; inspect it before retrying") from error
        if not _wait_for_port(old_port):
            raise RuntimeError(f"viewer on port {old_port} did not stop; inspect it before retrying")
        if old_state != state:
            old_state.unlink(missing_ok=True)
            shutdown_metadata.unlink(missing_ok=True)
    else:
        page, base = report_paths(record, live)
        scripts = scripts_identity()
    # Only the saved port or the repo's own per-repo state decides; an old per-list file never does.
    port = int(record.get("viewer_port") or _project_port(project or key))
    if not _port_is_free(port):
        if not running or port != old_port:
            adopted = _adopt_repo_viewer(port, project, live, plugin_version, page, base, scripts, state)
            if adopted is None:
                raise RuntimeError(f"project viewer port {port} is occupied; a repo keeps its one saved port, so free it and retry")
            if not record.get("viewer_port"):
                _save_project_port(key, port)
                record["viewer_port"] = port
            return adopted
    if not page.exists():
        raise RuntimeError(f"viewer report missing: {page}; render the report and retry")
    started = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%b %-d, %Y, %-I:%M %p IST")
    metadata = state.with_suffix(".viewer.json")
    log = state.with_suffix(".log")
    proc = instance = None
    cause = ""
    ready = False
    for attempt in range(4):
        instance = uuid.uuid4().hex
        metadata.write_text(json.dumps({"path": str(live), "version": plugin_version, "started": started, "instance": instance}))
        log.write_bytes(b"")
        with log.open("a") as errors:
            proc = subprocess.Popen([sys.executable, str(SCRIPTS / "serve.py"), str(page),
                                     "--port", str(port), "--data", str(live), "--base", str(base), "--viewer-metadata", str(metadata)],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                                   start_new_session=True)
        expected = {"pid": proc.pid, "data": str(Path(live).resolve()), "instance": instance}
        if _viewer_ready(proc, port, expected):
            ready = True
            break
        poll = getattr(proc, "poll", None)
        if poll is not None and poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        cause = log.read_text().strip()
        if "address already in use" not in cause.lower() or attempt == 3:
            break
        time.sleep(0.2)
    if not ready:
        detail = f": {cause}" if cause else ""
        raise RuntimeError(f"viewer failed to start on port {port}{detail}; check {log} and retry")
    if not record.get("viewer_port"):
        _save_project_port(key, port)
        record["viewer_port"] = port
    value = {"port": port, "pid": proc.pid, "version": plugin_version, "instance": instance,
             "data": str(Path(live).resolve()), "report": str(page.resolve()), "base": str(base.resolve()),
             "scripts": str(SCRIPTS.resolve()), "scripts_identity": scripts, "started_at": started}
    state.write_text(json.dumps(value, indent=2) + "\n")
    return value

def _viewer_process(pid, report):
    try:
        args = _process_arguments(pid)
    except (OSError, ValueError):
        return False
    return (args is not None and len(args) >= 3 and Path(os.fsdecode(args[0])).name.startswith("python") and
            Path(os.fsdecode(args[1])).name == "serve.py" and
            Path(os.fsdecode(args[2])).resolve() == Path(report).resolve())

def _process_arguments(pid):
    if sys.platform == "darwin":
        import ctypes
        sysctl = ctypes.CDLL(None, use_errno=True).sysctl
        sysctl.argtypes = (ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                           ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t)
        sysctl.restype = ctypes.c_int
        mib = (ctypes.c_int * 3)(1, 49, pid)  # KERN_PROCARGS2
        size = ctypes.c_size_t()
        if sysctl(mib, 3, None, ctypes.byref(size), None, 0) or not 4 < size.value <= 1_048_576:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if sysctl(mib, 3, buffer, ctypes.byref(size), None, 0):
            return None
        raw = buffer.raw[:size.value]
        argc = int.from_bytes(raw[:4], byteorder=sys.byteorder, signed=True)
        if not 0 < argc < 4096:
            return None
        offset = raw.find(b"\0", 4)
        if offset < 0:
            return None
        while offset < len(raw) and raw[offset] == 0:
            offset += 1
        args = []
        for _ in range(argc):
            end = raw.find(b"\0", offset)
            if end < 0:
                return None
            args.append(raw[offset:end])
            offset = end + 1
        return args
    if sys.platform.startswith("linux"):
        return Path(f"/proc/{pid}/cmdline").read_bytes().rstrip(b"\0").split(b"\0")
    return None

def _ask_viewer_to_exit(port, instance):
    """Graceful shutdown. False means the caller should still signal the process."""
    if not port or not isinstance(instance, str) or not instance.strip():
        return False
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/__bcl_shutdown", method="POST",
        headers={"X-BCL-Instance": instance})
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status == 204
    except (OSError, urllib.error.URLError):
        return False

def stop_viewer(key, record):
    project = record.get("repo")
    state = STATE / "viewers" / (safe_component(project.replace("/", "--") if project else key.replace("/", "--")) + ".json")
    if not state.exists():
        return False
    viewer = json.loads(state.read_text())
    pid = int(viewer.get("pid", 0) or 0)
    if pid and _pid_is_running(pid):
        report = viewer.get("report")
        if (Path(viewer.get("data", "")).resolve() != Path(record["live"]).resolve() or
                not isinstance(report, str) or not report or not _viewer_process(pid, report)):
            raise RuntimeError(f"cannot verify viewer PID {pid} for its recorded report")
        # Ask first. A signal alone leaves the listen socket in a state macOS
        # will not rebind, so the saved port looks taken to the next list.
        _ask_viewer_to_exit(int(viewer.get("port", 0) or 0), viewer.get("instance"))
        if _pid_is_running(pid):
            try:
                os.kill(pid, 15)
            except ProcessLookupError as error:
                raise RuntimeError(f"viewer process {pid} exited before it could be stopped") from error
        if not _wait_for_pid(pid):
            raise RuntimeError(f"viewer process {pid} did not stop")
    guard_live_state_write(state)
    state.unlink()
    return True

def _wait_for_pid(pid):
    deadline = time.monotonic() + 2
    while _pid_is_running(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True

def _viewer_responds(port, expected, *, raise_on_identity_mismatch=False):
    deadline = time.monotonic() + _VIEWER_PROBE_TIMEOUT
    identity = {"pid": expected["pid"], "path": str(Path(expected["data"]).resolve()), "instance": expected["instance"]}
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/__bcl_health", timeout=remaining) as response:
                if response.status != 200:
                    return False
                if json.load(response) != identity:
                    if raise_on_identity_mismatch:
                        raise RuntimeError(
                            f"cannot verify viewer ownership on port {port}; inspect its state before retrying"
                        )
                    return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            # One byte of the page proves the report renders. The probe must not
            # sync (git ls-remote) or walk the installed-plugin cache; a real page
            # load still does both. That walk and that remote call were the status wait.
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/", headers={"X-BCL-Probe": "1"})
            with urllib.request.urlopen(request, timeout=remaining) as response:
                if response.status == 200 and response.read(1):
                    return True
        except urllib.error.HTTPError:
            return False
        except urllib.error.URLError as error:
            if isinstance(error.reason, ConnectionRefusedError):
                return False
        except ConnectionRefusedError:
            return False
        except (OSError, ValueError, KeyError):
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.05, remaining))

def _viewer_ready(proc, port, expected):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and proc.poll() is None:
        if _viewer_responds(port, expected):
            return proc.poll() is None
        time.sleep(0.05)
    return False

def snapshot_lock_path(home):
    home = Path(home)
    lock_path = Path(git(home, "rev-parse", "--git-path", "bcl-snapshot.lock"))
    return lock_path if lock_path.is_absolute() else home / lock_path

def _active_snapshot_jobs(document):
    tracking = document.get("tracking") if isinstance(document.get("tracking"), dict) else {}
    plan = tracking.get("plan") if isinstance(tracking.get("plan"), dict) else {}
    groups = plan.get("groups") if isinstance(plan.get("groups"), list) else []
    active = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        job = (group.get("codex") or {}).get("job")
        if not isinstance(job, dict):
            continue
        finished_at = job.get("finished_at")
        if job.get("exit_code") is None and not (isinstance(finished_at, str) and finished_at.strip()):
            active.append(str(group.get("id", "unknown")))
    return active

last_snapshot_prior = None


def snapshot(record, live, *, pending_only=False, html=None, html_for=None):
    global last_snapshot_prior
    last_snapshot_prior = None
    home = Path(record["home"])
    snapshot_path = home / record["snapshot"]; html_path = home / record["html"]
    _guard_output(snapshot_path, (("tracker", live),))
    _guard_output(html_path, (("tracker", live), ("snapshot", snapshot_path)))
    marker = live.with_suffix(".unsnapshotted")
    _guard_output(marker, (("tracker", live), ("snapshot", snapshot_path), ("report", html_path)))
    if not home.exists():
        marker.write_text(hashlib.sha256(live.read_bytes()).hexdigest() + "\n")
        raise RuntimeError(f"snapshot home worktree missing: {home}; restore it and retry")
    home_lock = snapshot_lock_path(home)
    tracker_path = tracker_lock.tracker_lock_path(live)

    def body():
        global last_snapshot_prior
        last_snapshot_prior = {
            "head": subprocess.run(["git", "-C", str(home), "rev-parse", "--verify", "HEAD"],
                                   capture_output=True, text=True).stdout.strip() or None,
            "snapshot": snapshot_path.read_bytes() if snapshot_path.is_file() else None,
            "html": html_path.read_bytes() if html_path.is_file() else None,
            "index_snapshot": (subprocess.run(["git", "-C", str(home), "ls-files", "-s", "--", record["snapshot"]],
                                             capture_output=True, text=True).stdout.strip() or None),
            "index_html": (subprocess.run(["git", "-C", str(home), "ls-files", "-s", "--", record["html"]],
                                         capture_output=True, text=True).stdout.strip() or None),
        }
        if pending_only and not marker.exists():
            return "nothing to save"
        if pending_only:
            active = _active_snapshot_jobs(json.loads(live.read_bytes()))
            if active:
                raise RuntimeError("active codex.job receipt(s): " + ", ".join(active))
        existed = marker.exists()
        import render
        captured = live.read_bytes()
        marker.write_text(hashlib.sha256(captured).hexdigest() + "\n")
        doc = json.loads(captured)
        snapshot_bytes = captured
        findings = doc.get("findings") if isinstance(doc, dict) else None
        stripped_generation = False
        if isinstance(findings, list):
            for row in findings:
                if isinstance(row, dict) and "record_generation" in row:
                    row.pop("record_generation", None)
                    stripped_generation = True
        if stripped_generation:
            snapshot_bytes = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # The stage batch already rendered this tracker. Reuse that page when
            # the live bytes are still the ones that produced it.
            if isinstance(html, str) and html_for == captured and not stripped_generation:
                rendered = html
            else:
                rendered = render.render(doc, snapshot_path.parent)
        except FileNotFoundError as error:
            missing = Path(error.filename or "")
            if not missing.is_absolute() or not missing.resolve().is_relative_to(snapshot_path.parent.resolve()):
                raise
            marker.write_text(hashlib.sha256(live.read_bytes()).hexdigest() + "\n")
            raise RuntimeError(f"snapshot capture missing: {missing}; restore it and retry") from error
        snapshot_path.write_bytes(snapshot_bytes)
        html_path.write_text(rendered)
        should_stage = pending_only
        if not pending_only:
            previous = subprocess.run(["git", "-C", str(home), "show", f"HEAD:{record['snapshot']}"], capture_output=True, text=True)
            current_tracking = doc.get("tracking", {})
            current_identity = (current_tracking.get("workflow", {}).get("stage"), current_tracking.get("cycle", 1))
            try:
                previous_tracking = json.loads(previous.stdout).get("tracking", {}) if previous.returncode == 0 else None
                previous_identity = (previous_tracking.get("workflow", {}).get("stage"), previous_tracking.get("cycle", 1))
            except (ValueError, AttributeError):
                previous_identity = None
            should_stage = previous_identity is None or current_identity != previous_identity
        committed = False
        if should_stage:
            subprocess.run(["git", "-C", str(home), "add", record["snapshot"], record["html"]], check=True)
            diff_cmd = ["git", "-C", str(home), "diff", "--cached"]
            if subprocess.run(["git", "-C", str(home), "rev-parse", "--verify", "HEAD"],
                              capture_output=True).returncode == 0:
                diff_cmd.append("HEAD")
            diff_cmd.extend(["--quiet", "--", record["snapshot"], record["html"]])
            changed = subprocess.run(diff_cmd)
            if changed.returncode not in (0, 1):
                raise RuntimeError(f"snapshot diff failed with exit {changed.returncode}")
            if changed.returncode == 1:
                subprocess.run(["git", "-C", str(home), "commit", "--quiet", "--only", "-m", "Change list: snapshot live tracker", "--", record["snapshot"], record["html"]], check=True)
                committed = True
        def finalize():
            current = live.read_bytes()
            if current != captured:
                marker.write_text(hashlib.sha256(current).hexdigest() + "\n")
                raise RuntimeError("live tracker changed during snapshot; retry")
            if stripped_generation:
                live_doc = json.loads(current)
                live_findings = live_doc.get("findings") if isinstance(live_doc, dict) else None
                if isinstance(live_findings, list):
                    for row in live_findings:
                        if isinstance(row, dict):
                            row.pop("record_generation", None)
                stripped_live = (json.dumps(live_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                if stripped_live != current:
                    descriptor, temp_name = tempfile.mkstemp(prefix=f".{live.name}.", suffix=".tmp", dir=live.parent)
                    try:
                        with os.fdopen(descriptor, "wb") as temp:
                            temp.write(stripped_live)
                            temp.flush()
                            os.fsync(temp.fileno())
                        os.replace(temp_name, live)
                    except Exception:
                        Path(temp_name).unlink(missing_ok=True)
                        raise
                current = live.read_bytes()
                if current != snapshot_path.read_bytes():
                    marker.write_text(hashlib.sha256(current).hexdigest() + "\n")
                    raise RuntimeError("live tracker changed during snapshot; retry")
            if pending_only:
                marker.unlink(missing_ok=True)
                if committed:
                    return subprocess.run(["git", "-C", str(home), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
                return "already saved"
            if existed and not committed:
                return None
            marker.unlink(missing_ok=True)
            return None
        if pending_only:
            return finalize()
        with tracker_lock.exclusive_lock(tracker_path):
            return finalize()

    if pending_only:
        with tracker_lock.exclusive_lock(home_lock, blocking=False):
            with tracker_lock.exclusive_lock(tracker_path, blocking=False):
                return body()
    with tracker_lock.exclusive_lock(home_lock):
        return body()
