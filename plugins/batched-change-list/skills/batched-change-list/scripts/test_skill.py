import hashlib, json, os, re, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
import statechart
import workflow_definition

SKILL=Path(__file__).resolve().parents[1]/'SKILL.md'; ROOT=SKILL.parent; REFS=ROOT/'references'
STEPS = ["Collect", "Plan & fix", "Install & verify", "Ship & closeout"]

class SkillLayoutTests(unittest.TestCase):
    def test_skill_body_is_the_loop_and_commands(self):
        text=SKILL.read_text(); body=text.split('---',2)[2]
        self.assertLessEqual(len(body.splitlines()), 32)
        self.assertNotRegex(body,r'(?m)^Workflow:|^\d+\. '); self.assertNotRegex(body,r'\b(?:15|16)\b')
        self.assertEqual(sum(line=='| Step | When | Load | Run |' for line in body.splitlines()),1); self.assertEqual(sum(line=='| When | Load |' for line in body.splitlines()),0)
        self.assertIn('\n\nSelf-validate:',body)
        self.assertIn('bcl status --delta', body)
        self.assertNotIn('references/', body)
        link = 'Editing this skill? Read [principles.md](principles.md) first so edits pass it.'
        self.assertEqual(body.count(link), 1)
        self.assertIn('approve the exact finding IDs', body)
        self.assertIn('workflow_definition.json', body)
        self.assertLess(body.lower().find('defer'), body.find('bcl plan'))
        self.assertIn("bcl verify-shots", body)
        self.assertIn("bcl brief", body)
        for phrase in ('python3 scripts/statechart.py','python3 -m unittest discover'):
            self.assertIn(phrase,body)

    def test_router_ignores_spaced_markdown_separators(self):
        text='| Step | When | Load | Run |\n| --- | --- | --- | --- |\n| Collect | x | `references/collect.md` | `bcl` |\n'
        self.assertEqual([r['step'] for r in statechart.router(text)], ['Collect'])

    def test_router_names_each_step_and_side_reference_once_and_all_references(self):
        text=SKILL.read_text(); rows=statechart.router(text); side=statechart.side_references(text)
        self.assertEqual([r['step'] for r in rows],STEPS)
        self.assertEqual([r['path'] for r in rows], ['', '', '', ''])
        self.assertEqual(side, [])
        self.assertLess(rows[1]['run'].lower().find('defer'), rows[1]['run'].find('bcl plan'))
        self.assertLess(rows[1]['run'].find('bcl plan'), rows[1]['run'].find('bcl job'))
        self.assertIn('bcl verify --install', rows[2]['run'])
        self.assertIn('bcl closeout', rows[3]['run'])
        self.assertFalse(any(REFS.glob('*.md')))
        self.assertIn('approve the exact finding IDs', text)

    def test_description_covers_every_use_case(self):
        desc=SKILL.read_text().split('description:',1)[1].splitlines()[0].lower()
        for term in ('one at a time','build-install-test','rollover','merging','view the change-list page'): self.assertIn(term,desc)

    def test_current_chart_uses_suggested_verdict_and_defaults_to_keep(self):
        chart=statechart.render(suggested_verdicts={'collect':'delete'})
        current_view=re.search(r'<section class="view current"[^>]*>(.*?)</section>',chart).group(1)
        current, baseline = current_view.split('<details>', 1)
        self.assertEqual(current.count('data-id="collect"'),1)
        self.assertEqual(baseline.count('>delete</text>'),1)
        self.assertEqual(baseline.count('>keep</text>'),9)

    def test_merge_chart_uses_merge_run_and_report_reference(self):
        chart=statechart.render()
        self.assertIn('bcl merged</tspan>',chart)
        self.assertIn('bcl install-local</tspan>',chart)
        self.assertNotIn('`',chart)
        self.assertIn('report-rollover.md',chart)

    def test_flow_chart_has_svg_edges_and_current_after_toggle(self):
        chart=statechart.render()
        for term in ('Collect','Present','Plan &amp; fix','Review','Pre-push suite','under 15 verified','15+ verified','Report &amp; roll over','Merge previous PR','16+ verified for Merge previous PR','marker-end="url(#arrow)"','data-view="current"','data-view="after"','class="badge verdict"','keep','bcl plan</tspan>','bcl job --phase fix</tspan>','bcl job --phase review','bcl merged</tspan>','bcl install-local</tspan>'):
            self.assertIn(term,chart)

    def test_evals_shape_and_router_paths_cover_three_scenarios(self):
        path=ROOT/'evals/evals.json'; data=json.loads(path.read_text()); self.assertEqual(set(data),{'evals'}); rows=data['evals']; self.assertEqual(len(rows),3)
        self.assertEqual([r['reference'] for r in rows],['SKILL.md','SKILL.md','SKILL.md'])
        for row in rows: self.assertTrue(row['prompt'] and row['trigger'] and row['next'])
        self.assertIn('15',rows[1]['prompt']); self.assertIn('depends',rows[2]['prompt'])

    def test_comparison_helper_detects_regression_without_live_model(self):
        frozen=Path('/Users/gurusharan/.agents/artifacts/bcl-115/frozen-0.1.37')
        if not frozen.exists(): self.skipTest('frozen 0.1.37 unavailable')
        p=subprocess.run([sys.executable,str(ROOT/'scripts/compare_skill.py'),str(ROOT),str(frozen)],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)

    def test_comparison_helper_rejects_router_and_eval_loss_against_chart_only_baseline(self):
        import compare_skill
        with tempfile.TemporaryDirectory() as tmp:
            frozen = Path(tmp) / "frozen"
            (frozen / "references").mkdir(parents=True)
            (frozen / "SKILL.md").write_text("Regenerate: `python3 scripts/statechart.py`\n", encoding="utf-8")
            (frozen / "references" / "collect.md").write_text("x\n", encoding="utf-8")
            regressed = Path(tmp) / "regressed"
            shutil.copytree(ROOT, regressed)
            skill = regressed / "SKILL.md"
            skill.write_text(skill.read_text().replace("| Step | When | Load | Run |", "| When | Load | Run |", 1), encoding="utf-8")
            (regressed / "evals/evals.json").unlink()
            self.assertEqual(compare_skill.score(frozen), 1)
            self.assertEqual(compare_skill.score(regressed), 2)
            self.assertFalse(compare_skill.keeps_router_and_evals(regressed))
            result = subprocess.run([sys.executable, str(ROOT / "scripts/compare_skill.py"), str(regressed), str(frozen)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("current=2/4 frozen=1/4", result.stdout)
            current = subprocess.run([sys.executable, str(ROOT / "scripts/compare_skill.py"), str(ROOT), str(frozen)], capture_output=True, text=True)
            self.assertEqual(current.returncode, 0, current.stdout + current.stderr)

    def test_comparison_helper_fails_on_removed_router_and_evals(self):
        frozen=Path('/Users/gurusharan/.agents/artifacts/bcl-115/frozen-0.1.37')
        if not frozen.exists(): self.skipTest('frozen 0.1.37 unavailable')
        import compare_skill
        with tempfile.TemporaryDirectory() as tmp:
            regressed=Path(tmp)/'skill'; shutil.copytree(ROOT,regressed)
            skill=regressed/'SKILL.md'; skill.write_text(skill.read_text().replace('| Step | When | Load | Run |','| When | Load | Run |',1))
            (regressed/'evals/evals.json').unlink()
            self.assertLess(compare_skill.score(regressed),compare_skill.score(ROOT))
            result=subprocess.run([sys.executable,str(ROOT/'scripts/compare_skill.py'),str(regressed),str(frozen)],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0,result.stdout+result.stderr)

    def test_shape_keeps_when_load_tables_and_skill_root(self):
        skill = SKILL.read_text()
        named = set(re.findall(r"references/([\w.-]+\.md)", skill))
        on_disk = {path.name for path in REFS.glob("*.md")}
        self.assertEqual(named, on_disk)
        self.assertEqual(on_disk, set())
        principles = (ROOT / "principles.md").read_text(encoding="utf-8")
        plugins = ROOT.parent.parent.parent
        sibling = plugins / "context-ledger/skills/context-ledger/principles.md"
        base = "\n".join(sibling.read_text(encoding="utf-8").splitlines()[:12]) + "\n"
        self.assertTrue(principles.startswith(base))
        specific = [line for line in principles[len(base):].splitlines() if line.strip()]
        self.assertGreaterEqual(len(specific), 3)
        self.assertLessEqual(len(specific), 6)
        self.assertEqual(specific, [
            "Blast radius. Check dependents before change.",
            "Independent lanes. Max 4. Dependent: next round.",
            "Evidence before closed. Fixed needs a verification ref.",
            "One fix group per job. A finding stays in one lane.",
            "Viewer port is chosen once. Never move or share it.",
        ])
        for path in [SKILL, *REFS.glob("*.md")]:
            lines = path.read_text(encoding="utf-8").splitlines()
            index = 0
            while index < len(lines):
                if not lines[index].startswith("|"):
                    index += 1
                    continue
                block = []
                while index < len(lines) and lines[index].startswith("|"):
                    block.append(lines[index])
                    index += 1
                data_rows = [line for line in block if not re.match(r"^\|\s*:?-{3,}", line)]
                self.assertLessEqual(len(data_rows) - 1, 5, path.name)
        for path in ROOT.rglob("*.py"):
            for match in re.finditer(r"parents\[\s*(\d+)\s*\]", path.read_text(encoding="utf-8")):
                self.assertLess(int(match.group(1)), 2, path)

    def test_shape_tool_lookup_uses_skill_refine_install(self):
        default = ROOT.parent.parent.parent / 'skill-refine/skills/skill-refine/scripts/skill_shape.py'
        tool = Path(os.environ['SKILL_SHAPE_PATH']) if os.environ.get('SKILL_SHAPE_PATH') else default
        self.assertTrue(tool.is_file(), f'skill_shape.py missing at {tool}')
        p=subprocess.run([sys.executable,str(tool),'--strict',str(ROOT)],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)

    def test_generated_chart_hashes_and_missing_or_wrong_hash_are_stale(self):
        chart=ROOT/'statechart.html'; rendered=statechart.render(); self.assertTrue(statechart.is_current(chart))
        self.assertRegex(rendered,r'data-source-hash="[0-9a-f]{64}"'); self.assertRegex(rendered,r'data-definition-hash="[0-9a-f]{64}"')
        digest=hashlib.sha256(b'SKILL.md\n'+SKILL.read_bytes()+b''.join(p.name.encode()+b'\n'+p.read_bytes() for p in sorted(REFS.glob('*.md')))).hexdigest(); self.assertIn(f'data-source-hash="{digest}"',rendered)
        dh=hashlib.sha256((ROOT/'scripts/workflow_definition.json').read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'chart.html'; p.write_text(rendered.replace(f'data-definition-hash="{dh}"','data-definition-hash="'+'0'*64+'"')); self.assertFalse(statechart.is_current(p))
            p.write_text(re.sub(r' data-definition-hash="[^"]+"','',rendered)); self.assertFalse(statechart.is_current(p))
            self.assertFalse(statechart.is_current(Path(tmp)/'missing.html'))

if __name__=='__main__': unittest.main()
