"""Grok Build and Grok Bot job tokens from `grok usage`.

The command is the product's ledger. This module stores that ledger per job
(session) and per round (turn). It does not estimate tokens, sum turns into a
job total, or read session files for numbers. A field the ledger does not
report is the string not_reported.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

try:
    from collector import usage_labels  # noqa: E402
except ImportError:  # script mode: launcher runs this file directly
    import usage_labels  # noqa: E402

NOT_REPORTED = "not_reported"
PRODUCTS = ("grok-build", "grok-bot")
PARTS = ("uncached_input", "cache_read", "cache_write", "output", "reasoning", "total")
TICKS = 10_000_000_000
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,79}$")
_INPUT = ("inputTokens", "input_tokens")
_OUTPUT = ("outputTokens", "output_tokens")
_CACHE_READ = ("cachedReadTokens", "cacheReadTokens", "cacheReadInputTokens", "cache_read_input_tokens")
_CACHE_WRITE = ("cacheCreationTokens", "cacheWriteTokens", "cacheWriteInputTokens", "cache_creation_input_tokens")
_REASONING = ("reasoningTokens", "reasoning_tokens")
_TOTAL = ("totalTokens", "total_tokens")
_TICKS = ("costUsdTicks", "total_cost_usd_ticks", "cost_usd_ticks")


def database_path(home=None):
    root = Path(home or os.environ.get("OBSERVABILITY_HOME") or Path.home())
    return root / ".local/share/developer-observability/task-usage.sqlite3"


def _session_id(value):
    if isinstance(value, str) and _ID.fullmatch(value) and ".." not in value:
        return value
    return None


def _blank_tokens():
    return {name: NOT_REPORTED for name in PARTS}


def _nn_int(value):
    if type(value) is int and value >= 0:
        return value
    return None


def _pick(raw, keys):
    for key in keys:
        if key in raw:
            return True, _nn_int(raw.get(key))
    return False, None


def _usd_from_ticks(ticks):
    whole, frac = divmod(ticks, TICKS)
    text = f"{whole}.{frac:010d}".rstrip("0").rstrip(".")
    return json.loads(text or "0")


def _cost(raw):
    if not isinstance(raw, dict) or raw.get("cost_is_partial") is True or raw.get("usage_is_incomplete") is True:
        return NOT_REPORTED, NOT_REPORTED, NOT_REPORTED
    present, ticks = _pick(raw, _TICKS)
    if present:
        if ticks is None:
            return NOT_REPORTED, NOT_REPORTED, NOT_REPORTED
        return _usd_from_ticks(ticks), ticks, "official"
    if "total_cost_usd" in raw:
        cost = raw.get("total_cost_usd")
        if type(cost) in (int, float) and not isinstance(cost, bool) and cost >= 0:
            return cost, NOT_REPORTED, "official"
        return NOT_REPORTED, NOT_REPORTED, NOT_REPORTED
    return NOT_REPORTED, NOT_REPORTED, NOT_REPORTED


def _model(raw):
    if not isinstance(raw, dict):
        return NOT_REPORTED
    for key in ("primaryModelId", "model", "model_id"):
        value = raw.get(key)
        if isinstance(value, str):
            text = value.strip()
            if text and len(text) <= 80 and all(char not in text for char in "\n\r"):
                return text
    return NOT_REPORTED


def _product(model, explicit, default):
    if explicit in PRODUCTS:
        return explicit
    if isinstance(model, str):
        low = model.lower()
        if low.endswith("-build") or "grok-build" in low:
            return "grok-build"
        if "grok-bot" in low or low.endswith("-bot"):
            return "grok-bot"
    if default in PRODUCTS:
        return default
    return NOT_REPORTED


def tokens_from_bucket(raw):
    """Official parts from one ledger object, or not_reported when it is incomplete."""
    blank = _blank_tokens()
    if not isinstance(raw, dict) or raw.get("usage_is_incomplete") is True:
        return blank, NOT_REPORTED
    has_in, inp = _pick(raw, _INPUT)
    has_out, out = _pick(raw, _OUTPUT)
    has_read, cache_read = _pick(raw, _CACHE_READ)
    has_write, cache_write = _pick(raw, _CACHE_WRITE)
    has_reason, reasoning = _pick(raw, _REASONING)
    has_total, total = _pick(raw, _TOTAL)
    if not (has_in and has_out and has_read and has_write and has_total):
        return blank, NOT_REPORTED
    if None in (inp, out, cache_read, cache_write, total):
        return blank, NOT_REPORTED
    if total == inp + out and inp >= cache_read + cache_write:
        uncached = inp - cache_read - cache_write
    elif total == inp + cache_read + cache_write + out:
        uncached = inp
    else:
        return blank, NOT_REPORTED
    reason = reasoning if has_reason and reasoning is not None and reasoning <= out else NOT_REPORTED
    return {
        "uncached_input": uncached,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "output": out,
        "reasoning": reason,
        "total": total,
    }, "official"


def _stamp(value):
    return value if isinstance(value, str) and value.strip() else NOT_REPORTED


def _labels_for(product, environ=None, cwd=None, kind=None, project=None, backlog_id=None):
    default_kind = "job" if product in PRODUCTS else None
    if product == "grok-bot" and kind is None:
        default_kind = "routine"
    return usage_labels.resolve(
        kind=kind, project=project, backlog_id=backlog_id,
        environ=environ, cwd=cwd, default_kind=default_kind,
    )


def unknown_job(job_id, product=NOT_REPORTED, labels=None):
    row = {
        "job_id": job_id,
        "product": product if product in PRODUCTS else NOT_REPORTED,
        "model": NOT_REPORTED,
        "model_version": NOT_REPORTED,
        "updated_at": NOT_REPORTED,
        "tokens": _blank_tokens(),
        "tokens_source": NOT_REPORTED,
        "cost": NOT_REPORTED,
        "cost_usd_ticks": NOT_REPORTED,
        "cost_source": NOT_REPORTED,
        "rounds": [],
        "rounds_source": NOT_REPORTED,
    }
    return usage_labels.attach(row, labels or _labels_for(product))


def _round_row(turn, fallback_model):
    number = turn.get("turnNumber", turn.get("turn"))
    tokens, source = tokens_from_bucket(turn)
    cost, ticks, cost_source = _cost(turn)
    model = _model(turn)
    return {
        "round": number if type(number) is int and number >= 1 else NOT_REPORTED,
        "model": model if model != NOT_REPORTED else fallback_model,
        "ended_at": _stamp(turn.get("endedAt") or turn.get("ended_at")),
        "tokens": tokens,
        "tokens_source": source,
        "cost": cost,
        "cost_usd_ticks": ticks,
        "cost_source": cost_source,
    }


def normalize(payload, product_default=NOT_REPORTED, labels=None, environ=None, cwd=None):
    """One `grok usage` object, or one headless result, as a job and its rounds."""
    if not isinstance(payload, dict):
        raise ValueError("invalid grok usage")
    job_id = _session_id(payload.get("sessionId") or payload.get("session_id") or payload.get("job_id"))
    if job_id is None:
        raise ValueError("invalid session id")
    session = payload.get("session") if isinstance(payload.get("session"), dict) else None
    model = _model(session or payload)
    explicit = payload.get("product") if payload.get("product") in PRODUCTS else None
    product = _product(model, explicit, product_default)
    updated = _stamp(payload.get("updatedAt") or payload.get("updated_at"))
    resolved = labels or _labels_for(
        product, environ=environ, cwd=cwd,
        kind=payload.get("kind"), project=payload.get("project"),
        backlog_id=payload.get("backlog_id"),
    )
    if payload.get("usage_is_incomplete") is True or (session or {}).get("usage_is_incomplete") is True:
        job = unknown_job(job_id, product, labels=resolved)
        job["model"] = model
        job["updated_at"] = updated
        return job
    bucket = session if session is not None else payload.get("usage") if isinstance(payload.get("usage"), dict) else payload
    tokens, source = tokens_from_bucket(bucket)
    cost_raw = session if session is not None else payload
    cost, ticks, cost_source = _cost(cost_raw)
    turns = payload.get("turns")
    if isinstance(turns, list):
        rounds = [_round_row(turn, model) for turn in turns if isinstance(turn, dict)]
        rounds_source = "official"
    else:
        rounds = []
        rounds_source = NOT_REPORTED
    return usage_labels.attach({
        "job_id": job_id,
        "product": product,
        "model": model,
        "model_version": NOT_REPORTED,
        "updated_at": updated,
        "tokens": tokens,
        "tokens_source": source,
        "cost": cost,
        "cost_usd_ticks": ticks,
        "cost_source": cost_source,
        "rounds": rounds,
        "rounds_source": rounds_source,
    }, resolved)


def _connect(path):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    db = sqlite3.connect(path, timeout=2)
    db.execute("CREATE TABLE IF NOT EXISTS grok_jobs (job_id TEXT PRIMARY KEY, product TEXT NOT NULL, "
               "updated_at TEXT, payload TEXT NOT NULL, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
    return db


def record_job(path, job):
    job = dict(job)
    with _connect(path) as db:
        row = db.execute("SELECT payload FROM grok_jobs WHERE job_id = ?", (job["job_id"],)).fetchone()
        if row and job.get("product") == NOT_REPORTED:
            previous = json.loads(row[0])
            if previous.get("product") in PRODUCTS:
                job["product"] = previous["product"]
        db.execute("INSERT OR REPLACE INTO grok_jobs (job_id, product, updated_at, payload) VALUES (?, ?, ?, ?)",
                   (job["job_id"], job["product"], None if job.get("updated_at") == NOT_REPORTED else job.get("updated_at"),
                    json.dumps(job, sort_keys=True, separators=(",", ":"))))
    return job


def _looks_like_session(path):
    return (path / "usage.json").is_file() or (path / "summary.json").is_file()


def session_ids(root):
    """Session ids from the ledger directories. File contents are not read."""
    root = Path(root)
    found = []
    if not root.is_dir():
        return found
    try:
        children = sorted(root.iterdir())
    except OSError:
        return found
    for child in children:
        if not child.is_dir():
            continue
        if _session_id(child.name) and _looks_like_session(child):
            found.append(child.name)
            continue
        try:
            nested = list(child.iterdir())
        except OSError:
            continue
        for session in sorted(nested):
            if session.is_dir() and _session_id(session.name) and _looks_like_session(session):
                found.append(session.name)
    return found


def default_homes(home=None):
    """Grok Build sessions under GROK_HOME or ~/.grok only.

    Grok Bot is not on the Mini: do not watch ~/.grokbot or GROK_BOT_HOME.
    Bot rows arrive only via `grok-usage ingest-grokbot` (bot-side export).
    An explicit home is isolated from GROK_HOME.
    """
    root = Path(home or os.environ.get("HOME") or Path.home())
    if home is None and os.environ.get("GROK_HOME"):
        grok_home = Path(os.environ["GROK_HOME"])
    else:
        grok_home = root / ".grok"
    return [(grok_home / "sessions", "grok-build")]


GROKBOT_SCHEMA = "developer-observability.grokbot-usage.v1"
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BOT_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,47}$")


def _grokbot_job_id(bot_id, routine_id, day):
    raw = f"gb:{bot_id}:{routine_id}:{day}"
    return _session_id(raw)


def normalize_grokbot_export_row(row, environ=None):
    """One per-bot / per-routine / per-day export row → a grok-bot job.

    Bot app usage report is the only source. Transcripts have no tokens.
    """
    if not isinstance(row, dict):
        raise ValueError("invalid grokbot export row")
    schema = row.get("schema")
    if schema not in (None, GROKBOT_SCHEMA):
        raise ValueError("unsupported grokbot schema")
    bot_id = row.get("bot_id")
    routine_id = row.get("routine_id")
    day = row.get("day")
    if not (isinstance(bot_id, str) and _BOT_PART.fullmatch(bot_id)):
        raise ValueError("invalid bot_id")
    if not (isinstance(routine_id, str) and _BOT_PART.fullmatch(routine_id)):
        raise ValueError("invalid routine_id")
    if not (isinstance(day, str) and _DAY.fullmatch(day)):
        raise ValueError("invalid day")
    job_id = _grokbot_job_id(bot_id, routine_id, day)
    if job_id is None:
        raise ValueError("invalid grokbot job id")
    kind = row.get("kind") if row.get("kind") in ("routine", "job") else "routine"
    labels = _labels_for(
        "grok-bot", environ=environ, kind=kind,
        project=row.get("project"), backlog_id=row.get("backlog_id"),
    )
    tokens_raw = row.get("tokens") if isinstance(row.get("tokens"), dict) else row
    # Accept either official grok-usage key names or the flattened export shape.
    bucket = {
        "inputTokens": tokens_raw.get("inputTokens", tokens_raw.get("input")),
        "outputTokens": tokens_raw.get("outputTokens", tokens_raw.get("output")),
        "cachedReadTokens": tokens_raw.get("cachedReadTokens", tokens_raw.get("cache_read", 0)),
        "cacheCreationTokens": tokens_raw.get("cacheCreationTokens", tokens_raw.get("cache_write", 0)),
        "totalTokens": tokens_raw.get("totalTokens", tokens_raw.get("total")),
        "reasoningTokens": tokens_raw.get("reasoningTokens", tokens_raw.get("reasoning")),
    }
    tokens, source = tokens_from_bucket(bucket)
    cost = NOT_REPORTED
    ticks = NOT_REPORTED
    cost_source = NOT_REPORTED
    if "cost_usd" in row and type(row.get("cost_usd")) in (int, float) and not isinstance(row.get("cost_usd"), bool) and row["cost_usd"] >= 0:
        cost, cost_source = row["cost_usd"], "official"
    model = row.get("bot_name") or row.get("model") or "grok-bot"
    if not isinstance(model, str) or not model.strip() or len(model) > 80:
        model = "grok-bot"
    return usage_labels.attach({
        "job_id": job_id,
        "product": "grok-bot",
        "model": model.strip(),
        "model_version": NOT_REPORTED,
        "updated_at": f"{day}T00:00:00+00:00",
        "tokens": tokens,
        "tokens_source": source,
        "cost": cost,
        "cost_usd_ticks": ticks,
        "cost_source": cost_source,
        "rounds": [],
        "rounds_source": NOT_REPORTED,
        "bot_id": bot_id,
        "routine_id": routine_id,
        "day": day,
        "feed": "grok-bot-app-export",
        "routine_name": row.get("routine_name") if isinstance(row.get("routine_name"), str) else NOT_REPORTED,
    }, labels)


def ingest_grokbot_file(path, database, environ=None):
    """Load a bot-side per-bot/per-routine/per-day JSON export into grok_jobs."""
    payload = json.loads(Path(path).expanduser().read_text())
    if isinstance(payload, dict) and isinstance(payload.get("rows"), list):
        rows = payload["rows"]
        if payload.get("schema") not in (None, GROKBOT_SCHEMA):
            raise ValueError("unsupported grokbot schema")
    elif isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = [payload]
    else:
        raise ValueError("invalid grokbot export")
    recorded = []
    for row in rows:
        recorded.append(record_job(database, normalize_grokbot_export_row(row, environ=environ)))
    return recorded


def grok_usage_cli(session_id, binary=None, timeout=15):
    """Run `grok usage` and return its JSON object, or None when it does not."""
    command = binary or os.environ.get("GROK_BIN") or "grok"
    try:
        proc = subprocess.run([command, "usage", session_id], capture_output=True, text=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def capture_session(path, session_id, runner, product_default=NOT_REPORTED, environ=None, cwd=None):
    sid = _session_id(session_id)
    if sid is None:
        raise ValueError("invalid session id")
    labels = _labels_for(product_default, environ=environ, cwd=cwd)
    payload = runner(sid)
    if not isinstance(payload, dict):
        return record_job(path, unknown_job(sid, product_default, labels=labels))
    payload_id = _session_id(payload.get("sessionId") or payload.get("session_id") or payload.get("job_id"))
    if payload_id is None:
        payload = {**payload, "sessionId": sid}
    elif payload_id != sid:
        return record_job(path, unknown_job(sid, product_default, labels=labels))
    try:
        job = normalize(payload, product_default=product_default, labels=labels, environ=environ, cwd=cwd)
    except ValueError:
        job = unknown_job(sid, product_default, labels=labels)
    return record_job(path, job)


def sync_homes(path, homes, runner, environ=None, cwd=None):
    recorded = []
    for root, product in homes:
        for sid in session_ids(root):
            recorded.append(capture_session(
                path, sid, runner, product_default=product, environ=environ, cwd=cwd or str(root),
            ))
    return recorded


def read_jobs(path, job_id=None, product=None, limit=100):
    path = Path(path).expanduser()
    if not path.is_file():
        return {"status": "not_captured", "per_job": [], "per_round": []}
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        rows = list(db.execute("SELECT payload FROM grok_jobs")) if "grok_jobs" in tables else []
    jobs = []
    for (payload,) in rows:
        try:
            job = json.loads(payload)
        except ValueError:
            continue
        if job_id and job.get("job_id") != job_id:
            continue
        if product and job.get("product") != product:
            continue
        jobs.append(job)
    jobs.sort(key=lambda job: "" if job.get("updated_at") == NOT_REPORTED else (job.get("updated_at") or ""), reverse=True)
    jobs = jobs[:max(1, min(int(limit), 500))]
    per_round = []
    for job in jobs:
        for rnd in job.get("rounds") or []:
            per_round.append({"job_id": job["job_id"], "product": job["product"], **rnd})
    return {"status": "captured" if jobs else "not_captured", "per_job": jobs, "per_round": per_round}


def ingest_payload(path, payload, product_default=NOT_REPORTED, environ=None, cwd=None):
    return record_job(path, normalize(payload, product_default=product_default, environ=environ, cwd=cwd))


def hook_capture(raw, environ, path, runner):
    """Record the hook's session from `grok usage`. Prompt text is ignored."""
    session = _session_id(environ.get("GROK_SESSION_ID"))
    try:
        body = json.loads(raw) if raw and raw.strip() else {}
    except ValueError:
        body = {}
    if isinstance(body, dict):
        session = _session_id(body.get("session_id") or body.get("sessionId") or body.get("sessionID")) or session
    if session is None:
        return None
    product = environ.get("GROK_OBSERVABILITY_PRODUCT") or NOT_REPORTED
    cwd = environ.get("GROK_WORKSPACE_ROOT") or environ.get("CLAUDE_PROJECT_DIR") or (body.get("cwd") if isinstance(body, dict) else None)
    return capture_session(path, session, runner, product_default=product, environ=environ, cwd=cwd)


