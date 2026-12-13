#!/usr/bin/env python3
"""Bounded agent lookup and capture through the server's mcp=True gate."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

def _plugin_root(script: Path) -> Path:
    script = script.resolve()
    skill_root = script.parents[1]
    if (skill_root / "context_ledger").is_dir() and (skill_root / "requirements.lock").is_file():
        return skill_root
    return skill_root.parents[1]


PLUGIN = _plugin_root(Path(__file__))
sys.path.insert(0, str(PLUGIN))

DATA = Path(
    os.environ.get("CONTEXT_LEDGER_DATA")
    or Path.home() / ".context-ledger"
)


def _runtime_python() -> Path | None:
    lock = PLUGIN / "requirements.lock"
    if not lock.is_file():
        return None
    sha = hashlib.sha256(lock.read_bytes()).hexdigest()
    base = DATA / "runtime" / sha
    py = base / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return py if py.is_file() else None


def _use_runtime_python() -> None:
    """Use the setup interpreter when this one has no objc."""
    if os.environ.get("CONTEXT_LEDGER_LOOKUP_RUNTIME") == "1":
        return
    try:
        import objc  # noqa: F401
    except ImportError:
        py = _runtime_python()
    else:
        return
    if py is None:
        return
    env = os.environ.copy()
    env["CONTEXT_LEDGER_LOOKUP_RUNTIME"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    os.execve(str(py), [str(py), str(Path(__file__).resolve()), *sys.argv[1:]], env)


if __name__ == "__main__":
    _use_runtime_python()

from context_ledger import ranking  # noqa: E402
from context_ledger.contracts import (  # noqa: E402
    HELP_EFFECTS,
    REASON_WORDS,
    allowed_scopes,
    caller_scope_from_binding,
    _validate_caller_scope,
    parse_applicability_scope,
    now_ts,
)
from context_ledger.route import claimed_reason  # noqa: E402
from context_ledger.store import Store  # noqa: E402

# NLEmbedding sentence embedding, cosine distance (1 - cosine similarity).
# https://developer.apple.com/documentation/naturallanguage/finding-similarities-between-pieces-of-text
# A fit is the situation against applicability plus the needed decision against the action.
SIMILAR_MAX_DISTANCE = 1.75
# Need vs action, on its own. A paraphrase of the stored action is near 0.3.
# A different action in the same situation is past 1.0.
ACTION_SIMILAR_MAX_DISTANCE = 0.6
# Fit is situation↔applicability plus need↔action. Both sides near means the words
# can differ and the choice is still evidence. A merely-nearest unrelated record is higher.
PARAPHRASE_FIT_MAX = 0.8
# This helper's own plumbing reads (the revision a write needs, the re-read that reports confidence)
# are not the agent's lookups: they are recorded under this actor so access reporting can tell them
# apart from the agent's find/get.
INTERNAL_ACTOR = "ledger-internal"
_EMBEDDING = None


def _now() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _fail(kind: str, error: str | None = None) -> int:
    payload: dict = {kind: "unavailable"}
    if error:
        payload["error"] = error
    json.dump(payload, sys.stdout)
    sys.stdout.write("\n")
    return 1


class _TableEmbedding:
    """Recorded pair distances. A missing pair is not a distance."""

    def __init__(self, table: dict) -> None:
        self._table = table

    def distanceBetweenString_andString_distanceType_(self, left: str, right: str, _kind: int) -> float:
        if left == right:
            return 0.0
        key = f"{left}\n{right}"
        other = f"{right}\n{left}"
        if key in self._table:
            return float(self._table[key])
        if other in self._table:
            return float(self._table[other])
        raise RuntimeError("EMBEDDING_UNAVAILABLE")


def _sentence_embedding():
    """On-device English sentence embedding. No lexical stand-in."""
    global _EMBEDDING
    if _EMBEDDING is not None:
        return _EMBEDDING
    raw = os.environ.get("CONTEXT_LEDGER_EMBEDDING_TABLE", "").strip()
    if raw:
        payload = json.loads(raw)
        distances = payload.get("distances") if isinstance(payload, dict) else None
        if not isinstance(distances, dict) or "default" in payload:
            raise RuntimeError("EMBEDDING_UNAVAILABLE")
        _EMBEDDING = _TableEmbedding(distances)
        return _EMBEDDING
    try:
        import objc
    except ImportError as exc:
        raise RuntimeError("EMBEDDING_UNAVAILABLE") from exc
    objc.loadBundle(
        "NaturalLanguage",
        bundle_path="/System/Library/Frameworks/NaturalLanguage.framework",
        module_globals={},
    )
    embedding = objc.lookUpClass("NLEmbedding").sentenceEmbeddingForLanguage_("en")
    if embedding is None:
        raise RuntimeError("EMBEDDING_UNAVAILABLE")
    _EMBEDDING = embedding
    return embedding


def _distance(embedding, left: str, right: str) -> float:
    return float(embedding.distanceBetweenString_andString_distanceType_(left, right, 0))


def _text(value: object, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(label)
    return value.strip()


def _caller(store: Store) -> str:
    """The agent this ledger is bound to: who a read the agent asked for is billed to.

    The CLI carries no per-request actor (the MCP path puts one in the tool arguments), so without
    this every helper read fell through to `unnamed` and the access report could not tell the
    agent's lookups from the helper's own plumbing."""
    return store.binding["actor_id"]


def _visible(store: Store, caller_scope: dict | None = None) -> list[dict]:
    """Candidates for semantic selection, on find's eligibility: a record scoped to another
    project, or expired, must not come back through this route when find hides it.

    This holds every eligible record, not the answer, so its reads are the helper's own plumbing
    and are recorded under `INTERNAL_ACTOR` -- the same rule as the loop's revision and re-reads."""
    store.open()
    if caller_scope is None:
        caller_scope = caller_scope_from_binding(store.binding)
    allowed = allowed_scopes(caller_scope) if caller_scope else {"fleet"}
    now = now_ts()
    rows = store.conn.execute(
        "select decision_id from current_records "
        "where scope_id=? and sensitivity='model_safe' and lifecycle='active' "
        "order by decision_id asc",
        (store.binding["scope_id"],),
    ).fetchall()
    visible = []
    for row in rows:
        rec = store.get(
            {"decision_id": row["decision_id"], "actor": INTERNAL_ACTOR}, mcp=True
        )["record"]
        if store._expired(rec, now):
            continue
        if (rec["body"].get("scope") or "fleet") not in allowed:
            continue
        visible.append(rec)
    return visible


