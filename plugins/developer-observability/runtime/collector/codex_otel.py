"""Map Codex OTLP turn.token_usage into task_usage rows (no prompt/response content).

Docs: https://github.com/openai/codex/blob/main/codex-rs/otel/README.md
Config: turn.token_usage histogram by token_type (input, cached_input, output,
reasoning_output). Configure metrics_exporter separately from exporter
(openai/codex#33668). Do not use gen_ai.client.token.usage (removed in
semconv-genai v0.1.0).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
from pathlib import Path

FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)

try:
    from collector import usage_labels
except ImportError:
    import usage_labels

CONTENT_ATTR_KEYS = frozenset({
    "prompt", "user_prompt", "response", "agent_response", "arguments", "output",
    "content", "message", "text", "body", "rationale",
})
TOKEN_TYPE_TO_FIELD = {
    "input": "input_tokens",
    "cached_input": "cached_input_tokens",
    "cache_write_input": "cache_write_input_tokens",
    "output": "output_tokens",
    "reasoning_output": "reasoning_output_tokens",
    "reasoning": "reasoning_output_tokens",
}
METRIC_NAMES = frozenset({"turn.token_usage", "codex.turn.token_usage"})
DATABASE = "~/.local/share/developer-observability/task-usage.sqlite3"
_UUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def redact_attributes(attrs):
    """Drop prompt/response content attributes at the OTLP boundary."""
    if not isinstance(attrs, dict):
        return {}
    return {k: v for k, v in attrs.items() if str(k).lower() not in CONTENT_ATTR_KEYS}


def _attr_map(attributes):
    out = {}
    if not isinstance(attributes, list):
        return out
    for item in attributes:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not isinstance(key, str):
            continue
        value = item.get("value")
        if isinstance(value, dict):
            if "stringValue" in value:
                out[key] = value["stringValue"]
            elif "intValue" in value:
                try:
                    out[key] = int(value["intValue"])
                except (TypeError, ValueError):
                    out[key] = value["intValue"]
            elif "doubleValue" in value:
                out[key] = value["doubleValue"]
            elif "boolValue" in value:
                out[key] = value["boolValue"]
        elif value is not None:
            out[key] = value
    return redact_attributes(out)


def _datapoint_value(point):
    if not isinstance(point, dict):
        return None
    for key in ("asInt", "asDouble", "sum"):
        if key in point:
            try:
                return int(float(point[key]))
            except (TypeError, ValueError):
                return None
    return None


def extract_token_observations(payload):
    """Yield token observations from an OTLP metrics JSON body."""
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", errors="replace")
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, dict):
        return []
    observations = []
    for resource in payload.get("resourceMetrics") or []:
        if not isinstance(resource, dict):
            continue
        for scope in resource.get("scopeMetrics") or []:
            if not isinstance(scope, dict):
                continue
            for metric in scope.get("metrics") or []:
                if not isinstance(metric, dict):
                    continue
                name = metric.get("name") or ""
                if name.startswith("gen_ai."):
                    continue
                if name not in METRIC_NAMES:
                    continue
                hist = metric.get("histogram") or metric.get("sum") or metric.get("gauge") or {}
                points = hist.get("dataPoints") if isinstance(hist, dict) else None
                if not isinstance(points, list):
                    continue
                for point in points:
                    attrs = _attr_map(point.get("attributes") or [])
                    token_type = attrs.get("token_type") or attrs.get("token.type")
                    if token_type not in TOKEN_TYPE_TO_FIELD:
                        continue
                    conversation = (
                        attrs.get("conversation.id")
                        or attrs.get("session.id")
                        or attrs.get("thread_id")
                    )
                    if not isinstance(conversation, str) or not _UUID.match(conversation):
                        continue
                    tokens = _datapoint_value(point)
                    if tokens is None or tokens < 0:
                        continue
                    observations.append({
                        "conversation_id": str(uuid.UUID(conversation)),
                        "turn_id": attrs.get("turn.id") or attrs.get("turn_id"),
                        "token_type": token_type,
                        "tokens": tokens,
                        "field": TOKEN_TYPE_TO_FIELD[token_type],
                    })
    return observations


def _delivery_key(obs):
    raw = f"{obs['conversation_id']}|{obs.get('turn_id')}|{obs['token_type']}|{obs['tokens']}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _ensure_tables(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS task_usage ("
        "task_id TEXT PRIMARY KEY, category TEXT NOT NULL, summary TEXT NOT NULL, "
        "recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS otel_deliveries ("
        "delivery_key TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, "
        "recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )


def _empty_summary(task_id, labels):
    return usage_labels.attach({
        "completed_turns": 0,
        "failed_turns": 0,
        "invalid_events": 0,
        "child_spawns": 0,
        "usage": {f: 0 for f in FIELDS},
        "thread_id": task_id,
        "model": None,
        "effort": None,
        "acceptance": "unknown",
        "cost": None,
    }, labels)


def apply_observations(path, observations, environ=None):
    """Record observations. Exact duplicate deliveries are no-ops."""
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    stats = {"accepted": 0, "duplicates": 0, "conversations": set()}
    if not observations:
        return {"accepted": 0, "duplicates": 0, "conversations": []}
    labels = usage_labels.resolve(environ=environ, default_kind="coding")
    category = labels["kind"] if labels["kind"] in (
        "coding", "research", "computer_use", "writing", "analysis", "other", "unknown",
    ) else "unknown"
    with sqlite3.connect(path) as db:
        _ensure_tables(db)
        for obs in observations:
            key = _delivery_key(obs)
            if db.execute(
                "SELECT 1 FROM otel_deliveries WHERE delivery_key = ?", (key,)
            ).fetchone():
                stats["duplicates"] += 1
                continue
            task_id = obs["conversation_id"]
            row = db.execute(
                "SELECT summary FROM task_usage WHERE task_id = ?", (task_id,)
            ).fetchone()
            summary = json.loads(row[0]) if row else _empty_summary(task_id, labels)
            usage = summary.setdefault("usage", {f: 0 for f in FIELDS})
            for field in FIELDS:
                if usage.get(field) is None:
                    usage[field] = 0
            usage[obs["field"]] = int(usage.get(obs["field"]) or 0) + int(obs["tokens"])
            summary["usage"] = usage
            summary["thread_id"] = task_id
            summary["completed_turns"] = max(int(summary.get("completed_turns") or 0), 1)
            summary = usage_labels.attach(summary, labels)
            # Never persist content keys if a caller slipped them in.
            for bad in CONTENT_ATTR_KEYS:
                summary.pop(bad, None)
                usage.pop(bad, None)
            payload = json.dumps(summary, sort_keys=True, separators=(",", ":"))
            if row:
                db.execute(
                    "UPDATE task_usage SET category = ?, summary = ? WHERE task_id = ?",
                    (category, payload, task_id),
                )
            else:
                db.execute(
                    "INSERT INTO task_usage (task_id, category, summary) VALUES (?, ?, ?)",
                    (task_id, category, payload),
                )
            db.execute(
                "INSERT INTO otel_deliveries (delivery_key, conversation_id) VALUES (?, ?)",
                (key, task_id),
            )
            stats["accepted"] += 1
            stats["conversations"].add(task_id)
        db.commit()
    return {
        "accepted": stats["accepted"],
        "duplicates": stats["duplicates"],
        "conversations": sorted(stats["conversations"]),
    }


def ingest_metrics_body(body, database=None, environ=None):
    path = Path(database).expanduser() if database else Path(DATABASE).expanduser()
    return apply_observations(path, extract_token_observations(body), environ=environ)


def drop_content_from_logs(payload):
    """Return (redacted_payload, dropped_count). Never store prompt/response bodies."""
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", errors="replace")
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, dict):
        return {}, 0
    dropped = 0
    for resource in payload.get("resourceLogs") or []:
        if not isinstance(resource, dict):
            continue
        for scope in resource.get("scopeLogs") or []:
            if not isinstance(scope, dict):
                continue
            for record in scope.get("logRecords") or []:
                if not isinstance(record, dict):
                    continue
                attrs = record.get("attributes")
                if isinstance(attrs, list):
                    kept = []
                    for a in attrs:
                        key = str(a.get("key", "")).lower() if isinstance(a, dict) else ""
                        if key in CONTENT_ATTR_KEYS:
                            dropped += 1
                            continue
                        kept.append(a)
                    record["attributes"] = kept
                body_field = record.get("body")
                if isinstance(body_field, dict) and body_field.get("stringValue"):
                    record["body"] = {"stringValue": ""}
                    dropped += 1
    return payload, dropped


def ingest_logs_body(body, database=None, environ=None):
    del database, environ
    _, dropped = drop_content_from_logs(body)
    return {"status": "ok", "content_attributes_dropped": dropped, "tokens_recorded": 0}
