"""Forall checks for invariants the BCL code relies on and does not name.

Each holding test quantifies over a whole finite set, or over a seeded generator,
and compares the code to a rule stated here. Three holes are counterexamples:
they assert the code does not keep the rule a reader would take from the names.
"""
import copy
import itertools
import random
import unittest

import manage_findings
import render
import statechart
import workflow_definition as workflow

LANE = workflow.LANE
OPEN_STATUSES = (
    "failing", "untested", "in_progress", "awaiting_user_test",
    "awaiting_verification", "investigation",
)
KEEPING_CHECK = {"state": "fixed"}
TRIALS = 80
SEED = 97


def _plans(status, new, finding_ids=("a",), round_number=1, cycle=1, prior_extra=None):
    prior = {"id": "L", "status": status, "finding_ids": list(finding_ids)}
    if prior_extra:
        prior.update(prior_extra)
    nxt = {"id": "L", "status": new, "finding_ids": list(finding_ids)}
    before = {"cycle": cycle, "round": round_number, "groups": [prior]}
    after = {"cycle": cycle, "round": round_number, "groups": [nxt]}
    return before, after


def _expects_transition_refusal(stage, reached):
    spec = workflow.TRANSITIONS.get(stage, [])
    if isinstance(spec, dict):
        if spec["when_reached"] not in reached:
            return False
        required = spec["requires"]
    else:
        required = spec
    return any(item not in reached for item in required)


def _prerequisite_edges():
    edges = {}
    for stage, spec in workflow.TRANSITIONS.items():
        required = spec["requires"] if isinstance(spec, dict) else spec
        edges[stage] = list(required)
    return edges


