# Viewer

Every adopted-list `bcl` call ensures its per-list viewer, except a new list created by rollover: its viewer stays deferred until `bcl start` begins Collect. It starts or restarts `serve.py --data <live-file>` on an available loopback port and records port, pid, plugin version, live data path, report path, base directory, scripts directory, and started-at in the per-repo file `$BCL_STATE_DIR/viewers/<owner>--<repo>.json`. A viewer is reused only when all paths match the current list; an owned viewer for the same live file is restarted when its worktree or report changes. The viewer always serves the live file, not a stale in-repo snapshot.

Layout, type size, contrast, the pinned strip, and the needs-you queue are the render tests. Do not restate them here.

`bcl pause --reason "why"` pauses the round and refuses new jobs until `bcl resume`; repeats are no-ops.

Each repo has one saved `viewer_port`. Later lists, rollover, restart, and upgrade reuse it. If that port is occupied by anything else, `bcl` stops with an error and never picks another port. Never move or kill another list's viewer. `bcl start` adopts a viewer already listening on the saved port when its health identifies a list for this repo. A rollover from a list that is not yet Merged does not retarget the viewer; `bcl start` on the new list is that list's first start, on the same port. A rollover from a Merged list retargets the viewer to the successor on that port. A page load runs `bcl sync` (cached by the main commit, no timer). An open list beats a merged one, and a successor still waiting for Collect beats a merged source.

Recovery, if `bcl` cannot start the viewer: from the skill directory, `python3 scripts/serve.py --data /absolute/path/findings.json --port <the repo's saved viewer_port>`. `--inventory /absolute/path/inventory.json` supplies an inventory override. For one-off renders, `render.py --live` discovers installs, and `--now <ISO-8601>` injects a deterministic render time.
