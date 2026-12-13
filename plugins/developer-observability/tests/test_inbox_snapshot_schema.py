"""Public Inbox snapshot wire-contract tests (PR 3a).

Validates the fixture against inbox_public.validate_inbox_snapshot; rejects
unknown fields, missing required fields, wrong types, bad band/state words,
and BCL fields when bcl_available is false. Does not wire server or viewer.
"""
from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
sys.path.insert(0, str(RUNTIME))

from backend.inbox_public import (  # noqa: E402
    INBOX_BANDS,
    INBOX_FLAGS,
    INBOX_STATES,
    SCHEMA_VERSION,
    InboxPublicError,
    inbox_snapshot_schema_path,
    load_inbox_snapshot_schema,
    snapshot_flag_words,
    snapshot_state_words,
    validate_inbox_snapshot,
)
from backend.inbox_ranking import RANKING_VERSION  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "inbox" / "snapshot_public_v1.json"


def _load_fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class FixtureValidates(unittest.TestCase):
    def test_fixture_validates(self):
        snap = validate_inbox_snapshot(_load_fixture())
        self.assertEqual(snap.schema_version, SCHEMA_VERSION)
        self.assertEqual(snap.ranking_version, RANKING_VERSION)
        self.assertEqual(snap.kind, "inbox_page")
        self.assertEqual(snap.band, "Critical")
        self.assertIsNotNone(snap.hero)
        self.assertEqual(snap.hero.flag, "New")
        self.assertEqual(len(snap.rows), 4)
        self.assertEqual(snap.rows[0].flag, "Regressed")
        self.assertEqual(len(snap.timeline), 7)
        self.assertTrue(snap.coverage.stale)
        self.assertTrue(snap.bcl_available)
        self.assertEqual(set(snap.projects), {"agent-plugins", "likeminded", "sample-alpha"})

    def test_schema_json_sidecar_readable(self):
        path = inbox_snapshot_schema_path()
        self.assertTrue(path.is_file(), path)
        schema = load_inbox_snapshot_schema()
        self.assertEqual(schema["properties"]["schema_version"]["const"], SCHEMA_VERSION)
        self.assertEqual(schema["properties"]["ranking_version"]["const"], RANKING_VERSION)
        # Optional on closed v1 (cached payloads); still listed as a property.
        self.assertNotIn("ranking_version", schema["required"])
        self.assertIn("ranking_version", schema["properties"])
        self.assertEqual(
            set(schema["$defs"]["state"]["enum"]),
            set(INBOX_STATES),
        )
        self.assertEqual(
            set(schema["$defs"]["flag"]["oneOf"][1]["enum"]),
            set(INBOX_FLAGS),
        )
        self.assertEqual(set(schema["$defs"]["band"]["enum"]), set(INBOX_BANDS))


class StateAndFlagVocabulary(unittest.TestCase):
    def test_state_words_exact(self):
        self.assertEqual(
            snapshot_state_words(),
            frozenset({
                "Active",
                "Needs recheck",
                "Needs decision",
                "Verifying",
                "Resolved",
            }),
        )
        self.assertEqual(INBOX_STATES, snapshot_state_words())

    def test_flag_words_exact(self):
        self.assertEqual(snapshot_flag_words(), frozenset({"New", "Regressed"}))
        self.assertEqual(INBOX_FLAGS, snapshot_flag_words())


