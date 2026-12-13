"""PR 3b: score-primary ranking (Astra). Recheck preference only on exact ties.

Property-style proofs through production ``build_inbox`` FULL + COMPACT pages
on a seeded live-shaped generator (hypothesis not installed). Fail-before on
``f8e769e3``; mutation restores the pre-score needs_recheck tier —
``scripts/mutate_inbox_pr3b.py``.
"""
from __future__ import annotations

import json
import random
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend import unified_issues  # noqa: E402
from backend.inbox_public import (  # noqa: E402
    scoped_public_id,
    validate_inbox_snapshot,
    wire_snapshot,
)
from backend.inbox_ranking import RANKING_VERSION  # noqa: E402
from inbox_prod_helpers import write_findings, write_tracker  # noqa: E402


def _public_ids(ranked, *, limit: int = 48) -> list[str]:
    return [scoped_public_id(row, limit=limit) for row in ranked]

_BAND_RANK = {"Critical": 3, "High": 2, "Medium": 1, "Low": 0}
_SEEDS = (7, 13, 42, 99, 256)


def _clock(hour=12) -> datetime:
    return datetime(2026, 12, 13, hour, 0, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _collector_finding(i: int, *, stale: str, delayed: str, first: str) -> dict:
    """Live Mini collector mix: ~1% Critical, ~2% High, mid Medium, rest Low."""
    if i < 7:
        impact, timeline, n = "functional_failure", 8, i
    elif i < 17:
        impact, timeline, n = "functional_failure", 3, i
    elif i < 85:
        impact, timeline, n = "functional_failure", 1, i
    elif i < 345:
        impact, timeline, n = "unknown_impact", 1, i
    else:
        impact, timeline, n = "unknown_impact", 0, i
    events = [
        {"outcome": "failure", "at": stale, "run_id": f"run-{n}-{k}"}
        for k in range(timeline)
    ]
    row = {
        "finding_key": f"col-{i:012x}",
        "owner_ref": "owner:agent-plugins",
        "status": "active",
        "kind": "failure",
        "impact_category": impact,
        "headline": f"issue-{i}",
        "event_timeline": events,
        "first_seen_at": first,
    }
    if i == 100:
        row["last_seen"] = delayed
    return row


def write_seeded_ranking_corpus(
    root: Path,
    *,
    seed: int,
    collectors: int = 120,
    rechecks: int = 80,
    extra_project: bool = False,
) -> Path:
    """Seeded generator: shuffle collectors + closed trackers before write.

    ``rechecks`` tracker rows classify as needs_recheck (verified_fixed, no
    verification). Under the pre-v2 sort tier they steal the hero.
    """
    rng = random.Random(seed)
    now = _clock()
    stale = _iso(now - timedelta(hours=30))
    delayed = _iso(now - timedelta(hours=8))
    first = _iso(now - timedelta(days=10))
    findings = [_collector_finding(i, stale=stale, delayed=delayed, first=first)
                for i in range(collectors)]
    if extra_project:
        # Lower-score noise in another project — filtered hero must ignore it.
        findings.append({
            "finding_key": "col-other-low",
            "owner_ref": "owner:other",
            "status": "active",
            "kind": "failure",
            "impact_category": "unknown_impact",
            "event_timeline": [],
            "first_seen_at": first,
        })
    rng.shuffle(findings)
    projects = {
        "agent-plugins": {"label": "Agent Plugins", "owners": ["owner:agent-plugins"]},
    }
    if extra_project:
        projects["other"] = {"label": "Other", "owners": ["owner:other"]}
    (root / "config.json").write_text(json.dumps({"projects": projects}))
    path = write_findings(root, findings)
    closed = [{"id": f"AGENT-{i}", "status": "verified_fixed"} for i in range(rechecks)]
    rng.shuffle(closed)
    write_tracker(root, "agent-plugins", "200", findings=closed, written=stale)
    return path


def _build(root: Path, findings: Path, **kwargs):
    return unified_issues.build_inbox(
        state_dir=root,
        findings_path=findings,
        config_path=root / "config.json",
        now=_clock(),
        **kwargs,
    )


def _assert_score_primary_invariants(self, inv: dict, full: dict, compact: dict) -> None:
    rows = inv["rows"]
    self.assertGreaterEqual(len(rows), 50)
    recheck_n = sum(1 for r in rows if r.get("needs_recheck"))
    self.assertGreater(recheck_n, 0, inv.get("disposition_counts"))
    max_score = max(r["score"] for r in rows)
    top = rows[0]
    self.assertEqual(top["score"], max_score, top)
    self.assertEqual(top["band"], "Critical", top)
    self.assertFalse(top.get("needs_recheck"), top)

    # Non-increasing score; band monotone (no higher band after lower).
    scores = [r["score"] for r in rows]
    self.assertEqual(scores, sorted(scores, reverse=True), scores[:40])
    floor = _BAND_RANK["Critical"]
    for r in rows:
        rank = _BAND_RANK[r["band"]]
        self.assertLessEqual(rank, floor, r)
        floor = min(floor, rank)

    # No lower-band needs_recheck before an actionable Critical.
    first_actionable_crit = next(
        (i for i, r in enumerate(rows)
         if r["band"] == "Critical" and not r.get("needs_recheck")),
        None,
    )
    first_lower_recheck = next(
        (i for i, r in enumerate(rows)
         if r.get("needs_recheck") and _BAND_RANK[r["band"]] < _BAND_RANK["Critical"]),
        None,
    )
    self.assertIsNotNone(first_actionable_crit)
    if first_lower_recheck is not None:
        self.assertLess(first_actionable_crit, first_lower_recheck)

    ranked = inv["_ranked"]
    public = _public_ids(ranked)
    for page, label in ((full, "full"), (compact, "compact")):
        body = page.get("structured") or page
        snap = validate_inbox_snapshot(wire_snapshot(body))
        self.assertEqual(snap.ranking_version, RANKING_VERSION, label)
        # .get so fail-before on pre-v2 tips yields AssertionError, not KeyError.
        self.assertEqual(body.get("ranking_version"), RANKING_VERSION, label)
        hero = body["hero"]
        self.assertIsNotNone(hero, label)
        self.assertEqual(hero["id"], public[0], (label, hero, public[0]))
        self.assertEqual(hero["score"], max_score, (label, hero))
        self.assertEqual(hero["band"], "Critical", (label, hero))
        self.assertEqual(body["band"], hero["band"], label)
        page_scores = [hero["score"]] + [r["score"] for r in body["rows"]]
        self.assertEqual(page_scores, sorted(page_scores, reverse=True), label)
        # Page rows continue the ranked sequence after hero — never reorder.
        # Compact wire shortens row ids to 24; hero stays at 48.
        row_limit = 24 if label == "compact" else 48
        expected_rows = _public_ids(ranked[1:1 + len(body["rows"])], limit=row_limit)
        self.assertEqual([r["id"] for r in body["rows"]], expected_rows, label)


class PropertyScorePrimaryRanking(unittest.TestCase):
    """Seeded corpus × permutations: score primary on FULL + COMPACT."""

    def test_seeded_live_shaped_invariants_across_permutations(self):
        sequences: dict[int, list[str]] = {}
        heroes: dict[int, str] = {}
        for seed in _SEEDS:
            with self.subTest(seed=seed):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    findings = write_seeded_ranking_corpus(
                        root, seed=seed, collectors=120, rechecks=80,
                    )
                    inv = _build(root, findings)
                    full = _build(root, findings, limit=10, format="full")
                    compact = _build(root, findings, limit=5, format="compact")
                    _assert_score_primary_invariants(self, inv, full, compact)
                    ids = _public_ids(inv["_ranked"])
                    # Deterministic rebuild within seed.
                    inv2 = _build(root, findings)
                    self.assertEqual(ids, _public_ids(inv2["_ranked"]))
                    sequences[seed] = ids
                    heroes[seed] = ids[0]
                    # Reverse-write permutation of the same findings → same IDs.
                    with tempfile.TemporaryDirectory() as td2:
                        root2 = Path(td2)
                        findings2 = write_seeded_ranking_corpus(
                            root2, seed=seed, collectors=120, rechecks=80,
                        )
                        blob = json.loads(findings2.read_text())
                        blob["findings"] = list(reversed(blob["findings"]))
                        findings2.write_text(json.dumps(blob))
                        inv_rev = _build(root2, findings2)
                        self.assertEqual(
                            ids,
                            _public_ids(inv_rev["_ranked"]),
                            f"seed={seed} reverse-write changed identity order",
                        )
        # Cross-seed identity equality: shuffle-only seeds share one public order.
        canonical = sequences[_SEEDS[0]]
        for seed, ids in sequences.items():
            self.assertEqual(ids, canonical, f"seed={seed} diverged from seed={_SEEDS[0]}")
            self.assertEqual(heroes[seed], heroes[_SEEDS[0]], seed)

    def test_pagination_cursors_preserve_global_score_order(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_seeded_ranking_corpus(root, seed=42, collectors=120, rechecks=80)
            inv = _build(root, findings)
            inv_ids = _public_ids(inv["_ranked"])
            page1 = _build(root, findings, limit=5, format="full")
            validate_inbox_snapshot(wire_snapshot(page1))
            self.assertEqual(page1["hero"]["id"], inv_ids[0])
            cur = page1.get("next_cursor") or page1["paging"]["cursor"]
            self.assertTrue(cur)
            page2 = _build(root, findings, limit=5, format="full", cursor=cur)
            validate_inbox_snapshot(wire_snapshot(page2))
            self.assertEqual(page2["snapshot_id"], page1["snapshot_id"])
            self.assertEqual(page2.get("ranking_version"), RANKING_VERSION)
            expected = inv_ids[:11]
            got = (
                [page1["hero"]["id"]]
                + [r["id"] for r in page1["rows"]]
                + [r["id"] for r in page2["rows"]]
            )
            self.assertEqual(got, expected)
            walked = [page1["hero"]["id"]] + [r["id"] for r in page1["rows"]]
            cursor = cur
            pages = 0
            while cursor and pages < 80:
                page = _build(root, findings, limit=5, format="full", cursor=cursor)
                walked.extend(r["id"] for r in page["rows"])
                cursor = page.get("next_cursor") or page["paging"].get("cursor")
                pages += 1
            self.assertEqual(walked, inv_ids)
            self.assertEqual(len(walked), len(set(walked)))

    def test_filtered_hero_is_max_score_in_scope(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_seeded_ranking_corpus(
                root, seed=13, collectors=60, rechecks=40, extra_project=True,
            )
            global_page = _build(root, findings, limit=8, format="full")
            scoped = _build(root, findings, project="other")
            page = _build(
                root, findings, project="other", limit=8, format="full",
            )
            validate_inbox_snapshot(wire_snapshot(page))
            self.assertTrue(scoped["_ranked"], "other project must surface rows")
            scoped_ids = _public_ids(scoped["_ranked"])
            max_score = max(r.score for r in scoped["_ranked"])
            self.assertEqual(page["hero"]["id"], scoped_ids[0])
            self.assertEqual(page["hero"]["score"], max_score)
            self.assertNotEqual(
                page["hero"]["id"],
                global_page["hero"]["id"],
                "scoped hero must not be the global winner when other wins its scope",
            )
            self.assertEqual(page.get("ranking_version"), RANKING_VERSION)
            self.assertEqual(page["projects"], ["other"])
            walked = [page["hero"]["id"]] + [r["id"] for r in page["rows"]]
            cursor = page.get("next_cursor") or page["paging"].get("cursor")
            while cursor:
                nxt = _build(
                    root, findings, project="other", limit=8, format="full", cursor=cursor,
                )
                walked.extend(r["id"] for r in nxt["rows"])
                cursor = nxt.get("next_cursor") or nxt["paging"].get("cursor")
            self.assertEqual(walked, scoped_ids)

    def test_exact_score_tie_prefers_needs_recheck(self):
        """Equal score: needs_recheck sorts before active (tie key only)."""
        from dataclasses import replace

        from backend.inbox_domain import TriageHint
        from backend.inbox_ranking import rank_inventory

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = _clock()
            at = _iso(now - timedelta(hours=1))
            first = _iso(now - timedelta(days=2))
            findings = [
                {
                    "finding_key": "tie-base",
                    "owner_ref": "owner:agent-plugins",
                    "status": "active",
                    "kind": "failure",
                    "impact_category": "unknown_impact",
                    "headline": "tie-base",
                    "event_timeline": [
                        {"outcome": "failure", "at": at, "run_id": "run-a"},
                    ],
                    "first_seen_at": first,
                },
            ]
            (root / "config.json").write_text(json.dumps({
                "projects": {
                    "agent-plugins": {
                        "label": "Agent Plugins",
                        "owners": ["owner:agent-plugins"],
                    },
                },
            }))
            path = write_findings(root, findings)
            inv = _build(root, path)
            base = inv["_ranked"][0].issue
            active = replace(
                base,
                identity=replace(base.identity, key="tie-active"),
                closure=replace(base.closure, triage_hint=TriageHint.ACTIVE),
            )
            recheck = replace(
                base,
                identity=replace(base.identity, key="tie-recheck"),
                closure=replace(
                    base.closure, triage_hint=TriageHint.NEEDS_RECHECK,
                ),
            )
            ranked = rank_inventory([active, recheck], now)
            self.assertEqual(len(ranked), 2)
            self.assertEqual(ranked[0].score, ranked[1].score)
            self.assertTrue(ranked[0].needs_recheck)
            self.assertFalse(ranked[1].needs_recheck)
            self.assertEqual(ranked[0].issue.identity.key, "tie-recheck")
            self.assertEqual(ranked[1].issue.identity.key, "tie-active")
            # Opposite input order must not flip the tie preference.
            ranked_rev = rank_inventory([recheck, active], now)
            self.assertEqual(
                [r.issue.identity.key for r in ranked_rev],
                ["tie-recheck", "tie-active"],
            )

class LiveShapedFirstGlance(unittest.TestCase):
    """Live Mini scale: 584 collectors + 425 rechecks (addendum criterion 1)."""

    def test_live_shaped_hero_is_actionable_critical(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            findings = write_seeded_ranking_corpus(
                root, seed=1, collectors=584, rechecks=425,
            )
            inv = _build(root, findings)
            full = _build(root, findings, limit=10, format="full")
            compact = _build(root, findings, limit=5, format="compact")
            _assert_score_primary_invariants(self, inv, full, compact)
            self.assertEqual(inv["disposition_counts"].get("needs_recheck"), 425)
            self.assertEqual(inv["rows"][0]["band"], "Critical")
            # First Critical sits at rank 1, not 426.
            first_crit = next(i for i, r in enumerate(inv["rows"]) if r["band"] == "Critical")
            self.assertEqual(first_crit, 0)


if __name__ == "__main__":
    unittest.main()