def _fit_distance(embedding, situation: str, need: str, record: dict) -> float:
    body = record["body"]
    return _distance(embedding, situation, body["applicability"]) + _distance(
        embedding, need, body["action"]
    )


def _best(embedding, situation: str, need: str, records: list[dict]):
    chosen = None
    chosen_distance = None
    for record in records:
        distance = _fit_distance(embedding, situation, need, record)
        nearer = chosen is None or distance < chosen_distance
        tie = (
            chosen is not None
            and chosen_distance is not None
            and abs(distance - chosen_distance) <= 1e-9
            and record["decision_id"] < chosen["decision_id"]
        )
        if nearer or tie:
            chosen = record
            chosen_distance = distance
    return chosen, chosen_distance


def _flag(record: dict) -> str | None:
    if record["lifecycle"] == "superseded":
        replacement = record.get("replacement_id")
        if replacement:
            return f"superseded_by {replacement}"
        return "superseded"
    if record["outcome"]["status"] == "failed":
        return "status failed"
    return None


def _decision_view(record: dict) -> dict:
    body = record["body"]
    return {
        "id": record["decision_id"],
        "summary": body["summary"],
        "action": body["action"],
        "applicability": body["applicability"],
        "outcome": record["outcome"]["status"],
        "flag": _flag(record),
        "approval": body["approval"]["state"],
    }


