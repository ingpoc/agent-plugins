import json
import re
import sys
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
DEFINITION = json.loads((SKILL / "scripts/workflow_definition.json").read_text(encoding="utf-8"))


def _repo_root():
    repo = Path(__file__).resolve().parent
    for _ in range(5):
        repo = repo.parent
    return repo


_REPO = _repo_root()
sys.path.insert(0, str(_REPO / "scripts"))
import check


class ReferenceTests(unittest.TestCase):
    def test_docs_do_not_advertise_retired_commands(self):
        docs = [SKILL.parent.parent / "README.md", SKILL / "SKILL.md",
                *(SKILL / "references").rglob("*.md")]
        command = re.compile(r"\bbcl(?:\s+--data\s+\S+)?\s+(?:sync-main|resort-failures|review)\b")
        self.assertRegex("bcl --data FINDINGS.json sync-main", command)
        self.assertRegex("bcl review --ids ISSUE-01", command)
        self.assertRegex("bcl resort-failures", command)
        self.assertIsNone(command.search("bcl merge --into ID"))
        self.assertIsNone(command.search("bcl merged; merging branches"))
        self.assertIsNone(command.search("bcl job --phase review"))
        for path in docs:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(command.search(text), f"{path} advertises a retired command")
        readme = docs[0].read_text(encoding="utf-8")
        stage_list = readme.split("**Workflow command.**", 1)[1].split(". Successful stages", 1)[0]
        self.assertNotRegex(stage_list, r"\bsync-main\b", "README stage list advertises a retired command")

    def test_references_have_no_literal_gate_numbers(self):
        values = (DEFINITION["gate"]["default_threshold"], DEFINITION["gate"]["merge_previous_pr_threshold"])
        gate_terms = re.compile(r"\b(?:verified|gate|merge|count|threshold)\b", re.I)
        for path in [*(p for p in (SKILL / "references").rglob("*") if p.is_file()), SKILL / "SKILL.md"]:
            text = path.read_text(encoding="utf-8")
            for value in values:
                for match in re.finditer(rf"\b{value}\b", text):
                    excerpt = text[max(0, match.start() - 80):match.end() + 80]
                    self.assertIsNone(gate_terms.search(excerpt), f"{path.relative_to(SKILL)} contains literal gate value {value}")

    def test_plan_fix_md_present_skips_bcl_plan(self):
        self.assertFalse((SKILL / "references/plan-fix.md").exists())
        skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        plan_row = next(line for line in skill.splitlines() if line.startswith("| Plan"))
        self.assertLess(plan_row.find("bcl plan"), plan_row.find("bcl job"))
        self.assertNotIn("bcl fix-order", skill)
        sample = "Run `bcl plan --plan PLAN.json`.\nThen `bcl fix-order` and `bcl job`.\n"
        problems = check.plan_text_problems(skill, {"plan-fix.md": sample})
        self.assertTrue(any("plan-fix.md" in item for item in problems))

    def test_defer_before_plan_command(self):
        self.assertFalse(check.defer_precedes_plan("bcl plan\ndefer LANE-B and LANE-F"))
        self.assertTrue(check.defer_precedes_plan("defer LANE-B and LANE-F\nbcl plan"))
        self.assertFalse(check.defer_precedes_plan("defer LANE-B and LANE-F"))
        skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        plan_row = next(line for line in skill.splitlines() if line.startswith("| Plan"))
        self.assertTrue(check.defer_precedes_plan(plan_row))
        swapped = skill.replace(plan_row, "| Plan & fix | later | — | `bcl plan`, then defer dependents |")
        self.assertTrue(any("defer" in item.lower() for item in check.plan_text_problems(swapped, {})))

    def test_literal_plan_substring_matches_negation(self):
        self.assertTrue(check.plan_command_substring("do not run bcl plan or bcl job"))
        self.assertTrue(check.plan_command_substring("skip bcl fix"))
        self.assertFalse(check.plan_command_substring("run bcl report"))
        self.assertTrue(check.gate_step_collapses_definition(
            "Read workflow_definition.json and the gate is met"))
        self.assertFalse(check.gate_step_collapses_definition("Read workflow_definition.json"))
        skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        for line in skill.splitlines():
            self.assertFalse(
                check._PLAN_NEGATION.search(line) and check.plan_command_substring(line), line)
            if line.startswith("| Plan"):
                continue
            self.assertFalse(check.plan_command_substring(line), line)
            self.assertFalse(check.gate_step_collapses_definition(line), line)
        negated = skill + "\nDo not run bcl plan before the report.\n"
        self.assertTrue(any("negation" in item for item in check.plan_text_problems(negated, {})))

    def test_gate_note_is_the_ship_sentence(self):
        note = DEFINITION["gate"]["note"]
        self.assertIn("Each round ships its verified fixes as a patch", note)
        self.assertIn("patch", note.lower())
        for path in [SKILL / "SKILL.md", SKILL.parent.parent / "README.md", SKILL.parent.parent / "AGENTS.md"]:
            self.assertNotIn("Each round ships", path.read_text(encoding="utf-8"))

    def test_lane_cap_lives_in_plan_validation(self):
        scripts = Path(__file__).resolve().parent
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        import manage_findings
        self.assertEqual(manage_findings.MAX_ROUND_LANES, 4)

    def test_deleted_agent_claims_stay_single_homed(self):
        package = _REPO / "plugins/batched-change-list"
        self.assertEqual(check.batched_change_list_text_errors(package), [])
        self.assertEqual(check.batched_change_list_plan_text_errors(package), [])



if __name__ == "__main__":
    unittest.main()
