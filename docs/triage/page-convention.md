# Change-list triage pages

An open agent-plugins pull request `N` keeps two files in step:

- `docs/triage/pr-N-findings.json`, with `tracking.pull_request.url` pointing at `/pull/N`
- `docs/triage/pr-N.html`, produced by `plugins/batched-change-list/skills/batched-change-list/scripts/render.py` with no `--live`

Do not hand-edit the page. `scripts/check.py` rejects the head when that pair is missing or the HTML differs from a fresh render. Earlier `pr-*.html` snapshots stay frozen. The rule is in `plugins/batched-change-list/skills/batched-change-list/references/review.md`.

The list home is a new worktree, one task per branch. From the canonical checkout:

```sh
git fetch origin-cursor
git worktree add <worktree_root>/agent-plugins/<task> -b <harness>/<task> origin-cursor/main
```

`<checkout_root>/agent-plugins` stays the canonical checkout. Paths come from `~/.agents/machine.toml`. See `docs/dev-lifecycle.md`. The successor of #124 used the task name `bcl-after-124` under `<worktree_root>/agent-plugins/`.