def _similar(embedding, situation: str, need: str, records: list[dict], excluded: set[str]):
    """A precedent matches only when the needed action is near, not the situation alone."""
    chosen = None
    chosen_distance = None
    for record in records:
        if record["decision_id"] in excluded:
            continue
        action_distance = _distance(embedding, need, record["body"]["action"])
        if action_distance > ACTION_SIMILAR_MAX_DISTANCE:
            continue
        distance = _distance(embedding, situation, record["body"]["applicability"]) + action_distance
        if distance > SIMILAR_MAX_DISTANCE:
            continue
        nearer = chosen is None or distance < chosen_distance
        tie = (
            chosen is not None
            and chosen_distance is not None
            and abs(distance - chosen_distance) <= 1e-9
            and record["decision_id"] < chosen["decision_id"]
        )
        if nearer or tie:
            chosen = record
            chosen_distance = distance
    return chosen


def _gap_rationale(items: list[tuple[str, bool, str, str | None]]) -> str:
    parts = []
    for decision_id, helped, issue, _effect in items:
        if helped:
            continue
        parts.append(f"{decision_id}: {issue.strip() or 'did not help'}")
    text = "The provided decisions left this case unresolved."
    if parts:
        text = f"{text} {'; '.join(parts)}"
    return text[:800]


def _select(store: Store, body: dict) -> dict:
    if not isinstance(body, dict):
        raise ValueError("body")
    caller_scope = _validate_caller_scope(body["caller_scope"]) if "caller_scope" in body else None
    task_id = _uuid_text(body["task_id"]) if "task_id" in body else None
    situation = _text(body.get("situation"), "situation", 320)
    need = _text(body.get("need"), "need", 160)
    query = body.get("query")
    if query is not None:
        query = _text(query, "query", 160)
    embedding = _sentence_embedding()
    records = _visible(store, caller_scope)
    chosen, distance = _best(embedding, situation, need, records)
    if chosen is None or distance is None:
        return {
            "decision": None,
            "distance": None,
            "verdict": "ungrounded",
            "grounding": {
                "terms": 0, "matched": 0, "coverage": 0.0, "lexical_ok": False, "query": query,
            },
        }
    # The embedding ranks every record near every situation, so on its own the nearest record is
    # weak evidence: measured over 131 records, correct answers sat at the median of the distance
    # distribution and 6 of 8 labelled cases ranked their target below an unrelated record. The
    # nearest record counts as evidence only when its own text covers enough of the query's IDF
    # mass -- find's floor, applied to the choice. Pass `query` as a few terse keywords for the
    # sharpest reading; the situation and need are used when it is absent.
    qterms = ranking.query_terms(query or f"{situation} {need}")
    corpus = ranking.Corpus(
        (record["decision_id"], record["body"], record.get("revision")) for record in records
    )
    _bm25, coverage, matched = corpus.score(chosen["decision_id"], qterms)
    lexical_ok = bool(qterms) and ranking.relevant(coverage, matched, len(qterms))
    action_distance = _distance(embedding, need, chosen["body"]["action"])
    paraphrase = distance <= PARAPHRASE_FIT_MAX and action_distance <= ACTION_SIMILAR_MAX_DISTANCE
    # `_visible` swept the candidates on the helper's own behalf; the one decision the agent
    # receives is its lookup, so that read is billed to the caller.
    store.get({"decision_id": chosen["decision_id"], "actor": _caller(store), "task_id": task_id}, mcp=True)
    return {
        "decision": _decision_view(chosen),
        "distance": distance,
        "verdict": "grounded" if lexical_ok or paraphrase else "ungrounded",
        "grounding": {
            "terms": len(qterms),
            "matched": matched,
            "coverage": round(coverage, 4),
            "lexical_ok": lexical_ok,
            "paraphrase": paraphrase,
            "query": query,
        },
    }


def _uuid_text(value: object) -> str:
    try:
        if str(uuid.UUID(str(value))) != value:
            raise ValueError("task_id")
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("task_id") from exc
    return str(value)


