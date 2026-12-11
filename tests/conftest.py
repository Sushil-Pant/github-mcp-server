from __future__ import annotations

import httpx
import pytest

from github_mcp.client.github_client import GitHubClient
from github_mcp.client.retry import RetryPolicy
from github_mcp.config import Settings
from tests.replay import Fixtures

NOW = 1_000_000.0  # frozen clock for rate-limit math


@pytest.fixture(scope="session")
def fx() -> Fixtures:
    return Fixtures()


@pytest.fixture
def make_client():
    """Client factory with fake sleep + frozen clock + deterministic (max) jitter."""

    def factory(handler, *, sleeps: list[float] | None = None, **settings) -> GitHubClient:
        record = sleeps if sleeps is not None else []

        async def fake_sleep(seconds: float) -> None:
            record.append(round(seconds, 3))

        config = Settings(**settings)
        return GitHubClient(
            config,
            transport=httpx.MockTransport(handler),
            sleep=fake_sleep,
            clock=lambda: NOW,
            retry_policy=RetryPolicy(
                max_retries=config.max_retries,
                max_rate_limit_wait=config.max_rate_limit_wait,
                jitter=lambda cap: cap,
            ),
        )

    return factory