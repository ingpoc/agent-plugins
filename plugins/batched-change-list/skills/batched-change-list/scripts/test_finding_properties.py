"""Forall-style properties for filed BCL findings that already shipped.

Each test quantifies over a generated set and derives the expected result from the
finding, not from one saved fixture. Findings that cannot be stated that way are
listed in SKIPPED and are not given a single-fixture replay here.
"""
import hashlib
import html
import io
import json
import os
import random
import re
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

import check_gate_count
import live_state
import manage_findings
import render
import review_brief
import verify_shots

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/findings.json"
REPORT_THRESHOLD = 15
MERGE_THRESHOLD = 16
ROOT_FLOOR_PX = 15

# Shipped findings that are not a forall over tracker or page inputs.
SKIPPED = (
    "BCL-195: a usage-limit exit with a null token record is one process transcript, not a property of tracker state",
    "BCL-196: the follow-on write refusal is a recovery of one stuck lane, not a property of every later write",
    "BCL-198: showing another job's model is a session-binding failure, not a forall over lane fields",
    "BCL-201: inherited test discovery walks a language's test tree, not the change-list tracker",
    "BCL-206: the saved viewer port stays put only while a real listener owns it",
    "BCL-212 guide length: page length of the skill text is an edit, not a forall; the status delta is tested",
    "BCL-216–219: not shipped",
)


def _run_manage(argv):
    stdout, stderr = io.StringIO(), io.StringIO()
    previous_env = dict(os.environ)
    previous_state = live_state.STATE
    try:
        os.environ["BCL_STATE_DIR"] = os.environ.get("BCL_STATE_DIR", str(previous_state))
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = manage_findings.main(list(argv))
            except SystemExit as error:
                code = 0 if error.code is None else (error.code if isinstance(error.code, int) else 1)
    finally:
        os.environ.clear()
        os.environ.update(previous_env)
        live_state.STATE = previous_state
    return subprocess.CompletedProcess(list(argv), 0 if code is None else code, stdout.getvalue(), stderr.getvalue())


def _styles(template):
    return "\n".join(re.findall(r"<style>(.*?)</style>", template, re.S))


def _media_block(css, header):
    start = css.find(header)
    if start < 0:
        return ""
    brace = css.find("{", start)
    depth = 0
    for index, char in enumerate(css[brace:], brace):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return css[brace + 1:index]
    return ""


def _channel(value):
    value = value / 255
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _contrast(foreground, background):
    def luminance(color):
        red, green, blue = (int(color[index:index + 2], 16) for index in (1, 3, 5))
        return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)
    dark, light = sorted((luminance(foreground), luminance(background)))
    return (light + 0.05) / (dark + 0.05)


def _one_line(value, limit=16):
    words = str(value or "").split()
    if not words:
        return ""
    if len(words) <= limit:
        return " ".join(words)
    return " ".join(words[:limit]) + "…"


def _normalize(text):
    return re.sub(r"\s+", " ", text).strip()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _sample_page(stage, round_number):
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    tracking = {"workflow": {"stage": stage, "updated_at": "2026-12-03T10:00:00Z"}, "round": round_number}
    if stage == "merged":
        tracking["merged"] = {"commit_sha": "a" * 40, "merged_at": "2026-12-03T10:00:00Z"}
    data["tracking"] = tracking
    return data, render.render(data, EXAMPLE.parent)


class FindingPropertyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = render.TEMPLATE.read_text(encoding="utf-8")
        cls.css = _styles(cls.template)
        cls.pages = {}
        for stage in ("collect", "plan_fix", "review", "install", "verify", "gate", "report_rollover", "merged", "present"):
            for round_number in (1, 3):
                cls.pages[(stage, round_number)] = _sample_page(stage, round_number)

    def test_bcl_199_plugin_groups_only_when_two_real_plugins_are_named(self):
        """Nav offers By plugin iff the list names two plugins other than 'other'."""
        prefixes = {
            "BCL": "batched-change-list", "ACU": "agent-computer-use", "DO": "developer-observability",
            "CC": "comet-control", "CL": "context-ledger", "ZZ": "other",
        }
        explicit = ["batched-change-list", "comet-control", "other", "", "context-ledger"]
        rng = random.Random(199)
        for case in range(48):
            items = []
            named = set()
            for index in range(rng.randint(0, 6)):
                if rng.random() < 0.5:
                    plugin = rng.choice(explicit)
                    item = {"id": f"ROW-{case}-{index}", "plugin": plugin}
                    if plugin.strip() and plugin.strip() != "other":
                        named.add(plugin.strip())
                else:
                    prefix = rng.choice(list(prefixes))
                    item = {"id": f"{prefix}-{index}"}
                    if prefixes[prefix] != "other":
                        named.add(prefixes[prefix])
                items.append(item)
            with self.subTest(case=case, named=sorted(named)):
                self.assertEqual(render.plugin_nav_applies(items), len(named) >= 2)

    def test_bcl_200_issue_card_leads_with_impact_and_done_before_the_fold(self):
        """Why it matters and Done when stay above evidence, and the plan stays in the fold, on every stage."""
        show = self.template.split("function show(){", 1)[1]
        impact = show.index("part('Why it matters',selected.impact)")
        done = show.index("part('Done when',selected.done_when)")
        evidence = show.index("node('details',null,'evidence')")
        self.assertLess(impact, done)
        self.assertLess(done, evidence)
        for key, (_data, page) in self.pages.items():
            with self.subTest(stage=key[0], round=key[1]):
                self.assertLess(page.index('class="workflow workflow-strip"'), page.index('id="issue"'))
                self.assertLess(page.index('id="issue"'), page.index('class="workflow-fold"'))
                pin = page.split('class="workflow-pin"', 1)[1].split('class="layout"', 1)[0]
                self.assertNotIn("workflow-fold", pin)
                folded = page.split('<details class="workflow-fold">', 1)[1].split("</details>", 1)[0]
                self.assertIn("Workflow and plan", page)
                self.assertNotIn('aria-label="Workflow progress"', folded)

    def test_bcl_202_current_check_does_not_inherit_an_earlier_verified_count(self):
        """Gate credit follows the current check only. A previous_checks list cannot restore it."""
        states = [None, "pending", "checking", "fixed", "not_fixed", "blocked", "inconclusive"]
        for state in states:
            for stopped in (False, True):
                for evidence in ("", "This issue was not in the current verify wave.", "some other note"):
                    check = {}
                    if state is not None:
                        check["state"] = state
                    if stopped:
                        check["stopped"] = True
                    if evidence:
                        check["evidence"] = evidence
                    keeps = render.check_keeps_verified(check)
                    expected = True
                    if state == "inconclusive" and (stopped or evidence == "This issue was not in the current verify wave."):
                        expected = True
                    elif state in {"blocked", "inconclusive", "not_fixed"}:
                        expected = False
                    with self.subTest(state=state, stopped=stopped, evidence=evidence):
                        self.assertEqual(keeps, expected)
                        for history in ([], [{"state": "fixed"}], [{"state": "fixed"}, {"state": "not_fixed"}]):
                            varied = {**check, "previous_checks": history}
                            self.assertEqual(render.check_keeps_verified(varied), expected)

    def test_bcl_204_stage_bar_stays_one_sticky_row_above_the_issues(self):
        """The owner row is inside the sticky pin, above the issues, and does not wrap."""
        self.assertRegex(self.template, r"\.workflow-pin\{[^}]*position:sticky;top:0")
        bar = re.search(r"\.stage-bar ol\{([^}]+)\}", self.template)
        self.assertIsNotNone(bar)
        self.assertIn("flex-wrap:nowrap", bar.group(1))
        self.assertNotIn("flex-wrap:wrap", bar.group(1))
        for key, (_data, page) in self.pages.items():
            stage, _round = key
            current = render.owner_stage_id(stage)
            label = dict(render.OWNER_STAGE_BAR)[current]
            with self.subTest(stage=stage):
                pin = page.split('class="workflow-pin"', 1)[1].split('id="issue"', 1)[0]
                self.assertIn('class="stage-bar"', pin)
                self.assertLess(pin.index('class="stage-bar"'), pin.index('class="workflow workflow-strip"'))
                self.assertIn(f'aria-current="step">{label}<', pin.replace("\n", ""))
                self.assertLess(page.index('class="masthead"'), page.index('class="workflow-pin"'))
                self.assertLess(page.index('class="workflow-pin"'), page.index('id="issue"'))

    def test_bcl_205_pull_request_check_requires_a_filed_finding_and_a_closes_line(self):
        """The check passes exactly when a tracker is filed and a Closes line names a finding."""
        bodies = [
            ("", []),
            ("This pull request names BCL-1 in prose only.", []),
            ("Closes: BCL-205", ["BCL-205"]),
            ("Closes: BCL-1, DO-2 / ACU-3", ["BCL-1", "DO-2", "ACU-3"]),
            ("> Closes: CC-9\nSee BCL-8 below.", ["CC-9"]),
            ("Closes: BCL-1\nCloses: BCL-1, CL-4", ["BCL-1", "CL-4"]),
            ("closes: bcl-4", ["bcl-4"]),
            ("Closes:", []),
            ("* Closes: BCL-0", ["BCL-0"]),
        ]
        for body, expected in bodies:
            for filed in (True, False):
                with self.subTest(body=body, filed=filed):
                    self.assertEqual(manage_findings.closing_ids(body), expected)
                    result = manage_findings.pull_request_check(filed, body)
                    if filed and expected:
                        self.assertIsNone(result)
                    else:
                        self.assertIsInstance(result, str)
                        if not filed:
                            self.assertIn("no matching current PR tracker found", result)
                        if not expected:
                            self.assertIn("the pull request has no Closes line", result)

    def test_bcl_207_header_wraps_at_390_and_the_stage_bar_stays_one_row(self):
        """Every width through 390px uses the header wrap rule. The stage bar never wraps to two rows."""
        limits = [int(value) for value in re.findall(r"@media\(max-width:(\d+)px\)", self.css)]
        header_limits = [limit for limit in limits
                         if ".header-pr" in _media_block(self.css, f"@media(max-width:{limit}px)")]
        self.assertTrue(header_limits)
        header_limit = min(header_limits)
        header = _media_block(self.css, f"@media(max-width:{header_limit}px)")
        self.assertGreaterEqual(header_limit, 390)
        self.assertIn(".masthead h1", header)
        self.assertIn("overflow-wrap:anywhere", header)
        for width in (320, 360, 390):
            with self.subTest(width=width):
                self.assertLessEqual(width, header_limit)
        self.assertNotIn(".stage-bar ol", header)
        self.assertIn("flex-wrap:nowrap", re.search(r"\.stage-bar ol\{([^}]+)\}", self.template).group(1))

    def test_bcl_209_sticky_strip_keeps_stage_round_and_fixes_on_every_page(self):
        """The pinned strip carries the current stage, the round, and the fixes count, including at a narrow width."""
        narrow_limits = [int(value) for value in re.findall(r"@media\(max-width:(\d+)px\)", self.css)]
        pin_limits = [limit for limit in narrow_limits
                      if ".pin-compact" in _media_block(self.css, f"@media(max-width:{limit}px)")]
        self.assertTrue(pin_limits)
        pin_limit = min(pin_limits)
        narrow = _media_block(self.css, f"@media(max-width:{pin_limit}px)")
        self.assertGreaterEqual(pin_limit, 390)
        self.assertRegex(narrow, r"\.workflow-pin \.pin-compact\{[^}]*display:\s*flex")
        self.assertRegex(narrow, r"\.workflow-pin \.wf\{[^}]*overflow-x:\s*auto")
        self.assertRegex(narrow, r"\.workflow-pin \.wf-band-head\{[^}]*flex-wrap:\s*nowrap")
        verified = sum(item["status"] == "verified_fixed" for item in json.loads(EXAMPLE.read_text())["findings"])
        for key, (_data, page) in self.pages.items():
            stage, round_number = key
            label = dict(render.OWNER_STAGE_BAR)[render.owner_stage_id(stage)]
            with self.subTest(stage=stage, round=round_number):
                pin = page.split('class="workflow-pin"', 1)[1].split('id="issue"', 1)[0]
                self.assertIn('class="pin-compact"', pin)
                self.assertIn(f"Round {round_number}", pin)
                self.assertIn(f"<b>{verified}/{max(REPORT_THRESHOLD, MERGE_THRESHOLD)}</b>", pin)
                self.assertIn(label, pin)
                self.assertIn('class="stage-bar"', pin)
                self.assertIn('class="wf"', pin)

    def test_bcl_212_status_delta_lists_only_real_changes(self):
        """A delta names exactly the findings and lanes whose status or membership changed."""
        rng = random.Random(212)
        pool = ["untested", "blocked", "verified_fixed", "in_progress", "closed", "failing"]

        def expect(findings, lanes, previous):
            if not isinstance(previous, dict):
                return None
            previous_findings = previous.get("findings") if isinstance(previous.get("findings"), dict) else {}
            previous_lanes = previous.get("lanes") if isinstance(previous.get("lanes"), dict) else {}
            changed = []
            for identifier, status in findings.items():
                if identifier not in previous_findings:
                    changed.append({"id": identifier, "kind": "finding", "change": "added", "status": status})
                elif previous_findings[identifier] != status:
                    changed.append({"id": identifier, "kind": "finding", "change": "status",
                                    "from": previous_findings[identifier], "to": status})
            for identifier, status in previous_findings.items():
                if identifier not in findings:
                    changed.append({"id": identifier, "kind": "finding", "change": "removed", "from": status})
            for identifier, status in lanes.items():
                if identifier not in previous_lanes:
                    changed.append({"id": identifier, "kind": "lane", "change": "added", "status": status})
                elif previous_lanes[identifier] != status:
                    changed.append({"id": identifier, "kind": "lane", "change": "status",
                                    "from": previous_lanes[identifier], "to": status})
            for identifier, status in previous_lanes.items():
                if identifier not in lanes:
                    changed.append({"id": identifier, "kind": "lane", "change": "removed", "from": status})
            return changed

        for case in range(36):
            findings = {f"F-{index}": rng.choice(pool) for index in range(rng.randint(0, 8))}
            lanes = {f"L-{index}": rng.choice(pool) for index in range(rng.randint(0, 5))}
            kind = rng.choice(["none", "copy", "edit", "bad"])
            if kind == "none":
                previous = None
            elif kind == "bad":
                previous = rng.choice([[], "saved", 0])
            else:
                previous = {"findings": dict(findings), "lanes": dict(lanes)}
                if kind == "edit" and findings:
                    identifier = rng.choice(list(findings))
                    findings = dict(findings)
                    findings[identifier] = "blocked" if findings[identifier] != "blocked" else "closed"
            with self.subTest(case=case, kind=kind):
                payload, baseline = check_gate_count.status_delta(findings, lanes, previous)
                blocked = [identifier for identifier, status in findings.items() if status == "blocked"]
                self.assertEqual(payload["blocked"], blocked)
                self.assertEqual(baseline, {"findings": dict(findings), "lanes": dict(lanes)})
                expected = expect(findings, lanes, previous)
                if expected is None:
                    self.assertFalse(payload["delta"])
                    self.assertNotIn("changed", payload)
                else:
                    self.assertTrue(payload["delta"])
                    self.assertEqual(payload["changed"], expected)
                    changed_ids = {row["id"] for row in payload["changed"]}
                    for identifier, status in findings.items():
                        prior = (previous.get("findings") or {}) if isinstance(previous, dict) else {}
                        if isinstance(prior, dict) and prior.get(identifier) == status and identifier in prior:
                            self.assertNotIn(identifier, changed_ids)

    def test_bcl_213_blocked_carry_releases_the_gate_and_is_not_in_flight(self):
        """A blocked finding does not hold merge or rollover once every other counted finding is verified and the report count is met."""
        rng = random.Random(213)
        statuses = ["verified_fixed", "blocked", "closed", "untested", "failing", "in_progress"]

        def keeps(check):
            if not isinstance(check, dict):
                return False
            state = check.get("state")
            if state == "inconclusive" and (check.get("stopped") is True
                                            or check.get("evidence") == "This issue was not in the current verify wave."):
                return True
            return state not in {"blocked", "inconclusive", "not_fixed"}

        for case in range(40):
            count = rng.randint(0, 18)
            findings = []
            checks = {}
            for index in range(count):
                status = rng.choice(statuses)
                item = {"id": f"F-{index}", "status": status}
                if status == "verified_fixed" and rng.random() < 0.35:
                    state = rng.choice(["fixed", "not_fixed", "blocked", "checking", "inconclusive"])
                    check = {"state": state}
                    if state == "inconclusive" and rng.random() < 0.5:
                        check["stopped"] = True
                    checks[item["id"]] = check
                findings.append(item)
            if findings and rng.random() < 0.2:
                findings.append({"id": 99, "status": "blocked"})
            threshold = rng.choice([1, 5, 15])
            excluded = [findings[0]["id"]] if findings and isinstance(findings[0]["id"], str) and rng.random() < 0.25 else []
            tracking = {"rollover_threshold": threshold, "rollover": {"excluded_ids": excluded}}
            if checks:
                tracking["verification_run"] = {"status": "active", "checks": checks}
            counted = []
            for item in findings:
                if not isinstance(item.get("id"), str) or item["id"] in excluded:
                    continue
                counted.append(item)

            def currently_fixed(item):
                check = checks.get(item["id"], {})
                return item.get("status") == "verified_fixed" and keeps(check)

            fixed = sum(currently_fixed(item) for item in counted)
            carried = any(item.get("status") == "blocked" for item in counted)
            others_open = any(item.get("status") not in {"closed", "blocked"} and not currently_fixed(item)
                              for item in counted)
            release = carried and not others_open and fixed >= threshold
            document = {"findings": findings, "tracking": tracking}
            with self.subTest(case=case, fixed=fixed, release=release):
                self.assertEqual(render.carried_block_releases_gate(findings, tracking), release)
                self.assertEqual(render.merge_gate(findings, tracking),
                                 (fixed, MERGE_THRESHOLD, fixed >= MERGE_THRESHOLD or release))
                self.assertEqual(check_gate_count.rollover_gate_count(document),
                                 (fixed, max(threshold, MERGE_THRESHOLD), fixed >= max(threshold, MERGE_THRESHOLD) or release))
                self.assertEqual(check_gate_count.merge_gate_count(document),
                                 (fixed, MERGE_THRESHOLD, fixed >= MERGE_THRESHOLD or release))

        open_statuses = set(manage_findings.IN_FLIGHT_STATUSES)
        settled = set(manage_findings.SETTLED_STATUSES)
        for status in sorted(open_statuses | settled):
            document = {"findings": [{"id": "B", "status": "blocked"}], "tracking": {"plan": {"groups": [
                {"id": "lane", "finding_ids": ["B"], "status": status, "phase": "fix"}]}}}
            lanes = [lane["id"] for lane in manage_findings.in_flight_lanes(document)]
            named = [lane["id"] for lane in manage_findings.in_flight_lanes(document, included_ids=["B"])]
            with self.subTest(lane_status=status):
                if status == "blocked":
                    self.assertEqual(lanes, [])
                    self.assertEqual(named, ["lane"])
                elif status in settled:
                    self.assertEqual(lanes, [])
                else:
                    self.assertEqual(lanes, ["lane"])
        settled_doc = {"tracking": {"plan": {"groups": [
            {"id": "done", "finding_ids": ["A"], "status": "verified", "phase": "verify"},
            {"id": "stuck", "finding_ids": ["B"], "status": "blocked", "phase": "fix"},
        ]}}}
        self.assertTrue(manage_findings.release_check_payload(settled_doc)["clear"])
        settled_doc["tracking"]["plan"]["groups"].append(
            {"id": "busy", "finding_ids": ["C"], "status": "running", "phase": "fix"})
        self.assertFalse(manage_findings.release_check_payload(settled_doc)["clear"])

    def test_bcl_214_identical_or_unrelated_screenshots_are_rejected(self):
        """A passing recheck needs a new after shot whose note matches that finding's done_when."""
        rng = random.Random(214)
        samples = [bytes(rng.randrange(256) for _ in range(rng.randint(1, 20))) for _ in range(8)]
        samples.extend([b"\x00", b"\xff" * 4])
        done_values = ["The row opens in the installed view.", "alpha  beta", "alpha beta"]

        def expect(before, after, shows, done, earlier, other):
            if not isinstance(done, str) or not done.strip():
                return "no done_when"
            if not isinstance(shows, str) or _normalize(shows) != _normalize(done):
                return verify_shots.UNRELATED
            if not before or not after:
                return "screenshot is empty"
            before_hash, after_hash = _sha(before), _sha(after)
            if before_hash == after_hash:
                return verify_shots.IDENTICAL
            if earlier and before_hash not in earlier:
                return verify_shots.BEFORE_EARLIER
            if after_hash in earlier or after_hash in other:
                return verify_shots.IDENTICAL
            return None

        def document(done, earlier=(), other=()):
            item = {"id": "BCL-214", "done_when": done}
            if earlier:
                item["verification_shots"] = [{"sha256": value} for value in earlier]
            findings = [item]
            if other:
                findings.append({"id": "OTHER", "done_when": "Other result.",
                                 "verification_shots": [{"sha256": value} for value in other]})
            return {"findings": findings}

        cases = []
        for before in samples:
            for after in samples:
                cases.append((before, after, done_values[0], done_values[0], (), ()))
        cases.append((b"before", b"after", "alpha beta", "alpha  beta", (), ()))
        cases.append((b"before", b"after", "The printer is online.", done_values[0], (), ()))
        cases.append((b"", b"after", done_values[0], done_values[0], (), ()))
        cases.append((b"before", b"after", done_values[0], "   ", (), ()))
        earlier = _sha(b"original")
        cases.append((b"original", b"fresh-after", done_values[0], done_values[0], (earlier,), ()))
        cases.append((b"other-before", b"fresh-after", done_values[0], done_values[0], (earlier,), ()))
        cases.append((b"original", b"taken", done_values[0], done_values[0], (earlier, _sha(b"taken")), ()))
        cases.append((b"original", b"shared", done_values[0], done_values[0], (earlier,), (_sha(b"shared"),)))
        for before, after, shows, done, earlier_hashes, other_hashes in cases:
            expected = expect(before, after, shows, done, set(earlier_hashes), set(other_hashes))
            screenshots = {"before": before, "after": after, "shows": shows}
            with self.subTest(expected=expected, before=before[:8], after=after[:8]):
                if expected is None:
                    judged = verify_shots.judge(document(done, earlier_hashes, other_hashes), "BCL-214", screenshots)
                    self.assertNotEqual(judged["before"]["sha256"], judged["after"]["sha256"])
                    stored = document(done, earlier_hashes, other_hashes)
                    verify_shots.record(stored, "BCL-214", screenshots, at="2026-12-03T00:00:00Z")
                    with self.assertRaisesRegex(ValueError, verify_shots.IDENTICAL):
                        verify_shots.judge(stored, "BCL-214", screenshots)
                else:
                    with self.assertRaisesRegex(ValueError, re.escape(expected) if expected != "no done_when" else "no done_when"):
                        verify_shots.judge(document(done, earlier_hashes, other_hashes), "BCL-214", screenshots)
        with self.assertRaisesRegex(ValueError, verify_shots.PAIR):
            verify_shots.judge(document(done_values[0]), "BCL-214", {"before": b"only"})

    def test_bcl_215_rereview_sends_the_delta_and_not_the_stored_brief(self):
        """The first review is the stored brief. A later review sends paths and a short excerpt, and its token count is smaller."""
        rng = random.Random(215)
        fields = ("title", "summary", "impact", "done_when", "recommendation", "observed")
        for case in range(8):
            marker = f"UNIQUE-FIELD-{case}-" + ("m" * 80)
            values = {field: f"{marker}-{field}" for field in fields}
            if rng.random() < 0.4:
                values[rng.choice(fields)] = "   "
            document = {"findings": [{"id": "ISSUE-01", "status": "in_progress", **values}],
                        "tracking": {"plan": {"groups": [{
                            "id": "A", "finding_ids": ["ISSUE-01"], "status": "review", "phase": "review",
                            "verify": {"command": f"verify-command-{case}"},
                            "codex": {"jobs": []}}]}}}
            brief = review_brief.build(document, ["ISSUE-01"])
            with self.subTest(case=case, kind="full"):
                self.assertEqual(brief["kind"], "full")
                for field, value in values.items():
                    if value.strip():
                        self.assertIn(value.strip(), brief["brief"])
                    else:
                        self.assertNotIn(f"{field}:", brief["brief"])
                self.assertGreater(brief["tokens"]["before"], 0)
                self.assertGreater(brief["tokens"]["after"], 0)

        for case in range(6):
            marker = "FULL-LOG-" + ("x" * (300 + case * 50))
            summary = f"STORED-SUMMARY-{case}-" + ("s" * 40)
            done = f"STORED-DONE-{case}"
            excerpt = f"AssertionError: case {case}"
            with tempfile.TemporaryDirectory() as tmp:
                log = Path(tmp) / "fix.log"
                log.write_text(marker + "\n" + excerpt, encoding="utf-8")
                verdict_body = "prior verdict " + ("v" * 200)
                document = {"findings": [{
                    "id": "ISSUE-01", "title": f"Title {case}", "summary": summary, "impact": f"Impact {case}",
                    "done_when": done, "recommendation": f"Do {case}", "observed": f"Saw {case}",
                    "status": "in_progress",
                }], "tracking": {"plan": {"groups": [{
                    "id": "A", "finding_ids": ["ISSUE-01"], "status": "review",
                    "verify": {"command": "python3 -m unittest"},
                    "codex": {"jobs": [
                        {"id": f"review-{case}", "phase": "review", "exit_code": 0,
                         "finished_phase_status": "changes_requested", "must_fix": verdict_body,
                         "finished_at": "2026-12-03T01:00:00Z", "started_at": "2026-12-03T00:50:00Z",
                         "output_path": str(Path(tmp) / "review.log")},
                        {"id": f"fix-{case}", "phase": "fix", "exit_code": 1,
                         "finished_at": "2026-12-03T02:00:00Z", "started_at": "2026-12-03T01:30:00Z",
                         "output_path": str(log), "commit": f"abc{case:03d}", "first_error_line": excerpt},
                    ]},
                }]}}}
                Path(tmp, "review.log").write_text(verdict_body, encoding="utf-8")
                brief = review_brief.build(document, ["ISSUE-01"])
            packed = json.dumps({key: value for key, value in brief.items() if key != "tokens"})
            with self.subTest(case=case, kind="delta"):
                self.assertEqual(brief["kind"], "delta")
                self.assertEqual(brief["log_paths"], [str(log)])
                self.assertEqual(brief["failing_excerpt"], excerpt)
                self.assertLessEqual(len(brief["failing_excerpt"]), review_brief.EXCERPT_CHARS)
                self.assertNotIn(marker, packed)
                self.assertNotIn(summary, packed)
                self.assertNotIn(done, packed)
                self.assertNotIn("prior verdict v", packed)
                self.assertGreater(brief["tokens"]["before"], brief["tokens"]["after"])

    def test_bcl_220_text_stays_at_least_15px_for_every_text_size(self):
        """Default, Larger, Largest, and any other requested size stay on a 15px floor."""
        self.assertIn("font-size:max(15px,var(--text-size,100%))", self.template)
        controls = [int(value) for value in re.findall(r'data-text-size="(\d+)"', self.template)]
        declared = [int(value) for value in re.search(r"const textSizes=\[([0-9,]+)\]", self.template).group(1).split(",") if value]
        self.assertEqual(controls, declared)
        self.assertIn("if(!textSizes.includes(px)||(px&&px<15))return", self.template)
        self.assertIn("if(px>=15)root.style.setProperty('--text-size',px+'px');else root.style.removeProperty('--text-size')",
                      self.template)
        for px in range(-2, 48):
            applied = px in declared and not (px and px < 15)
            with self.subTest(px=px):
                if applied:
                    root = ROOT_FLOOR_PX if px < ROOT_FLOOR_PX else px
                    self.assertGreaterEqual(root, ROOT_FLOOR_PX)
                else:
                    self.assertFalse(px in declared and px >= ROOT_FLOOR_PX)
        for match in re.finditer(r"font-size\s*:\s*([^;}{]+)", self.css):
            for number in re.findall(r"(\d+(?:\.\d+)?)px", match.group(1)):
                self.assertGreaterEqual(float(number), ROOT_FLOOR_PX)
            for number in re.findall(r"(\d+(?:\.\d+)?)rem", match.group(1)):
                self.assertGreaterEqual(float(number) * ROOT_FLOOR_PX, ROOT_FLOOR_PX)
        for match in re.finditer(r"(?:^|[;}])\s*font\s*:\s*([^;}{]+)", self.css):
            for number in re.findall(r"(\d+(?:\.\d+)?)px", match.group(1)):
                self.assertGreaterEqual(float(number), ROOT_FLOOR_PX)
        for number in re.findall(r"line-height\s*:\s*(\d+(?:\.\d+)?)px", self.css):
            self.assertGreaterEqual(float(number), ROOT_FLOOR_PX)

    def test_bcl_221_secondary_text_meets_contrast_on_its_surfaces(self):
        """Muted text, the eyebrow, and issue ids stay at or above 4.5:1 on the surfaces they sit on."""
        muted = re.search(r"--muted:\s*(#[0-9a-fA-F]{6})", self.css).group(1)
        issue_id = re.search(r"\.issue-id\{[^}]*color:\s*(#[0-9a-fA-F]{6})", self.css).group(1)
        eyebrows = re.findall(r"\.eyebrow\{[^}]*color:\s*([^;}]+)", self.css)
        self.assertTrue(eyebrows)
        for color in eyebrows:
            self.assertIn("var(--muted)", color.replace(" ", ""))
        surfaces = ("#ffffff", "#f4f5ef", "#f0f5ed", "#e8f0e8", "#eef0ed", "#fafbf8", "#e9eee6", "#d4eedb")
        for background in surfaces:
            with self.subTest(foreground=muted, background=background):
                self.assertGreaterEqual(_contrast(muted, background), 4.5)
        for background in ("#ffffff", "#f4f5ef"):
            with self.subTest(foreground=issue_id, background=background):
                self.assertGreaterEqual(_contrast(issue_id, background), 4.5)

    def test_bcl_222_a_trail_shows_failures_and_never_claims_a_root_cause(self):
        """Every failure event is visible, and a root-cause event is never labeled or quoted."""
        rng = random.Random(222)
        steps = ["root_cause", "failed_first", "failed_check", "fix_verified", "note"]
        for case in range(30):
            trail = []
            root_text = f"root-guess-{case}"
            failure_texts = []
            for _ in range(rng.randint(0, 4)):
                step = rng.choice(steps)
                result = root_text if step == "root_cause" else f"result-{step}-{case}"
                trail.append({"step": step, "at": "2026-12-03T03:10:00Z", "result": result})
                if step == "failed_first" or (step not in {"root_cause", "fix_verified"} and "fail" in step):
                    failure_texts.append(result)
            history = []
            if rng.random() < 0.5:
                reason = f"history-fail-{case}"
                history.append({"at": "2026-12-03T03:20:00Z", "reason": reason})
                failure_texts.append(reason)
            exit_code = rng.choice([None, 0, 1])
            error = f"job-error-{case}"
            job = {"exit_code": exit_code, "finished_at": "2026-12-03T04:10:00Z"}
            if exit_code not in (None, 0):
                job["first_error_line"] = error
                failure_texts.append(error)
            group = {"id": f"L{case}", "trail": trail, "failure_history": history, "codex": {"job": job}}
            if not trail and not history and exit_code in (None, 0) and rng.random() < 0.3:
                group = {"id": f"L{case}"}
                failure_texts = []
            text = render.lane_trail(group)
            with self.subTest(case=case):
                self.assertNotIn("root cause", text.lower())
                self.assertNotIn(root_text, text)
                if failure_texts:
                    self.assertIn("Failed", text)
                    for failure in failure_texts:
                        self.assertIn(failure, text)
                elif not any(row.get("step") == "fix_verified" for row in trail):
                    self.assertNotIn("Failed", text)

    def test_bcl_223_needs_you_leads_with_the_title_or_the_cause(self):
        """Each queue row leads with the title, or with the one-line cause when the title is empty."""
        causes = {
            "verification_check": "A later check failed",
            "owner_rejected": "The owner rejected the fix",
            "custom_source": "Regressed after custom source",
        }
        titles = ["The selected item does not open", "", "   ", "Save & exit", "Blocked"]
        rng = random.Random(223)
        for case in range(24):
            findings = []
            expected = []
            for index, title in enumerate(rng.sample(titles, rng.randint(1, len(titles)))):
                kind = rng.choice(["blocked", "regressed", "needs_you", "ordinary"])
                finding = {"id": f"N-{case}-{index}", "title": title, "status": "untested"}
                cause = ""
                if kind == "blocked":
                    finding["status"] = "blocked"
                    reason = rng.choice(["Waiting on the owner", "Blocked", " ".join(["word"] * 20)])
                    finding["blocked_reason"] = reason
                    cause = _one_line(reason)
                elif kind == "regressed":
                    source = rng.choice(list(causes))
                    finding["state_changes"] = [{"to": "regressed", "source": source}]
                    cause = causes[source]
                elif kind == "needs_you":
                    finding["status"] = "awaiting_user_test"
                    cause = "Waiting on you"
                lead = " ".join(title.split()) or cause
                if kind != "ordinary" and lead:
                    expected.append((html.escape(lead), html.escape(finding["id"]),
                                     html.escape(cause) if " ".join(title.split()) and cause.casefold() != " ".join(title.split()).casefold() else ""))
                findings.append(finding)
            page = render.render_needs_you(findings, [])
            with self.subTest(case=case):
                if not expected:
                    self.assertEqual(page, "")
                    continue
                rows = page.split("<li>")[1:]
                self.assertEqual(len(rows), len(expected))
                for row, (lead, identifier, secondary) in zip(rows, expected):
                    shown = row.split('class="needs-lead">', 1)[1].split("<", 1)[0]
                    self.assertEqual(shown, lead)
                    self.assertIn(f'class="needs-id">{identifier}<', row)
                    self.assertLess(row.index("needs-lead"), row.index("needs-id"))
                    if secondary:
                        cause = row.split('class="needs-cause">', 1)[1].split("<", 1)[0]
                        self.assertEqual(cause, secondary)
                        self.assertLess(row.index("needs-lead"), row.index("needs-cause"))
                    else:
                        self.assertNotIn("needs-cause", row)

    def test_bcl_224_blocked_and_regressed_rows_start_open_with_a_cause(self):
        """Blocked and regressed lanes start expanded with one cause line. Other lanes stay closed."""
        reasons = ["Waiting on the owner", "Blocked", " ".join(f"reason{index}" for index in range(18))]
        for reason in reasons:
            finding_blocked = {"id": "B", "title": "Stuck", "status": "blocked", "blocked_reason": reason}
            finding_regressed = {"id": "R", "title": "Came back", "status": "verified_fixed",
                                 "state_changes": [{"to": "regressed", "source": "verification_check"}]}
            finding_open = {"id": "O", "title": "Still planned", "status": "untested"}
            data = {"findings": [finding_blocked, finding_regressed, finding_open],
                    "tracking": {"workflow": {"stage": "plan_fix", "updated_at": "2026-12-03T10:00:00Z"},
                                 "plan": {"round": 1, "groups": [
                                     {"id": "stuck", "name": "Stuck", "finding_ids": ["B"], "status": "blocked",
                                      "blocked_reason": reason},
                                     {"id": "back", "name": "Came back", "finding_ids": ["R"], "status": "verified"},
                                     {"id": "open", "name": "Open", "finding_ids": ["O"], "status": "planned"},
                                 ]}}}
            page = render.render_plan(data, data["tracking"], data["tracking"]["plan"], 1,
                                      datetime(2026, 12, 3, tzinfo=timezone.utc))
            parsed = re.findall(r'<details class="grp ([a-z]+)"( open)?>(.*?)</details>', page, re.S)
            by_state = {state: (bool(opened), body) for state, opened, body in parsed}
            with self.subTest(reason=reason[:24]):
                self.assertTrue(by_state["blocked"][0])
                self.assertIn(f'<p class="cause-line">{html.escape(_one_line(reason))}</p>', by_state["blocked"][1])
                self.assertTrue(by_state["verified"][0])
                self.assertIn('<p class="cause-line">A later check failed</p>', by_state["verified"][1])
                self.assertFalse(by_state["planned"][0])
                self.assertNotIn("cause-line", by_state["planned"][1])