def _parse_feedback(body: dict) -> tuple[str, list[tuple[str, bool, str, str | None]], tuple[str, str, str | None] | None] | dict:
    if not isinstance(body, dict):
        return {"written": [], "write": "unavailable"}
    try:
        task_id = _uuid_text(body.get("task_id"))
    except ValueError:
        return {"written": [], "write": "unavailable"}
    provided = body.get("provided")
    if not isinstance(provided, list):
        return {"written": [], "write": "unavailable"}
    items: list[tuple[str, bool, str]] = []
    seen: set[str] = set()
    for item in provided:
        if (
            not isinstance(item, dict)
            or set(item) - {"id", "helped", "issue", "effect"}
            or "id" not in item
            or "helped" not in item
            or item["helped"] not in (True, False)
        ):
            return {"written": [], "write": "unavailable"}
        issue = item.get("issue", "")
        if not isinstance(issue, str):
            return {"written": [], "write": "unavailable"}
        effect = item.get("effect")
        if effect is not None and (
            item["helped"]
            or not isinstance(effect, str)
            or effect not in HELP_EFFECTS
        ):
            return {"written": [], "write": "unavailable"}
        try:
            decision_id = _uuid_text(item["id"])
        except ValueError:
            return {"written": [], "write": "unavailable"}
        if decision_id in seen:
            return {"written": [], "write": "unavailable"}
        seen.add(decision_id)
        items.append((decision_id, item["helped"], issue, effect))
    missing = body.get("would_have_helped", None)
    if missing is None:
        return task_id, items, None
    if (not isinstance(missing, dict) or not {"situation", "need"} <= set(missing)
            or set(missing) - {"situation", "need", "scope"}):
        return {"written": [], "write": "unavailable"}
    try:
        situation = _text(missing.get("situation"), "situation", 320)
        need = _text(missing.get("need"), "need", 160)
    except ValueError:
        return {"written": [], "write": "unavailable"}
    return task_id, items, (situation, need, missing.get("scope", None if "caller_scope" in body else "fleet"))


def _feedback(store: Store, body: dict) -> dict:
    parsed = _parse_feedback(body)
    if isinstance(parsed, dict):
        return parsed
    task_id, items, missing = parsed
    try:
        caller_scope = _validate_caller_scope(body["caller_scope"]) if "caller_scope" in body else None
        write_scope = None
        if missing is not None:
            situation, need, requested_scope = missing
            write_scope = parse_applicability_scope(requested_scope)
            if caller_scope is not None and write_scope not in allowed_scopes(caller_scope):
                return {"written": [], "write": "unavailable"}
        for decision_id, _helped, _issue, _effect in items:
            record = store.get({"decision_id": decision_id, "actor": INTERNAL_ACTOR}, mcp=True)["record"]
            if caller_scope is not None and record["body"]["scope"] not in allowed_scopes(caller_scope):
                return {"written": [], "write": "unavailable"}
    except Exception:
        return {"written": [], "write": "unavailable"}
    embedding = _sentence_embedding() if missing is not None else None
    outcomes: list[str] = []
    unlinked: list[str] = []
    try:
        for decision_id, helped, issue, effect in items:
            note = issue.strip() or ("helped" if helped else "did not help")
            # `helpful` is written only when this feedback judges the decision: it helped, or the
            # caller said how it did not (`effect`). Feedback of a decision that simply did not help
            # stays inconclusive without a verdict, and then it cannot cite the applied receipt --
            # an applied outcome needs `helpful` (contracts.validate_outcome).
            try:
                _outcome(
                    store,
                    task_id,
                    decision_id,
                    "success" if helped else "inconclusive",
                    note,
                    f"task://{task_id}",
                    helpful=True if helped else (False if effect else None),
                    effect=effect,
                    reason=issue or None,
                )
            except MissingApplied as exc:
                unlinked.append(exc.decision_id)
                continue
            outcomes.append(decision_id)
        if unlinked:
            # A verdict without the receipt cannot be read by the tier and would make the task's
            # next `close` demand a linked outcome it never wrote. Refuse it and name the fix.
            return {
                "task_id": task_id,
                "outcomes": outcomes,
                "similar": None,
                "written": [],
                "write": "unavailable",
                "need": "applied_event_id",
                "fix": (f"this task has no applied event on {','.join(unlinked)}: record the receipt "
                        "first (`ledger_loop.py close <task_id> --applied <id>`, or append_event applied "
                        "with this task_id), then send the feedback again"),
            }
        if missing is None:
            return {
                "task_id": task_id,
                "outcomes": outcomes,
                "similar": None,
                "written": [],
            }
        situation, need, _requested_scope = missing
        excluded = {decision_id for decision_id, helped, _issue, _effect in items if not helped}
        candidates = [record for record in _visible(store, caller_scope)
                      if record["body"]["scope"] in {write_scope, "fleet"}]
        chosen = _similar(embedding, situation, need, candidates, excluded)
        if chosen is not None:
            return {
                "task_id": task_id,
                "outcomes": outcomes,
                "similar": chosen["decision_id"],
                "written": [],
            }
        receipt = store.record(
            {
                "request_id": str(uuid.uuid4()),
                "occurred_at": _now(),
                "body": {
                    "kind": "decision",
                    "summary": need,
                    "situation": situation,
                    "action": need,
                    "rationale": _gap_rationale(items),
                    "constraints": [],
                    "applicability": situation,
                    "entities": [],
                    "scope": write_scope,
                    "evidence": [
                        {
                            "ref": f"task://{task_id}",
                            "revision": None,
                            "sha256": None,
                            "state": "unverified",
                        }
                    ],
                    "sensitivity": "model_safe",
                    "approval": {"state": "none", "authority_ref": None},
                },
                "outcome": {"status": "pending", "note": "", "evidence": []},
            },
            mcp=True,
        )
    except RuntimeError as exc:
        if str(exc) == "EMBEDDING_UNAVAILABLE":
            raise
        return {"task_id": task_id, "outcomes": outcomes, "written": [], "write": "unavailable"}
    except ValueError:
        return {
            "task_id": task_id,
            "outcomes": outcomes,
            "written": [],
            "write": "unavailable",
            "need": "reason",
            "fix": (f"an issue is a one-line reason: at most {REASON_WORDS} words and 160 characters; "
                    "shorten it and send the feedback again"),
        }
    except Exception:
        return {"task_id": task_id, "outcomes": outcomes, "written": [], "write": "unavailable"}
    return {
        "task_id": task_id,
        "outcomes": outcomes,
        "similar": None,
        "written": [receipt["decision_id"]],
    }


