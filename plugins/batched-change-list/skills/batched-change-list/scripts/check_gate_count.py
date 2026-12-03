#!/usr/bin/env python3
"""Report the authoritative BCL report gate count."""
import argparse
import json
import sys
from pathlib import Path

import render


def gate_count(data):
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise ValueError("tracker must contain a findings array")
    tracking = data.get("tracking", {})
    if not isinstance(tracking, dict):
        raise ValueError("tracker tracking must be an object")
    return render.report_gate_state(data["findings"], tracking)


def verified_gate_count(data):
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise ValueError("tracker must contain a findings array")
    tracking = data.get("tracking", {})
    if not isinstance(tracking, dict):
        raise ValueError("tracker tracking must be an object")
    fixed, threshold, _ = render.rollover_gate(data["findings"], tracking)
    return fixed, threshold, fixed >= threshold


def rollover_gate_count(data):
    fixed, threshold, _ = gate_count(data)
    threshold = max(threshold, render.WF.MERGE_PREVIOUS_PR_THRESHOLD)
    findings = data.get("findings") or []
    tracking = data.get("tracking") if isinstance(data.get("tracking"), dict) else {}
    met = fixed >= threshold or render.carried_block_releases_gate(findings, tracking)
    return fixed, threshold, met


def merge_gate_count(data):
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise ValueError("tracker must contain a findings array")
    tracking = data.get("tracking", {})
    if not isinstance(tracking, dict):
        raise ValueError("tracker tracking must be an object")
    return render.merge_gate(data["findings"], tracking)


def status_maps(data):
    findings = {}
    for item in data.get("findings") or []:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            findings[item["id"]] = item.get("status")
    lanes = {}
    plan = (data.get("tracking") or {}).get("plan") if isinstance(data.get("tracking"), dict) else {}
    groups = plan.get("groups") if isinstance(plan, dict) else []
    for group in groups or []:
        if isinstance(group, dict) and isinstance(group.get("id"), str):
            lanes[group["id"]] = group.get("status")
    return findings, lanes


def status_delta(findings, lanes, previous):
    """Change-only status. The first call stores a baseline and does not print the list."""
    if not isinstance(previous, dict):
        blocked = [identifier for identifier, status in findings.items() if status == "blocked"]
        payload = {"delta": False, "baseline": "saved", "findings": len(findings), "blocked": blocked}
        return payload, {"findings": dict(findings), "lanes": dict(lanes)}
    changes = []
    previous_findings = previous.get("findings") if isinstance(previous.get("findings"), dict) else {}
    previous_lanes = previous.get("lanes") if isinstance(previous.get("lanes"), dict) else {}
    for identifier, status in findings.items():
        if identifier not in previous_findings:
            changes.append({"id": identifier, "kind": "finding", "change": "added", "status": status})
        elif previous_findings[identifier] != status:
            changes.append({"id": identifier, "kind": "finding", "change": "status",
                            "from": previous_findings[identifier], "to": status})
    for identifier, status in previous_findings.items():
        if identifier not in findings:
            changes.append({"id": identifier, "kind": "finding", "change": "removed", "from": status})
    for identifier, status in lanes.items():
        if identifier not in previous_lanes:
            changes.append({"id": identifier, "kind": "lane", "change": "added", "status": status})
        elif previous_lanes[identifier] != status:
            changes.append({"id": identifier, "kind": "lane", "change": "status",
                            "from": previous_lanes[identifier], "to": status})
    for identifier, status in previous_lanes.items():
        if identifier not in lanes:
            changes.append({"id": identifier, "kind": "lane", "change": "removed", "from": status})
    blocked = [identifier for identifier, status in findings.items() if status == "blocked"]
    payload = {"delta": True, "changed": changes, "blocked": blocked}
    return payload, {"findings": dict(findings), "lanes": dict(lanes)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path, help="live BCL tracker JSON")
    args = parser.parse_args(argv)
    try:
        data = json.loads(args.data.read_text(encoding="utf-8"))
        fixed, threshold, met = merge_gate_count(data)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"FAIL: {error}; fix: provide a valid live tracker and rerun the gate count", file=sys.stderr)
        return 1
    print(f"Merge gate: {fixed} of {threshold}; met={str(met).lower()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