class ImplicitInvariantTests(unittest.TestCase):
    def test_alias_normalization_is_a_projection_onto_declared_statuses(self):
        declared = set(LANE["statuses"])
        for status in LANE["statuses"]:
            self.assertEqual(workflow.lane_status_name(status), status, status)
        for alias, target in LANE["status_aliases"].items():
            self.assertIn(target, declared, alias)
            self.assertNotIn(alias, declared, alias)
            self.assertEqual(workflow.lane_status_name(alias), target, alias)
            self.assertEqual(workflow.lane_status_name(target), target, alias)
        for raw in LANE["raw_statuses"]:
            self.assertEqual(workflow.lane_status_name(raw), raw, raw)
            self.assertNotIn(raw, declared, raw)

    def test_declared_status_pairs_follow_the_move_table(self):
        moves = LANE["moves"]
        restricted = {
            "blocked": {"planned", "running", "parked"},
            "verified": {"verifying", "blocked", "failed"},
            "parked": {"planned"},
        }
        declared = set(LANE["statuses"])
        for status, targets in moves.items():
            if status in restricted:
                self.assertEqual(set(targets), restricted[status], status)
            else:
                self.assertEqual(set(targets), declared - {status}, status)
        allowed = 0
        for old in LANE["statuses"]:
            for new in LANE["statuses"]:
                legal = old == new or new in moves[old]
                allowed += int(legal)
                if legal:
                    workflow.refuse_lane_move("L", old, new)
                else:
                    with self.assertRaises(ValueError, msg=f"{old} -> {new}"):
                        workflow.refuse_lane_move("L", old, new)
        complete = len(declared - set(restricted))
        expected = complete * len(declared) + sum(len(targets) + 1 for targets in restricted.values())
        self.assertEqual(len(declared) ** 2, 81)
        self.assertEqual(allowed, expected)
        self.assertEqual(allowed, 64)
        # An alias is judged as the status it names.
        workflow.refuse_lane_move("L", "deferred", "planned")
        with self.assertRaises(ValueError):
            workflow.refuse_lane_move("L", "deferred", "running")

    def test_same_cycle_and_round_rejects_undeclared_moves_except_two_blocked_allowances(self):
        moves = LANE["moves"]
        for old in LANE["statuses"]:
            for new in LANE["statuses"]:
                before, after = _plans(old, new)
                legal = old == new or new in moves[old]
                if legal:
                    manage_findings.refuse_lane_moves(before, after)
                else:
                    with self.assertRaises(ValueError, msg=f"{old} -> {new}"):
                        manage_findings.refuse_lane_moves(before, after)
        # Allowance 1: a repaired blocked lane may be recorded verified.
        before, after = _plans("blocked", "verified", prior_extra={"blocked_reason": "Needs a decision"})
        manage_findings.refuse_lane_moves(before, after, repaired={"L"})
        # Allowance 2: a blocked lane waiting on issue checks, with no counted failure, may verify.
        for reason in ("Individual issue checks pending", "Remaining issue checks pending"):
            for target in ("verifying", "verified"):
                before, after = _plans("blocked", target, prior_extra={"blocked_reason": reason})
                manage_findings.refuse_lane_moves(before, after)
        before, after = _plans(
            "blocked", "verified",
            prior_extra={
                "blocked_reason": "Individual issue checks pending",
                "failure_history": [{"attempt_id": "1", "at": "2026-12-03T00:00:00Z"}],
            },
        )
        with self.assertRaises(ValueError):
            manage_findings.refuse_lane_moves(before, after)
        # A different round is outside this check. Carry owns that change.
        before, after = _plans("parked", "verified", round_number=1)
        after["round"] = 2
        manage_findings.refuse_lane_moves(before, after)

    def test_counterexample_raw_done_is_valid_and_skips_the_move_table(self):
        group = {"id": "L", "status": "done"}
        manage_findings.validate_plan_group_fields(group, 1)
        self.assertEqual(group["status"], "done")
        self.assertNotIn("done", LANE["moves"])
        # The move table never mentions done, and the refusal returns before it can reject the write.
        workflow.refuse_lane_move("L", "planned", "done")
        before, after = _plans("planned", "done")
        manage_findings.refuse_lane_moves(before, after)

    def test_counterexample_finding_id_change_skips_the_move_check(self):
        before, after = _plans("parked", "verified", finding_ids=("a", "b"))
        after["groups"][0]["finding_ids"] = ["b", "a"]
        with self.assertRaises(ValueError):
            manage_findings.refuse_lane_moves(before, after)
        before, after = _plans("parked", "verified", finding_ids=("a", "b"))
        after["groups"][0]["finding_ids"] = ["a"]
        manage_findings.refuse_lane_moves(before, after)

    def test_display_status_is_always_a_declared_status(self):
        declared = set(LANE["statuses"])
        for alias, target in LANE["status_aliases"].items():
            shown = render.plan_status({"id": "L", "status": alias})
            self.assertEqual(shown, target, alias)
            self.assertIn(shown, declared, alias)
        for status in LANE["statuses"]:
            group = {"id": "L", "status": status}
            if status == "installing":
                group["install"] = {"started_at": "2026-12-03T00:00:00Z"}
            self.assertEqual(render.plan_status(group), status, status)
        bare_install = render.plan_status({"id": "L", "status": "installing"})
        self.assertIn(bare_install, {"planned", "review"})
        passed = render.plan_status({"id": "L", "status": "installing", "codex": {"review_status": "passed"}})
        self.assertEqual(passed, "review")
        done_cases = {
            None: "planned",
            "complete": "verified",
            "done": "verified",
            "verified": "verified",
            "running": "verifying",
            "partial": "verifying",
            "blocked": "blocked",
            "failed": "failed",
        }
        for verify_status, expected in done_cases.items():
            group = {"id": "L", "status": "done"}
            if verify_status is not None:
                group["verify"] = {"status": verify_status}
            self.assertEqual(render.plan_status(group), expected, verify_status)
        started = {"id": "L", "status": "done", "install": {"started_at": "2026-12-03T00:00:00Z"}}
        self.assertEqual(render.plan_status(started), "installing")

    def test_displayed_phase_is_always_a_ranked_phase(self):
        stored = list(LANE["statuses"]) + list(LANE["status_aliases"]) + list(LANE["raw_statuses"])
        phases = list(LANE["phases"]) + list(LANE["phase_aliases"]) + list(LANE["special_phases"])
        for status in stored:
            for phase in phases:
                group = {"id": "L", "status": status, "phase": phase}
                if status == "installing":
                    group["install"] = {"started_at": "2026-12-03T00:00:00Z"}
                self.assertIn(render.plan_phase(group), LANE["phase_rank"], (status, phase))
        ranks = [LANE["phase_rank"][stage["lane_phase"]]
                 for stage in workflow.LOOP if stage.get("lane_phase")]
        self.assertEqual(ranks, sorted(set(ranks)))
        self.assertGreater(len(ranks), 1)

    def test_named_lane_groups_are_disjoint_and_cover_every_status(self):
        groups = LANE["groups"]
        pairs = (
            ("busy", "at_rest"),
            ("stale", "settled"),
            ("fix", "verify"),
            ("open", "released"),
            ("attention", "closed"),
        )
        for left, right in pairs:
            self.assertFalse(set(groups[left]) & set(groups[right]), (left, right))
        covered = set().union(*(set(members) for members in groups.values()))
        for status in LANE["statuses"]:
            self.assertIn(status, covered, status)

    def test_owner_bar_covers_every_runtime_stage(self):
        bar = {stage_id for stage_id, _label in render.OWNER_STAGE_BAR}
        for target in render.OWNER_STAGE_ALIASES.values():
            self.assertIn(target, bar, target)
        for stage in workflow.STAGES:
            stage_id = stage["id"]
            if stage_id in render.OWNER_STAGE_ALIASES:
                self.assertIn(render.OWNER_STAGE_ALIASES[stage_id], bar, stage_id)
            else:
                self.assertIn(stage_id, bar, stage_id)

    def test_stage_prerequisites_hold_for_every_reached_set_and_the_graph_has_no_cycle(self):
        stage_ids = [stage["id"] for stage in workflow.STAGES] + ["introspect"]
        for size in range(len(stage_ids) + 1):
            for chosen in itertools.combinations(stage_ids, size):
                reached = list(chosen)
                for stage in stage_ids:
                    refuses = _expects_transition_refusal(stage, reached)
                    if refuses:
                        with self.assertRaises(ValueError, msg=f"{stage} {reached}"):
                            workflow.require_transition(stage, reached)
                    else:
                        workflow.require_transition(stage, reached)
        edges = _prerequisite_edges()
        color = {}

        def visit(node):
            color[node] = "gray"
            for nxt in edges.get(node, []):
                state = color.get(nxt)
                if state == "gray":
                    self.fail(f"prerequisite cycle at {node} -> {nxt}")
                if state != "black":
                    visit(nxt)
            color[node] = "black"

        for node in edges:
            if color.get(node) != "black":
                visit(node)

    def test_gate_count_matches_the_counted_verified_rule(self):
        rng = random.Random(SEED)
        for _ in range(TRIALS):
            threshold = rng.randint(1, 20)
            n_fixed = rng.randint(0, 24)
            n_open = rng.randint(0, 6)
            n_closed = rng.randint(0, 4)
            n_blocked = rng.randint(0, 3)
            n_excluded = rng.randint(0, 3)
            n_introspect = rng.randint(0, 2)
            findings, excluded = [], []
            for index in range(n_fixed):
                findings.append({"id": f"F{index}", "status": "verified_fixed"})
            for index in range(n_open):
                findings.append({"id": f"O{index}", "status": rng.choice(OPEN_STATUSES)})
            for index in range(n_closed):
                findings.append({"id": f"C{index}", "status": "closed"})
            for index in range(n_blocked):
                findings.append({"id": f"B{index}", "status": "blocked"})
            for index in range(n_excluded):
                identifier = f"X{index}"
                findings.append({"id": identifier, "status": "verified_fixed"})
                excluded.append(identifier)
            for index in range(n_introspect):
                findings.append({
                    "id": f"WF-{index}",
                    "status": "verified_fixed",
                    "details": {"fixed_in": "Introspect"},
                })
            tracking = {"rollover_threshold": threshold, "rollover": {"excluded_ids": list(excluded)}}
            fixed, got_threshold, met = render.rollover_gate(findings, tracking)
            self.assertEqual(fixed, n_fixed)
            self.assertEqual(got_threshold, threshold)
            self.assertEqual(met, n_fixed >= threshold or (n_open + n_blocked) == 0)
            merge_fixed, merge_threshold, merge_met = render.merge_gate(findings, tracking)
            releases = n_blocked > 0 and n_open == 0 and n_fixed >= threshold
            self.assertEqual(merge_fixed, n_fixed)
            self.assertEqual(merge_threshold, workflow.MERGE_PREVIOUS_PR_THRESHOLD)
            self.assertEqual(merge_met, n_fixed >= workflow.MERGE_PREVIOUS_PR_THRESHOLD or releases)
            self.assertEqual(render.carried_block_releases_gate(findings, tracking), releases)
            extra = {"id": "MORE", "status": "verified_fixed"}
            grown, _, _ = render.rollover_gate(findings + [extra], tracking)
            self.assertEqual(grown, n_fixed + 1)
        tracking = {"rollover_threshold": 15, "verification_run": {"checks": {
            "keep": KEEPING_CHECK,
            "drop": {"state": "not_fixed"},
            "stopped": {"state": "inconclusive", "stopped": True},
            "blocked": {"state": "blocked"},
        }}}
        findings = [
            {"id": "keep", "status": "verified_fixed"},
            {"id": "drop", "status": "verified_fixed"},
            {"id": "stopped", "status": "verified_fixed"},
            {"id": "blocked", "status": "verified_fixed"},
            {"id": "plain", "status": "verified_fixed"},
        ]
        fixed, _, met = render.rollover_gate(findings, tracking)
        self.assertEqual(fixed, 3)
        self.assertFalse(met)

    def test_plan_fingerprint_ignores_only_the_excluded_fields(self):
        plan = {
            "round": 1,
            "cycle": 2,
            "groups": [{
                "id": "L",
                "name": "Lane",
                "finding_ids": ["a"],
                "status": "planned",
                "phase": "fix",
                "verify": {"status": "running", "note": "kept"},
            }],
        }
        original = manage_findings.plan_candidate_sha256(plan)
        reordered = {"groups": plan["groups"], "cycle": 2, "round": 1}
        self.assertEqual(manage_findings.plan_candidate_sha256(reordered), original)
        for path in LANE["hash_excluded"]:
            parent, _, field = path.rpartition(".")
            group = copy.deepcopy(plan["groups"][0])
            node = group.setdefault(parent, {}) if parent else group
            self.assertIsInstance(node, dict, path)
            node[field] = ["changed", path]
            changed = {"cycle": 2, "round": 1, "groups": [group]}
            self.assertEqual(manage_findings.plan_candidate_sha256(changed), original, path)
        for field, value in (("status", "running"), ("phase", "review")):
            changed = {"cycle": 2, "round": 1, "groups": [{**plan["groups"][0], field: value}]}
            self.assertEqual(manage_findings.plan_candidate_sha256(changed), original, field)
        verify_status = {"cycle": 2, "round": 1, "groups": [{
            **plan["groups"][0], "verify": {"status": "failed", "note": "kept"},
        }]}
        self.assertEqual(manage_findings.plan_candidate_sha256(verify_status), original)
        for label, mutated in (
            ("name", {**plan["groups"][0], "name": "Other"}),
            ("finding_ids", {**plan["groups"][0], "finding_ids": ["b"]}),
            ("note", {**plan["groups"][0], "verify": {"status": "running", "note": "other"}}),
            ("round", None),
        ):
            if label == "round":
                mutated_plan = {"cycle": 2, "round": 3, "groups": plan["groups"]}
            else:
                mutated_plan = {"cycle": 2, "round": 1, "groups": [mutated]}
            self.assertNotEqual(manage_findings.plan_candidate_sha256(mutated_plan), original, label)

    def test_lane_jobs_do_not_repeat_the_current_job(self):
        group = {"codex": {
            "jobs": [{"id": "old", "started_at": "2026-12-03T00:00:00Z"}],
            "job": {"id": "now", "started_at": "2026-12-03T00:01:00Z"},
        }}
        self.assertEqual([job["id"] for job in render.lane_jobs(group)], ["old", "now"])
        group["codex"]["job"] = {"id": "old", "started_at": "2026-12-03T00:02:00Z"}
        self.assertEqual([job["id"] for job in render.lane_jobs(group)], ["old"])

    def test_counterexample_lane_jobs_keeps_duplicate_history_ids(self):
        group = {"codex": {
            "jobs": [
                {"id": "same", "started_at": "2026-12-03T00:00:00Z"},
                {"id": "same", "started_at": "2026-12-03T00:01:00Z"},
            ],
            "job": {"id": "same", "started_at": "2026-12-03T00:02:00Z"},
        }}
        self.assertEqual([job["id"] for job in render.lane_jobs(group)], ["same", "same"])

    def test_checked_in_statechart_matches_the_definition(self):
        self.assertTrue(statechart.is_current(), statechart.OUTPUT)


if __name__ == "__main__":
    unittest.main()