def _json_arg(value: str) -> dict:
    return json.loads(sys.stdin.read() if value == "-" else value)


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    find = sub.add_parser("find")
    find.add_argument("--query", required=True)
    find.add_argument("--task-id", type=_uuid_text)
    find.add_argument("--prior-query")
    find.add_argument("--reason")
    find.add_argument("--parent")
    find.add_argument("--caller-scope", help="Task-owner project and tools as JSON; {} means fleet-only")
    get = sub.add_parser("get")
    get.add_argument("--id", required=True)
    get.add_argument("--task-id", type=_uuid_text)
    record = sub.add_parser("record")
    record.add_argument("--json", required=True)
    append = sub.add_parser("append")
    append.add_argument("--json", required=True)
    closeout = sub.add_parser("closeout")
    closeout.add_argument("--json", required=True)
    select = sub.add_parser("select")
    select.add_argument("--json", required=True)
    feedback = sub.add_parser("feedback")
    feedback.add_argument("--json", required=True)
    args = parser.parse_args()
    fail_kind = "write" if args.cmd in {"record", "append", "closeout", "feedback"} else "lookup"
    store = Store(DATA, actor_channel="agent")
    try:
        store.open()
        try:
            if args.cmd == "find":
                payload = store.find(
                    {
                        "query": args.query,
                        "entities": [],
                        "constraints": [],
                        "limit": 3,
                        "offset": 0,
                        "actor": _caller(store),
                        "task_id": args.task_id,
                        "caller_scope": (_validate_caller_scope(_json_arg(args.caller_scope))
                                         if args.caller_scope is not None
                                         else caller_scope_from_binding(store.binding)),
                        **({"prior_query": args.prior_query} if args.prior_query else {}),
                        **({"reason": args.reason} if args.reason else {}),
                        **({"parent_id": args.parent} if args.parent else {}),
                    },
                    mcp=True,
                )
            elif args.cmd == "get":
                rec = store.get({"decision_id": args.id, "actor": _caller(store), "task_id": args.task_id}, mcp=True)["record"]
                payload = {
                    "id": rec["decision_id"],
                    "summary": rec["body"]["summary"],
                    "action": rec["body"]["action"],
                    "applicability": rec["body"]["applicability"],
                    "outcome": rec["outcome"]["status"],
                    "confidence": rec["confidence"],
                    "lifecycle": rec["lifecycle"],
                    "staleness": rec["staleness"],
                    "has_conflict": bool(rec.get("conflicts")),
                }
            elif args.cmd == "closeout":
                payload = _closeout(store, _json_arg(args.json))
            elif args.cmd == "select":
                body = _json_arg(args.json)
                if "caller_scope" in body:
                    _validate_caller_scope(body["caller_scope"])
                if "task_id" in body:
                    _uuid_text(body["task_id"])
                claimed_reason(body)
                if body.get("reason"):
                    raise ValueError("select does not take a reason")
                started = time.monotonic()
                try:
                    payload = _select(store, body)
                except Exception:
                    store.note_attempt(
                        tool="select", caller=_caller(store),
                        task_id=body.get("task_id") if isinstance(body.get("task_id"), str) else None,
                        query=body.get("query") if isinstance(body.get("query"), str) else None,
                        ids=[], nbytes=None, started=started, state="error", measured=False,
                        path="direct", reason=None,
                    )
                    raise
                state = "success" if payload.get("verdict") == "grounded" and payload.get("decision") else "empty"
                store.note_attempt(
                    tool="select", caller=_caller(store),
                    task_id=body.get("task_id") if isinstance(body.get("task_id"), str) else None,
                    query=body.get("query") if isinstance(body.get("query"), str) else None,
                    ids=[payload["decision"]["id"]] if payload.get("decision") else [],
                    nbytes=len(json.dumps(payload).encode("utf-8")),
                    started=started, state=state, measured=True,
                    path="direct", reason=None,
                )
            elif args.cmd == "feedback":
                payload = _feedback(store, _json_arg(args.json))
            elif args.cmd == "append":
                event = _json_arg(args.json)
                rec = store.get(
                    {"decision_id": event["decision_id"], "actor": INTERNAL_ACTOR}, mcp=True
                )["record"]
                receipt = store.append_event(
                    {"request_id": str(uuid.uuid4()), "occurred_at": _now(),
                     "expected_revision": rec["revision"], **event},
                    mcp=True,
                )
                payload = {"written": [event["decision_id"]], "receipt": receipt}
            else:
                request = _json_arg(args.json)
                if set(request) == {"summary", "reason", "applicability", "evidence_ref"}:
                    if not all(str(value).strip() for value in request.values()):
                        raise ValueError("empty candidate field")
                    evidence = [{"ref": request["evidence_ref"], "revision": None,
                                 "sha256": None, "state": "unverified"}]
                    request = {
                        "body": {
                            "kind": "decision", "summary": request["summary"],
                            "situation": "Parent proposed a reusable decision at closeout.",
                            "action": request["summary"], "rationale": request["reason"],
                            "constraints": [], "applicability": request["applicability"],
                            "entities": [], "scope": "fleet", "evidence": evidence,
                            "sensitivity": "model_safe",
                            "approval": {"state": "self_reported",
                                         "authority_ref": request["evidence_ref"]},
                        },
                        "outcome": {"status": "pending", "note": "", "evidence": evidence},
                    }
                receipt = store.record(
                    {"request_id": str(uuid.uuid4()), "occurred_at": _now(), **request},
                    mcp=True,
                )
                payload = {"written": [receipt["decision_id"]]}
        finally:
            store.close()
    except RuntimeError as exc:
        if str(exc) == "EMBEDDING_UNAVAILABLE":
            return _fail(fail_kind, "EMBEDDING_UNAVAILABLE")
        return _fail(fail_kind)
    except Exception:
        return _fail(fail_kind)
    json.dump(payload, sys.stdout)
    sys.stdout.write("\n")
    if args.cmd in {"feedback", "closeout"} and isinstance(payload, dict) and payload.get("write") == "unavailable":
        # A write that wrote nothing is a failure the agent has to fix; the payload says what
        # (`need`/`fix`). `feedback` already exited 1 here, and closeout exiting 0 made the same
        # failure look like success.
        return 1
    return 0


