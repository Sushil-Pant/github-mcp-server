"""Retry policy: exponential backoff with full jitter."""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0
    # Only sleep through a rate limit if the wait is short; otherwise surface it to the LLM
    # immediately instead of blocking a tool call for minutes.
    max_rate_limit_wait: float = 5.0
    jitter: Callable[[float], float] = field(default=lambda cap: random.uniform(0, cap), repr=False)

    def backoff(self, attempt: int) -> float:
        """Delay before retry number ``attempt`` (0-based): uniform(0, min(cap, base * 2^n))."""
        return self.jitter(min(self.max_delay, self.base_delay * (2**attempt)))

    def will_wait_for_rate_limit(self, seconds: float | None) -> bool:
        return seconds is not None and seconds <= self.max_rate_limit_wait