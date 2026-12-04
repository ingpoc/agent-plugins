---
name: skill-refine
description: Use when refining a skill's agent-facing text, checking principles shape, or gating a push on skill_shape.
---

# Skill refine

Editing this skill? Read [principles.md](principles.md) first so edits pass it.

Inventory claims, gate ablation on size, list never-opened files, and run the same shape check the pre-push hook runs. This pass reports. It does not edit the skill.

| When | Load |
| --- | --- |
| Every refine | [text-audit.md](references/text-audit.md) |
| Agent text over the size gate, or the skill is frequently loaded | [ablation.md](references/ablation.md) |
| A developer-observability trace is present | [never-opened.md](references/never-opened.md) |
| Before push | [pre-push.md](references/pre-push.md) |
| Thresholds for this repo | [config.md](references/config.md) |

Run `python3 scripts/refine.py <skill-dir>`.
Shape: `python3 scripts/skill_shape.py --strict <skill-dir>`.
Chart: `python3 scripts/statechart.py`, then `python3 scripts/statechart.py --check`.
