# Pre-push

`.githooks/pre-push` runs `scripts/prepush_parity.py`. That command runs `skill_shape.py --strict` on each touched skill, then that skill's `scripts/test_*.py`, then `scripts/prepush.py`.

A principles line-count miss fails the shape check and stops there, so the hook does not go on to the suite. CI runs the same `skill_shape.py --strict` from `scripts/check.py`.
