#!/usr/bin/env python3
"""Generate committed synthetic/sanitized corpus fixtures (public).

Also accepts a private capture directory and emits redacted fixtures via the
allowlist redactor. Always runs the secret scan before writing.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from redact import assert_no_secrets, redact_document, write_redacted

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"


def _synthetic_inventory() -> None:
    root = FIXTURES / "inventory"
    # Three projects + scratch + sync cache + idless + ancestor sync decoy
    cases = {
        "agent-plugins/120.json": {
            "title": "agent-plugins 120",
            "tracking": {
                "project": "agent-plugins",
                "list_id": "120",
                "last_written_at": "2026-12-01T00:00:00Z",
                "plan": {"groups": [{"id": "g1", "status": "open", "finding_ids": ["OBS-1"]}]},
            },
            "findings": [
                {"id": "OBS-1", "title": "row", "status": "blocked", "created_at": "2026-11-01T00:00:00Z"},
                {"title": "idless", "status": "untested"},  # rejected
            ],
        },
        "ingpoc--like-minded-app/10.json": {
            "title": "likeminded",
            "tracking": {
                "project": "likeminded",
                "last_written_at": "2026-12-02T00:00:00Z",
                "plan": {"groups": []},
            },
            "findings": [{"id": "LM-1", "title": "lm", "status": "untested"}],
        },
        "ingpoc--bcl-e2e-scratch/1.json": {
            "title": "scratch",
            "tracking": {"project": "bcl-e2e-scratch"},
            "findings": [{"id": "SCR-1", "status": "untested"}],
        },
        "sync/cache.json": {
            "main_sha": "abc",
            "pull_requests": [{"number": 1, "url": "https://example.test/1"}],
        },
        # Decoy: parent named sync but not state-root sync/
        "other-sync-app/1.json": {
            "title": "not sync cache",
            "tracking": {"project": "other-sync-app", "last_written_at": "2026-12-01T00:00:00Z"},
            "findings": [{"id": "DEC-1", "status": "untested"}],
        },
    }
    for rel, data in cases.items():
        write_redacted(root / rel, data)


def _synthetic_ownership() -> None:
    root = FIXTURES / "ownership"
    write_redacted(root / "agent-plugins/100.json", {
        "tracking": {"project": "agent-plugins", "last_written_at": "2026-12-01T00:00:00Z"},
        "findings": [{"id": "SHARED", "status": "blocked"}],
    })
    write_redacted(root / "plugins/100.json", {
        "tracking": {"project": "plugins", "last_written_at": "2026-12-01T00:00:00Z", "list_id": "agent-plugins"},
        "findings": [{"id": "SHARED", "status": "untested"}],
        "title": "agent-plugins decoy title",
    })


def _synthetic_rollover() -> None:
    root = FIXTURES / "rollover"
    write_redacted(root / "agent-plugins/117.json", {
        "tracking": {
            "project": "agent-plugins",
            "last_written_at": "2026-12-01T00:00:00Z",
            "rollover": {},
        },
        "findings": [{"id": "ACU-07", "status": "blocked", "created_at": "2026-11-30T00:00:00Z"}],
    })
    # Authority winner id "99" is lower than competing "117" — write chronology wins.
    write_redacted(root / "agent-plugins/99.json", {
        "tracking": {
            "project": "agent-plugins",
            "last_written_at": "2026-12-10T00:00:00Z",
            "rollover": {"source_pr": "117", "unresolved_ids": []},
        },
        "findings": [{
            "id": "ACU-07",
            "status": "verified_fixed",
            "resolved_at": "2026-11-20T00:00:00Z",
            "verification_evidence": [{"outcome": "pass", "timestamp": "2026-11-20T00:00:00Z"}],
        }],
    })
    # Authority winner id "50" is lower than competing "100".
    write_redacted(root / "agent-plugins/50.json", {
        "tracking": {
            "project": "agent-plugins",
            "last_written_at": "2026-12-12T10:00:00Z",
            "rollover": {"source_pr": "100"},
        },
        "findings": [{"id": "OBS-R", "status": "in_progress"}],
    })
    write_redacted(root / "agent-plugins/100.json", {
        "tracking": {
            "project": "agent-plugins",
            "last_written_at": "2026-11-01T00:00:00Z",
            "merged": {"merged_at": "2026-11-15T00:00:00Z"},
        },
        "findings": [{
            "id": "OBS-R",
            "status": "verified_fixed",
            "verification_evidence": [{"outcome": "pass", "timestamp": "2026-11-10T00:00:00Z"}],
        }],
    })


def _synthetic_closure() -> None:
    root = FIXTURES / "closure"
    write_redacted(root / "agent-plugins/110.json", {
        "tracking": {"project": "agent-plugins", "last_written_at": "2026-12-10T00:00:00Z"},
        "findings": [
            {
                "id": "HYG-01",
                "status": "verified_fixed",
                "verification_evidence": [],
            },
            {
                "id": "AGENT-22",
                "status": "verified_fixed",
                "verification_evidence": [{"outcome": "inconclusive", "timestamp": "2026-11-14T10:30:44Z"}],
            },
            {
                "id": "AGENT-26",
                "status": "verified_fixed",
                "resolved_at": "2026-11-17T08:25:27Z",
                "verification_evidence": [{"outcome": "fixed", "timestamp": "2026-11-17T08:25:27Z"}],
            },
            {
                "id": "PARK-1",
                "status": "parked",
            },
        ],
    })


def _synthetic_coverage() -> None:
    root = FIXTURES / "coverage"
    write_redacted(root / "findings.json", {
        "generated_at": "2026-12-12T18:00:00Z",
        "findings": [{
            "finding_key": "col-coverage0001",
            "owner_ref": "owner:agent-plugins",
            "status": "active",
            "kind": "failure",
            "headline": "coverage fixture finding",
            "event_timeline": [{
                "event_at": "2026-12-12T17:30:00Z",
                "outcome": "failure",
                "safe_evidence": {"run_ref": "run-coverage-1", "classification": "error"},
            }],
        }],
        "collector_stats": {
            "samantha:voice.log": {"missing": 1, "read": False, "skipped": 0, "io_errors": 0},
            "agent-plugins:origin-ci": {"missing": 0, "read": True, "skipped": 3, "io_errors": 0, "last_event_at": "2026-12-12T17:00:00Z"},
            "bcl_events": {"missing": 0, "read": False, "skipped": 0, "io_errors": 2},
        },
        "coverage_details": {
            "samantha:voice.log": {"status": "missing", "missing": 1},
            "agent-plugins:origin-ci": {"status": "skipped", "skipped": 3, "dropped_rows": 3},
            "bcl_events": {"status": "io_error", "io_errors": 2},
        },
        "coverage_gaps": [
            {"source": "samantha:voice.log", "status": "missing"},
            {"source": "agent-plugins:origin-ci", "status": "skipped"},
            {"source": "bcl_events", "status": "io_error"},
        ],
    })


def generate_all() -> None:
    _synthetic_inventory()
    _synthetic_ownership()
    _synthetic_rollover()
    _synthetic_closure()
    _synthetic_coverage()
    # Secret scan over all fixtures
    for path in FIXTURES.rglob("*.json"):
        data = json.loads(path.read_text())
        assert_no_secrets(redact_document(data), path=str(path))
    print(f"generated fixtures under {FIXTURES}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-private", type=Path, default=None,
                        help="Optional private capture dir to redact into fixtures/")
    args = parser.parse_args()
    if args.from_private:
        src = args.from_private.expanduser()
        for path in src.rglob("*.json"):
            rel = path.relative_to(src)
            data = json.loads(path.read_text())
            write_redacted(FIXTURES / "from_private" / rel, data)
    generate_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
