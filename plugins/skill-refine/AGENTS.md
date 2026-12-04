# skill-refine — install

This directory is the portable [Agent Plugin](https://agent-plugins.org/specification). Load this folder (`plugin.json` here). Do not load the collection root. Do not add `.codex-plugin/`.

Collection routing: repo-root `AGENTS.md`. Client load path: [compatible-clients](https://agent-plugins.org/compatible-clients) → that client's setup page.

## What ships

The skill folder holds `SKILL.md`, `principles.md`, the reference notes, and stdlib Python for the refine report, `skill_shape.py --strict`, and the state chart. There is no `mcp.json`. A repo may add `.skill-refine.toml`; a missing file uses the defaults in `skills/skill-refine/references/config.md`.

Requires `python3` (standard library only). Nothing else to install after the client loads the plugin.

## After the client has loaded this package

1. Confirm the skill is listed: `skill-refine`. If the client lists plugins but not their skills, fix discovery in the client.
2. From `skills/skill-refine`, check the chart and the suite:

```sh
python3 scripts/statechart.py --check
python3 scripts/skill_shape.py --strict .
python3 -m unittest discover -s scripts -p 'test_*.py'
```

3. The collection pre-push hook runs `skills/skill-refine/scripts/prepush_parity.py`, which is this package's `skill_shape.py --strict` plus tests of the skills the push touches. `scripts/check.py` runs the same checker.

Behavior: `skills/skill-refine/SKILL.md`.