def _closeout_item_ok(item: object) -> bool:
    """One outcome item: the documented keys, plus a verdict of its own.

    `helpful` is stored only when the item sets it. A successful status is not a vote.
    `effect`/`reason` go only with `helpful: false`."""
    required = {"id", "applied", "status", "note", "evidence_ref"}
    if not isinstance(item, dict) or not required <= set(item):
        return False
    if set(item) - required - {"helpful", "effect", "reason"}:
        return False
    helpful = item.get("helpful")
    if not (helpful is None or type(helpful) is bool):
        return False
    effect, reason = item.get("effect"), item.get("reason")
    if effect is None and reason is None:
        return True
    if helpful is not False:
        return False
    if effect is not None and (not isinstance(effect, str) or effect not in HELP_EFFECTS):
        return False
    return reason is None or isinstance(reason, str)


def _closeout(store: Store, body: dict) -> dict:
    if isinstance(body.get("closeout"), dict):
        body = body["closeout"]
    if set(body) != {"task_id", "outcomes"}:
        return {"written": [], "write": "unavailable"}
    task_id = body["task_id"]
    try:
        if str(uuid.UUID(task_id)) != task_id:
            return {"written": [], "write": "unavailable"}
    except (ValueError, TypeError, AttributeError):
        return {"written": [], "write": "unavailable"}
    outcomes = body.get("outcomes")
    if not isinstance(outcomes, list) or any(
        not _closeout_item_ok(item) for item in outcomes
    ):
        return {"written": [], "write": "unavailable"}
    ids = [item.get("id") for item in outcomes]
    if len(ids) != len(set(ids)):
        return {"written": [], "write": "unavailable"}
    not_applied = [item.get("id") for item in outcomes if item.get("applied") is not True]
    if not_applied:
        # The key is not decorative: an item asserts the decision was applied, and that assertion
        # becomes the link the tier reads. `applied: false` is a contradiction, so it is named
        # instead of reported as a bare refusal.
        return {
            "written": [],
            "write": "unavailable",
            "need": "applied: true",
            "fix": (f"a closeout item asserts the decision was applied: set applied true for "
                    f"{','.join(str(i) for i in not_applied)}, or record it with feedback if the task "
                    "only considered it"),
        }
    if any(
        item.get("status") not in {"success", "failed", "inconclusive"}
        or not str(item.get("note") or "").strip()
        or not str(item.get("evidence_ref") or "").strip()
        for item in outcomes
    ):
        return {"written": [], "write": "unavailable"}
    written: list[str] = []
    feedback: list[dict] = []
    try:
        for item in outcomes:
            # Helpful is optional. Success is the task result, not a usefulness vote.
            helpful = item.get("helpful")
            result = _outcome(store, task_id, item["id"], item["status"],
                              item["note"], item["evidence_ref"],
                              helpful=helpful, effect=item.get("effect") or None,
                              reason=item.get("reason") or None, require_link=True)
            written.extend(result["written"])
            feedback.append({"id": item["id"], "confidence": result["confidence"]})
    except MissingApplied as exc:
        return {
            "task_id": task_id,
            "written": written,
            "feedback": feedback,
            "write": "unavailable",
            "need": "applied_event_id",
            "fix": (f"this task has no applied event on {exc.decision_id}: record the receipt first "
                    "(`ledger_loop.py close <task_id> --applied <id>`, or append_event applied "
                    "with this task_id), then send the closeout again"),
        }
    except ValueError:
        return {
            "task_id": task_id,
            "written": written,
            "feedback": feedback,
            "write": "unavailable",
            "need": "reason",
            "fix": (f"the reason is limited to {REASON_WORDS} words and 160 characters; shorten it "
                    "and send the closeout again (the note may stay as long as the task needs)"),
        }
    except Exception:
        return {"task_id": task_id, "written": written, "feedback": feedback,
                "write": "unavailable"}
    return {"task_id": task_id, "written": written, "feedback": feedback}