class NegativeCases(unittest.TestCase):
    def test_unknown_field_rejected(self):
        raw = _load_fixture()
        raw["extra_secret"] = "nope"
        with self.assertRaises(InboxPublicError) as ctx:
            validate_inbox_snapshot(raw)
        self.assertIn("unknown_field", str(ctx.exception))

    def test_missing_required_field_rejected(self):
        raw = _load_fixture()
        del raw["snapshot_id"]
        with self.assertRaises(InboxPublicError) as ctx:
            validate_inbox_snapshot(raw)
        self.assertIn("missing_field", str(ctx.exception))

    def test_wrong_ranking_version_rejected(self):
        raw = _load_fixture()
        raw["ranking_version"] = "inbox-priority-v1"
        with self.assertRaises(InboxPublicError) as ctx:
            validate_inbox_snapshot(raw)
        self.assertEqual(str(ctx.exception), "invalid_ranking_version")

    def test_missing_ranking_version_accepted_on_v1(self):
        """Cached v1 payloads without ranking_version must still validate."""
        raw = _load_fixture()
        del raw["ranking_version"]
        snap = validate_inbox_snapshot(raw)
        self.assertEqual(snap.ranking_version, RANKING_VERSION)

    def test_wrong_type_rejected(self):
        raw = _load_fixture()
        raw["counts"]["new"]["value"] = "2"
        with self.assertRaises(InboxPublicError):
            validate_inbox_snapshot(raw)

    def test_bad_band_rejected(self):
        raw = _load_fixture()
        raw["band"] = "Urgent"
        raw["hero"]["band"] = "Urgent"
        with self.assertRaises(InboxPublicError) as ctx:
            validate_inbox_snapshot(raw)
        self.assertEqual(str(ctx.exception), "invalid_band")

    def test_bad_state_word_rejected(self):
        raw = _load_fixture()
        raw["rows"][0]["state"] = "Blocked"
        with self.assertRaises(InboxPublicError) as ctx:
            validate_inbox_snapshot(raw)
        self.assertEqual(str(ctx.exception), "invalid_state")

    def test_bad_flag_word_rejected(self):
        raw = _load_fixture()
        raw["rows"][0]["flag"] = "Fresh"
        with self.assertRaises(InboxPublicError) as ctx:
            validate_inbox_snapshot(raw)
        self.assertEqual(str(ctx.exception), "invalid_flag")

    def test_bcl_fields_when_absent_rejected(self):
        raw = _load_fixture()
        raw["bcl_available"] = False
        # Hero still carries a BCL object → must reject.
        self.assertIsInstance(raw["hero"]["bcl"], dict)
        with self.assertRaises(InboxPublicError) as ctx:
            validate_inbox_snapshot(raw)
        self.assertEqual(str(ctx.exception), "bcl_fields_when_absent")

    def test_bcl_off_payload_valid_when_null(self):
        raw = _load_fixture()
        raw["bcl_available"] = False
        raw["hero"]["bcl"] = None
        for row in raw["rows"]:
            row["bcl"] = None
        snap = validate_inbox_snapshot(raw)
        self.assertFalse(snap.bcl_available)
        self.assertIsNone(snap.hero.bcl)
        self.assertTrue(all(row.bcl is None for row in snap.rows))

    def test_row_unknown_field_rejected(self):
        raw = _load_fixture()
        raw["rows"][0]["command_output"] = "secret"
        with self.assertRaises(InboxPublicError) as ctx:
            validate_inbox_snapshot(raw)
        self.assertIn("unknown_field", str(ctx.exception))

    def test_timeline_wrong_length_rejected(self):
        raw = _load_fixture()
        raw["timeline"] = raw["timeline"][:6]
        with self.assertRaises(InboxPublicError) as ctx:
            validate_inbox_snapshot(raw)
        self.assertEqual(str(ctx.exception), "invalid_timeline")


class SchemaConstantsMutationSurface(unittest.TestCase):
    """Anchors used by mutation fail-before: editing INBOX_STATES must fail tests."""

    def test_states_constant_matches_contract(self):
        # Intentionally asserts the production constant — mutate inbox_public.py to break.
        self.assertEqual(
            INBOX_STATES,
            frozenset({
                "Active",
                "Needs recheck",
                "Needs decision",
                "Verifying",
                "Resolved",
            }),
        )

    def test_deep_copy_fixture_still_valid(self):
        raw = copy.deepcopy(_load_fixture())
        validate_inbox_snapshot(raw)


if __name__ == "__main__":
    unittest.main()
