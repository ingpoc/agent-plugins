# Ablation

Sets, scored with 3 replicates: A full agent text, B domain (`principles.md` and `references/`), C minimal (`SKILL.md` only).

Pre-registered rule: compare B to C first and keep B only if its median is at least `prune_margin` above C. Then compare A to that winner the same way. Otherwise the smaller set wins.

Run this only when agent text is over `ablation_size_gate_bytes` or the skill is frequently loaded. Otherwise skip and log the byte count and the reason.
