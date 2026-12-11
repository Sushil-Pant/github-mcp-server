"""Tracks GitHub's X-RateLimit-* headers so we can avoid wasting calls once quota is gone.

GitHub keeps separate buckets ("core", "search", ...). The Search API in particular allows
only 30 requests/minute, so we track each bucket independently.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


def resource_for(url_or_path: str) -> str:
    """Which GitHub rate-limit bucket a request counts against."""
    path = urlparse(url_or_path).path
    return "search" if path.startswith("/search") else "core"


@dataclass
class RateLimitState:
    resource: str
    limit: int
    remaining: int
    reset_epoch: int

    def seconds_until_reset(self, now: float) -> float:
        return max(0.0, self.reset_epoch - now)


class RateLimitTracker:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._states: dict[str, RateLimitState] = {}

    def update_from_headers(self, headers: Mapping[str, str]) -> None:
        try:
            state = RateLimitState(
                resource=headers.get("x-ratelimit-resource", "core"),
                limit=int(headers["x-ratelimit-limit"]),
                remaining=int(headers["x-ratelimit-remaining"]),
                reset_epoch=int(headers["x-ratelimit-reset"]),
            )
        except (KeyError, ValueError):
            return  # not every response carries the headers
        self._states[state.resource] = state
        if state.remaining <= max(5, state.limit // 20):
            logger.warning(
                "GitHub rate limit low: %d/%d left in '%s' bucket",
                state.remaining, state.limit, state.resource,
            )

    def update_from_body(self, resources: Mapping[str, Any]) -> None:
        """Update from the /rate_limit endpoint body (its headers describe only one bucket)."""
        for name, info in resources.items():
            try:
                self._states[name] = RateLimitState(
                    resource=name,
                    limit=int(info["limit"]),
                    remaining=int(info["remaining"]),
                    reset_epoch=int(info["reset"]),
                )
            except (KeyError, TypeError, ValueError):
                continue

    def seconds_to_wait(self, resource: str) -> float:
        """Seconds until reset if the bucket is exhausted, else 0. Stale state self-heals."""
        state = self._states.get(resource)
        if state is None or state.remaining > 0:
            return 0.0
        return state.seconds_until_reset(self._clock())

    def snapshot(self) -> dict[str, dict[str, int]]:
        now = self._clock()
        return {
            name: {
                "limit": s.limit,
                "remaining": s.remaining,
                "reset_epoch": s.reset_epoch,
                "seconds_until_reset": int(s.seconds_until_reset(now)),
            }
            for name, s in self._states.items()
        }