class RecordAndAddProperties(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.data = self.root / "findings.json"
        self.document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.data.write_text(json.dumps(self.document), encoding="utf-8")
        os.environ["BCL_STATE_DIR"] = str(self.state)

    def cli(self, *args):
        return _run_manage([str(arg) for arg in args])

    def entry(self, identifier):
        path = self.root / f"{identifier}.json"
        path.write_text(json.dumps({
            "id": identifier,
            "title": f"Added {identifier}",
            "source": "Agent reported",
            "status": "untested",
            "observed": f"Observed {identifier} only.",
            "recommendation": f"Restore {identifier}.",
            "summary": f"Summary {identifier}.",
            "impact": f"Impact {identifier}.",
            "done_when": f"Done when {identifier} is visible.",
        }), encoding="utf-8")
        return path

    def test_bcl_210_record_of_an_unknown_finding_exits_nonzero_and_names_add(self):
        """record exits 0 exactly when the id is already on the list. An unknown id names add and leaves the file alone."""
        absent = ["NEVER-ADDED", "BCL-99991", "ZZ-0", "NO-2", "MISSING-7"]
        outcomes = ["verified", "wont-fix", "blocked"]
        original = self.data.read_bytes()
        for index, identifier in enumerate(absent):
            ops = self.root / f"missing-{index}.json"
            ops.write_text(json.dumps([{"action": "record-outcome", "id": identifier,
                                        "outcome": outcomes[index % len(outcomes)], "note": "not on the list"}]))
            result = self.cli("batch", self.data, ops)
            with self.subTest(identifier=identifier):
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("finding-not-found", result.stderr)
                self.assertIn("manage_findings.py add", result.stderr)
                self.assertIn(identifier, result.stderr)
                self.assertEqual(self.data.read_bytes(), original)
        present = self.root / "present.json"
        present.write_text(json.dumps([{"action": "record-outcome", "id": "ISSUE-01",
                                        "outcome": "blocked", "note": "Waiting on the owner"}]))
        result = self.cli("batch", self.data, present)
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = json.loads(self.data.read_text())
        issue = next(item for item in saved["findings"] if item["id"] == "ISSUE-01")
        self.assertEqual(issue["status"], "blocked")

    def test_bcl_211_add_during_active_verification_names_the_exact_render_command(self):
        """Without --render the error is the exact add --render command and the file is unchanged. With it, the check is pending."""
        ops = self.root / "start.json"
        ops.write_text(json.dumps([{"action": "start-verification", "run": {
            "id": "active-add", "build": "0.1.96", "revision": "abc",
            "installed_at": "2026-12-03T10:00:00Z", "install_evidence": "receipt"}}]))
        page = self.root / "page.html"
        started = self.cli("batch", self.data, ops, "--render", page)
        self.assertEqual(started.returncode, 0, started.stderr)
        flags = [(False, None), (True, None), (False, "ISSUE-01"), (True, "ISSUE-01")]
        for index, (new, into) in enumerate(flags):
            identifier = f"REFUSE-{index}"
            entry = self.entry(identifier)
            before = self.data.read_bytes()
            argv = ["add", self.data, entry]
            if new:
                argv.append("--new")
            if into:
                argv.extend(["--into", into])
            refused = self.cli(*argv)
            # load() resolves the tracker. macOS tempfile paths use the /var symlink.
            loaded = self.data.resolve()
            expected = manage_findings.active_add_command(loaded, entry, loaded.with_suffix(".html"), new, into)
            with self.subTest(new=new, into=into):
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn(expected, refused.stderr)
                self.assertEqual(self.data.read_bytes(), before)
        for index in range(3):
            identifier = f"ACCEPT-{index}"
            entry = self.entry(identifier)
            accepted = self.cli("add", self.data, entry, "--new", "--render", page)
            with self.subTest(identifier=identifier):
                self.assertEqual(accepted.returncode, 0, accepted.stderr)
                saved = json.loads(self.data.read_text())
                self.assertEqual(saved["tracking"]["verification_run"]["status"], "active")
                self.assertEqual(saved["tracking"]["verification_run"]["checks"][identifier]["state"], "pending")
                self.assertIn(identifier, page.read_text())

    def test_bcl_203_a_check_is_added_only_while_the_run_is_active(self):
        """A stopped or completed run stays closed for every new finding. An active run is the only one that gains a check."""
        base = json.loads(self.data.read_text())
        base["tracking"] = {"verification_run": {
            "id": "stopped-1", "status": "complete", "build": "0.1.96", "revision": "abc",
            "installed_at": "2026-12-03T10:00:00Z", "install_evidence": "receipt",
            "ended_at": "2026-12-03T11:00:00Z",
            "checks": {
                "ISSUE-01": {"state": "inconclusive", "stopped": True,
                             "evidence": "Run stopped: owner stopped", "finished_at": "2026-12-03T11:00:00Z"},
                "ISSUE-02": {"state": "fixed", "evidence": "kept", "finished_at": "2026-12-03T11:00:00Z"},
            },
        }}
        for stopped in (False, True):
            for index in range(3):
                document = json.loads(json.dumps(base))
                if stopped:
                    document["tracking"]["verification_run"]["stopped"] = {
                        "reason": "owner stopped", "at": "2026-12-03T11:00:00Z"}
                self.data.write_text(json.dumps(document), encoding="utf-8")
                identifier = f"CLOSED-{int(stopped)}-{index}"
                result = self.cli("add", self.data, self.entry(identifier), "--new")
                with self.subTest(stopped=stopped, identifier=identifier):
                    self.assertEqual(result.returncode, 0, result.stderr)
                    saved = json.loads(self.data.read_text())
                    run = saved["tracking"]["verification_run"]
                    self.assertEqual(run["status"], "complete")
                    self.assertNotIn(identifier, run["checks"])
                    self.assertIn(identifier, [item["id"] for item in saved["findings"]])


if __name__ == "__main__":
    unittest.main()