class MissingApplied(Exception):
    """A closeout item claimed the decision was applied, but this task has no applied event on it."""

    def __init__(self, decision_id: str) -> None:
        super().__init__(decision_id)
        self.decision_id = decision_id


def _applied_event(store: Store, task_id: str, decision_id: str) -> str | None:
    """The applied event this task already has on this decision, if any (events.seq is append order).

    Read straight from the table, not from the get trace: a long trace is capped and would drop it."""
    rows = store.conn.execute(
        "select event_json from events "
        "where json_extract(event_json, '$.decision_id') = ? "
        "and json_extract(event_json, '$.event_type') = 'applied' "
        "order by seq desc",
        (decision_id,),
    ).fetchall()
    for row in rows:
        event = json.loads(row["event_json"])
        if (event.get("payload") or {}).get("task_id") == task_id:
            return event["event_id"]
    return None


def _reason_text(value: str) -> str:
    """A reason the outcome contract accepts, enforced exactly as `contracts._line` does.

    One line, at most REASON_WORDS words and 160 characters. Trimming here would silently store
    something the caller did not write, and a looser check would let the store reject the reason
    after this function had already accepted it."""
    if "\n" in value or "\r" in value:
        raise ValueError("reason")
    if len(value.split()) > REASON_WORDS or len(value) > 160:
        raise ValueError("reason")
    return value.strip() or "did not help"