def _print(payload):
    print(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="developer-observability grok-usage")
    parser.add_argument(
        "command", nargs="?",
        choices=("sync", "show", "ingest", "ingest-grokbot", "hook", "capture"),
        default="sync",
    )
    parser.add_argument("source", nargs="?")
    parser.add_argument("--database", default=None)
    parser.add_argument("--job", default=None)
    parser.add_argument("--product", choices=PRODUCTS)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--home", default=None)
    parser.add_argument("--kind", default=None)
    parser.add_argument("--project", default=None)
    parser.add_argument("--backlog-id", default=None)
    args = parser.parse_args(argv)
    path = Path(args.database).expanduser() if args.database else database_path()
    if args.command == "hook":
        try:
            # Durable hooks heal the Dec-2 stop: plugin-only hooks did not keep writing.
            runtime = str(Path(__file__).resolve().parents[1])
            if runtime not in sys.path:
                sys.path.insert(0, runtime)
            try:
                from ensure_usage_hooks import ensure as ensure_hooks
            except ImportError:
                ensure_hooks = None
            if ensure_hooks is not None:
                ensure_hooks()
            hook_capture(sys.stdin.read(1_000_000), os.environ, path, grok_usage_cli)
        except Exception:
            pass
        sys.stdout.write("{}\n")
        return 0
    if args.command == "ingest-grokbot":
        if not args.source:
            print("grok-usage ingest-grokbot FILE.json", file=sys.stderr)
            return 2
        environ = dict(os.environ)
        if args.kind:
            environ["OBSERVABILITY_TASK_KIND"] = args.kind
        if args.project:
            environ["OBSERVABILITY_PROJECT"] = args.project
        if args.backlog_id:
            environ["OBSERVABILITY_BACKLOG_ID"] = args.backlog_id
        try:
            recorded = ingest_grokbot_file(args.source, path, environ=environ)
        except (OSError, ValueError, json.JSONDecodeError) as error:
            print(f"grok-usage ingest-grokbot: {error}", file=sys.stderr)
            return 2
        _print({"status": "ok", "feed": "grok-bot-app-export", "count": len(recorded),
                "per_job": recorded})
        return 0
    if args.command == "ingest":
        if not args.source:
            print("grok-usage ingest FILE", file=sys.stderr)
            return 2
        payload = json.loads(Path(args.source).read_text())
        labels = _labels_for(args.product or NOT_REPORTED, kind=args.kind, project=args.project,
                             backlog_id=args.backlog_id)
        job = ingest_payload(path, {**payload, **labels}, product_default=args.product or NOT_REPORTED)
        _print(job)
        return 0
    if args.command == "capture":
        sid = args.job or args.source
        if not sid:
            print("grok-usage capture SESSION", file=sys.stderr)
            return 2
        environ = dict(os.environ)
        if args.kind:
            environ["OBSERVABILITY_TASK_KIND"] = args.kind
        if args.project:
            environ["OBSERVABILITY_PROJECT"] = args.project
        if args.backlog_id:
            environ["OBSERVABILITY_BACKLOG_ID"] = args.backlog_id
        job = capture_session(path, sid, grok_usage_cli, product_default=args.product or NOT_REPORTED,
                              environ=environ)
        _print(job)
        return 0
    if args.command == "sync":
        environ = dict(os.environ)
        if args.kind:
            environ["OBSERVABILITY_TASK_KIND"] = args.kind
        if args.project:
            environ["OBSERVABILITY_PROJECT"] = args.project
        if args.backlog_id:
            environ["OBSERVABILITY_BACKLOG_ID"] = args.backlog_id
        sync_homes(path, default_homes(args.home), grok_usage_cli, environ=environ)
    result = read_jobs(path, job_id=args.job, product=args.product, limit=args.limit)
    _print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
