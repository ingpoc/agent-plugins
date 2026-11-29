"""Bounded read-side projection of BCL direct hotfix receipts."""
import re

from .finding_text import redact
from .round_view import _iter_trackers, _latest_tracker_key


ID = re.compile(r"HF-[0-9a-f]{24}")
SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
PR = re.compile(r"https://(?:github\.com/|cursor\.com/codebase/)[\w.-]+/[\w.-]+/pull/\d+")
FACETS = ("verification", "authority", "rollover")
NEXT = {
    "planned": "Record candidate verification",
    "verified": "Record owner authorization for this revision",
    "authorized": "Merge the authorized revision",
    "merged": "Register the rollover successor",
    "rollover_registered": "Publish and verify the successor viewer",
    "complete": None,
}


def _object(value):
    return value if isinstance(value, dict) else {}


def _match(pattern, value):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _records(tracking):
    rows = tracking.get("hotfix_history")
    if isinstance(rows, list):
        for row in reversed(rows):
            if isinstance(row, dict) and row.get("mode") == "direct" and _match(ID, row.get("id")):
                yield row


def _summary(row, tracking):
    phase = row.get("phase")
    phase = phase if isinstance(phase, str) and phase in NEXT else "unknown"
    verification = _object(row.get("verification"))
    merged = _object(row.get("merge"))
    successor = _object(row.get("successor"))
    rollover = _object(tracking.get("rollover"))
    carried = rollover.get("unresolved_ids")
    parked = _object(tracking.get("parked")).get("count")
    bound = rollover.get("source_hotfix_id") == row["id"]
    return {
        "id": row["id"], "title": redact(row.get("title"), 120), "phase": phase,
        "source_pr": _match(PR, row.get("pr_url")),
        "head": _match(SHA, verification.get("head")) or _match(SHA, row.get("base_head")),
        "verification": "recorded" if _match(SHA, verification.get("head")) else "pending",
        "merge_commit": _match(SHA, merged.get("commit_sha")),
        "successor_pr": _match(PR, successor.get("url")),
        "carried_count": len(carried) if bound and isinstance(carried, list) else None,
        "parked_count": parked if bound and type(parked) is int and parked >= 0 else None,
        "next_action": NEXT.get(phase, "Check the BCL tracker"),
    }


def latest_hotfix(tracking):
    row = next(_records(tracking), None)
    return _summary(row, tracking) if row is not None else None


def build_hotfix(project, pr="current", hotfix_id=None, facet=None, state_dir=None):
    if (hotfix_id is None) != (facet is None) or (facet is not None and facet not in FACETS):
        raise ValueError("invalid_hotfix_request")
    if hotfix_id is not None and not _match(ID, hotfix_id):
        raise ValueError("invalid_hotfix_request")
    trackers = list(_iter_trackers(project, state_dir))
    if pr not in (None, "", "current"):
        trackers = [item for item in trackers if str(item[2]) == str(pr).lstrip("#")]
    if not trackers:
        return {"hotfix": None, "status": "tracker_unavailable"}
    _, tracker, number = max(trackers, key=_latest_tracker_key)
    tracking = _object(tracker.get("tracking"))
    if hotfix_id is None:
        return {"pr": number, "hotfix": latest_hotfix(tracking)}
    row = next((row for row in _records(tracking) if row["id"] == hotfix_id), None)
    if row is None:
        return {"hotfix": None, "status": "hotfix_not_found"}
    if facet == "rollover":
        summary = _summary(row, tracking)
        detail = {key: summary[key] for key in ("merge_commit", "successor_pr", "carried_count", "parked_count")}
    else:
        receipt = _object(row.get(facet))
        fields = ("verifier", "focused_ref", "suite_ref") if facet == "verification" else ("owner", "decision_ref")
        detail = {key: redact(receipt[key], 160) for key in fields if isinstance(receipt.get(key), str)}
        if facet == "authority" and isinstance(receipt.get("actions"), list):
            detail["actions"] = [action for action in ("merge", "rollover", "override_gate")
                                 if action in receipt["actions"]]
    return {"pr": number, "hotfix_id": hotfix_id, "facet": facet, "detail": detail}