def _reason_derived(value: str) -> str:
    """A reason derived from the note: the note is the caller's prose about the task, not a reason
    it supplied, so it is cut to the contract's limit instead of failing the whole observation."""
    return (" ".join(value.split()[:REASON_WORDS])[:160]).strip() or "did not help"


def _outcome(store: Store, task_id: str, decision_id: str, status: str, note: str,
             evidence_ref: str, *, helpful: bool | None = None, effect: str | None = None,
             reason: str | None = None, require_link: bool = False) -> dict:
    """Write this task's observation of one decision.

    The observation names the applied event it judges when the task already linked this decision
    (the receipt `close --applied` writes, and what the trust tier counts). `require_link` is for a
    caller that asserts the decision was applied: without the receipt the claim is unverifiable, so
    nothing is written. `applied_event_id` needs `helpful` (contracts.validate_outcome), so the two
    travel together: a caller with no judgement of its own cannot cite the link.

    The revision read and the confidence re-read are plumbing, and are recorded under
    `INTERNAL_ACTOR` so they do not read as the agent's own lookups."""
    rec = store.get({"decision_id": decision_id, "actor": INTERNAL_ACTOR}, mcp=True)["record"]
    linked = _applied_event(store, task_id, decision_id)
    # A verdict is only usable with the receipt it judges: the tier reads an outcome solely through
    # `applied_event_id`, and the loop's check demands that link for every applied id. An outcome
    # that simply records "this did not fit" (no `helpful`) stays an unlinked observation.
    if linked is None and (require_link or helpful is not None):
        raise MissingApplied(decision_id)
    payload: dict = {
        "status": status,
        "note": note[:500],
        "task_id": task_id,
        "evidence": [
            {
                "ref": evidence_ref,
                "revision": None,
                "sha256": None,
                "state": "unverified",
            }
        ],
    }
    if helpful is not None:
        payload["helpful"] = bool(helpful)
        if linked is not None:
            payload["applied_event_id"] = linked
    if payload.get("helpful") is False:
        payload["effect"] = effect or "not_helped"
        payload["reason"] = _reason_text(reason) if reason else _reason_derived(note)
    store.append_event(
        {
            "request_id": str(uuid.uuid4()),
            "decision_id": decision_id,
            "expected_revision": rec["revision"],
            "occurred_at": _now(),
            "event_type": "outcome",
            "payload": payload,
        },
        mcp=True,
    )
    updated = store.get({"decision_id": decision_id, "actor": INTERNAL_ACTOR}, mcp=True)["record"]
    return {"written": [decision_id], "confidence": updated["confidence"]}


if __name__ == "__main__":
    raise SystemExit(main())
