"""One clock for a call. Every socket uses what is left. Nothing starts a new budget."""

from __future__ import annotations

import time


class CallBudget:
    def __init__(self, seconds: float) -> None:
        if seconds <= 0 or seconds != seconds or seconds == float("inf"):
            raise ValueError("deadline must be a positive finite number of seconds")
        self.seconds = seconds
        self.started = time.monotonic()

    def remaining(self) -> float:
        left = self.seconds - (time.monotonic() - self.started)
        return left if left > 0 else 0.0

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)
