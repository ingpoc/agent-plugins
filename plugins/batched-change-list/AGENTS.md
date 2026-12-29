# batched-change-list — install

This directory is the portable [Agent Plugin](https://agent-plugins.org/specification). Load this folder (`plugin.json` here). Do not load the collection root. Do not add `.codex-plugin/`.

Collection routing: repo-root `AGENTS.md`. Client load path: [compatible-clients](https://agent-plugins.org/compatible-clients) → that client's setup page.

## What ships

`bin/bcl` is the stage entrypoint and `bin/bcl-hook` provides repository git-hook freshness checks. When `bcl` is not on PATH, run this plugin's `bin/bcl`. Session start and stop run `bcl sync`, and the git hook does the same before its freshness check. The skill folder holds `SKILL.md`, `principles.md`, stdlib Python scripts, one HTML template, an example tracker and their tests. There is no `mcp.json` or install script. `bcl` starts a per-list viewer on an available loopback port and records its port, pid, package version, data path and start time under `$BCL_STATE_DIR/viewers` (`~/.agents/state/batched-change-list` by default).

Requires `python3` (standard library only). Nothing else to install or configure after the client loads the plugin.

`bcl install-local` refreshes `~/.agents/plugins/batched-change-list` and the Cursor/Codex plugin caches. It does not copy into `~/.agents/skills/batched-change-list`; load this plugin folder instead.

## After the client has loaded this package

1. Confirm the skill is listed: `batched-change-list`. If the client lists plugins but not their skills, its skill discovery is off; fix that in the client, not by copying this folder elsewhere.
2. Copy `skills/batched-change-list/examples/findings.json` into the product repo, then run `bin/bcl --data <tracker.json> adopt` when `bcl` is not on PATH. The live tracker is outside git; successful stages snapshot JSON and HTML and commit them only in the adopting home worktree.
3. For chart or docs-only changes, regenerate the chart if affected and check it with `python3 scripts/statechart.py --check` from the skill directory. For runtime changes, run affected tests as you work and the full suite once on the final candidate before shipping:

```sh
cd skills/batched-change-list
python3 -m unittest discover -s scripts -p 'test_*.py'
```

4. If the client installs a copy outside this folder, that copy is the one the agent loads. Refresh it after a version bump; never edit the installed copy.

## Merge authorization (owner opt-in)

This package ships **no** standing authorization to merge. With nothing recorded here, the skill stops after a verified-fix report and asks before merging, publishing, installing or sending anything.

An owner who wants the original hands-off rule records it in the product repository’s applicable agent instructions, for example its `AGENTS.md`:

> Standing authorization: when at least 15 distinct findings in the current PR are `verified_fixed`, finish accessible verification, commit and push the verified-fix report, and merge to `main` after required checks and reviews pass. Verify the merge, then fast-forward the local `main` without overwriting local changes. Explicit instructions and project restrictions override this.

The skill checks the applicable product repository instructions for this policy. Add it only for a repository where an autonomous merge of a fix PR is acceptable; do not edit the installed plugin copy.

Behavior: `skills/batched-change-list/SKILL.md`.
