# Config

A repo may keep `.skill-refine.toml` at its root. A missing file uses these defaults:

| Key | Default |
| --- | --- |
| principles_specific_min | 3 |
| principles_specific_max | 6 |
| ablation_size_gate_bytes | 20480 |
| prune_margin | 2 |
| frequent_load_min | 5 |
| frequently_loaded | false |

`frequently_loaded` true, or a trace that opens `SKILL.md` at least `frequent_load_min` times, runs ablation under the size gate.
