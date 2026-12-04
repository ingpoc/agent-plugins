# skill-refine

Refine a skill's agent-facing text and fail a push when `principles.md` leaves the allowed shape.

Portable [Agent Plugin](https://agent-plugins.org/specification). Install: [`AGENTS.md`](AGENTS.md). Collection routing: repo-root `AGENTS.md`.

## Overview

**Purpose.** Every refine writes a claim / class / action table, runs ablation only when the agent text is over the size gate or the skill is frequently loaded, and lists reference files a developer-observability trace never opened. The pre-push hook and CI share `skill_shape.py --strict`.

**Requirements.** `python3` only, standard library. No MCP server.

**Workflow command.** `python3 skills/skill-refine/scripts/refine.py <skill-dir>`. The command prints a JSON report and does not edit the skill.

**Install.** [`AGENTS.md`](AGENTS.md).

**Configuration.** Optional `.skill-refine.toml` at the skill repo root. Missing file: `principles_specific_min` 3, `principles_specific_max` 6, `ablation_size_gate_bytes` 20480, `prune_margin` 2, `frequent_load_min` 5, `frequently_loaded` false.

**Network endpoints, permissions and credentials.** None. Traces are local files the caller passes with `--traces`.

**Testing.** From `skills/skill-refine`: `python3 -m unittest discover -s scripts -p 'test_*.py'`.

**License.** MIT (repository root [`LICENSE`](../../LICENSE)).

## Versions

Version-by-version notes are in [CHANGELOG.md](CHANGELOG.md).

## Benchmarks

This plugin has no 0–10 benchmark suite yet. Scores stay **unmeasured**.

| Axis | Score |
| --- | --- |
| Reliability | unmeasured |
| Robustness | unmeasured |
| Context efficiency | unmeasured |
| Speed | unmeasured |
| Efficiency | unmeasured |

### Reliability

Repeatable pass rate. Spread penalty when p95/p50 duration > 1.5.

### Robustness

Fraction of repeats that stay on the owner path (`measured.robust`).

### Context efficiency

Proof bytes / driver RPCs vs floor (`token_efficiency`). Compact query/diff, no chat dumps.

### Speed

Wall time and per-step latency vs floors.

### Efficiency

Round-trips and bytes versus a floor. Prefer one asserted run over a dump of the skill.
