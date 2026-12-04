# Changelog

## 0.1.0

First portable release. The checker previously lived only at `~/.agents/skills/skill-refine` on the Mini, so CI skipped it.

- Text audit on every refine: each claim is restates-code (delete), enforceable (test or lint, then delete the prose), or judgement (keep). The report is a claim / class / action table.
- Size-gated ablation: sets A full, B domain, and C minimal, three replicates. The larger set is kept only when its median wins by `prune_margin` (default 2). Under 20 KB, and not frequently loaded, the run is skipped and the reason is logged.
- Never-opened report from developer-observability traces. Unread reference files are deletion candidates. The report does not delete them.
- Pre-push parity: `.githooks/pre-push` runs `skill_shape.py --strict` and the tests of touched skills, then the existing gate. `scripts/check.py` uses this package's checker.
- `.skill-refine.toml` sets the principles line bounds, the ablation size gate, and the prune margin. A missing file uses the defaults.
