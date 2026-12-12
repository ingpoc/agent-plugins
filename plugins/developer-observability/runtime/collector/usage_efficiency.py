"""Cache-hit rate per harness and per-job token budgets (DO-30).

cache_hit_rate = cache_read_tokens / total_input_tokens when both are known
official integers and total_input > 0. total_input is uncached_input + cache_read
+ cache_write when those parts exist; otherwise Codex-style input_tokens.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

try:
    from collector import usage_labels
except ImportError:
    import usage_labels

DATABASE = "~/.local/share/developer-observability/task-usage.sqlite3"
DEFAULT_BUDGETS = {
    # Soft caps for labeled backlog jobs; exceed → over_budget.
    "job": 250_000,
    "coding": 200_000,
    "routine": 100_000,
    "review": 150_000,
    "unknown": 300_000,
}


def _nn(value):
    return value if type(value) is int and value >= 0 else None


def total_input_tokens(tokens):
    if not isinstance(tokens, dict):
        return None
    uncached = _nn(tokens.get("uncached_input"))
    cache_read = _nn(tokens.get("cache_read") if "cache_read" in tokens else tokens.get("cached_input_tokens"))
    cache_write = _nn(tokens.get("cache_write") if "cache_write" in tokens else tokens.get("cache_write_input_tokens"))
    if None not in (uncached, cache_read, cache_write):
        return uncached + cache_read + cache_write
    input_tokens = _nn(tokens.get("input_tokens") if "input_tokens" in tokens else tokens.get("input"))
    return input_tokens


def cache_read_tokens(tokens):
    if not isinstance(tokens, dict):
        return None
    for key in ("cache_read", "cached_input_tokens", "cacheReadTokens"):
        value = _nn(tokens.get(key))
        if value is not None:
            return value
    return None


def cache_hit_rate(tokens):
    total = total_input_tokens(tokens)
    read = cache_read_tokens(tokens)
    if total is None or read is None or total <= 0 or read > total:
        return None
    return round(read / total, 6)


def _job_total_tokens(tokens):
    if not isinstance(tokens, dict):
        return None
    total = _nn(tokens.get("total") if "total" in tokens else tokens.get("total_tokens"))
    if total is not None:
        return total
    parts = [total_input_tokens(tokens), _nn(tokens.get("output") if "output" in tokens else tokens.get("output_tokens"))]
    if all(part is not None for part in parts):
        return parts[0] + parts[1]
    return None


def _budget_for(kind, budgets):
    budgets = budgets or DEFAULT_BUDGETS
    if isinstance(kind, str) and kind in budgets:
        return budgets[kind]
    return budgets.get("unknown", DEFAULT_BUDGETS["unknown"])


def _grok_rows(path):
    path = Path(path).expanduser()
    if not path.is_file():
        return []
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "grok_jobs" not in tables:
            return []
        rows = []
        for payload, product in db.execute("SELECT payload, product FROM grok_jobs"):
            try:
                job = json.loads(payload)
            except ValueError:
                continue
            tokens = job.get("tokens") if job.get("tokens_source") == "official" else None
            rows.append({
                "harness": product if product in ("grok-build", "grok-bot") else "grok-build",
                "job_id": job.get("job_id"),
                "kind": job.get("kind") or "unknown",
                "project": job.get("project") or "unknown",
                "backlog_id": job.get("backlog_id") or "unknown",
                "tokens": tokens,
            })
        return rows


def _cursor_rows(path):
    path = Path(path).expanduser()
    if not path.is_file():
        return []
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from collector import cursor_runs
    except ImportError:
        import cursor_runs
    result = cursor_runs.read_runs(path, limit=500)
    rows = []
    for run in result.get("runs") or []:
        tokens = run.get("tokens") if run.get("tokens_source") == "official" else None
        rows.append({
            "harness": "cursor",
            "job_id": run.get("run_id") or run.get("session_id"),
            "kind": run.get("kind") or "unknown",
            "project": run.get("project") or "unknown",
            "backlog_id": run.get("backlog_id") or "unknown",
            "tokens": tokens,
        })
    return rows


def _codex_rows(path):
    path = Path(path).expanduser()
    if not path.is_file():
        return []
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "task_usage" not in tables:
            return []
        rows = []
        for task_id, category, raw in db.execute("SELECT task_id, category, summary FROM task_usage"):
            try:
                summary = json.loads(raw)
            except ValueError:
                continue
            usage = summary.get("usage") if isinstance(summary.get("usage"), dict) else None
            rows.append({
                "harness": "codex",
                "job_id": task_id,
                "kind": summary.get("kind") or category or "unknown",
                "project": summary.get("project") or "unknown",
                "backlog_id": summary.get("backlog_id") or "unknown",
                "tokens": usage,
            })
        return rows


def summarize(path=None, budgets=None):
    path = path or DATABASE
    budgets = budgets or DEFAULT_BUDGETS
    jobs = _grok_rows(path) + _cursor_rows(path) + _codex_rows(path)
    by_harness = {}
    budget_rows = []
    for job in jobs:
        harness = job["harness"]
        bucket = by_harness.setdefault(harness, {
            "harness": harness, "jobs": 0, "jobs_with_official_input": 0,
            "cache_read_tokens": 0, "total_input_tokens": 0, "cache_hit_rate": None,
        })
        bucket["jobs"] += 1
        rate = cache_hit_rate(job["tokens"])
        total = total_input_tokens(job["tokens"])
        read = cache_read_tokens(job["tokens"])
        if rate is not None and total is not None and read is not None:
            bucket["jobs_with_official_input"] += 1
            bucket["cache_read_tokens"] += read
            bucket["total_input_tokens"] += total
        total_tokens = _job_total_tokens(job["tokens"])
        limit = _budget_for(job["kind"], budgets)
        labeled = usage_labels.complete({
            "kind": job["kind"], "project": job["project"], "backlog_id": job["backlog_id"],
        })
        if total_tokens is None or not labeled:
            continue
        budget_rows.append({
            "harness": harness,
            "job_id": job["job_id"],
            "kind": job["kind"],
            "project": job["project"],
            "backlog_id": job["backlog_id"],
            "tokens_total": total_tokens,
            "budget": limit,
            "over_budget": total_tokens > limit,
            "budget_ratio": round(total_tokens / limit, 6) if limit else None,
        })
    for bucket in by_harness.values():
        if bucket["total_input_tokens"] > 0:
            bucket["cache_hit_rate"] = round(bucket["cache_read_tokens"] / bucket["total_input_tokens"], 6)
    return {
        "status": "ok",
        "cache_hit_rate_per_harness": sorted(by_harness.values(), key=lambda row: row["harness"]),
        "per_job_budgets": budget_rows,
        "budget_defaults": budgets,
        "definition": {
            "cache_hit_rate": "cache_read_tokens / total_input_tokens",
            "total_input_tokens": "uncached_input + cache_read + cache_write, else input_tokens",
            "budgets": "soft caps by kind; only labeled jobs (kind+project+backlog_id ≠ unknown)",
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="developer-observability usage-efficiency")
    parser.add_argument("--database", default=DATABASE)
    args = parser.parse_args(argv)
    print(json.dumps(summarize(args.database), sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
