"""Async GitHub REST client: auth, timeouts, retries, rate-limit awareness, pagination.

Knows nothing about MCP. Tools talk to GitHub only through this class.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from github_mcp.client.pagination import page_number, parse_link_header, same_origin
from github_mcp.client.rate_limit import RateLimitTracker, resource_for
from github_mcp.client.retry import RetryPolicy
from github_mcp.config import Settings
from github_mcp.errors import (
    GitHubError,
    RateLimitError,
    TransientError,
    UpstreamError,
    WriteDisabledError,
    error_from_response,
)

logger = logging.getLogger(__name__)

API_VERSION = "2022-11-28"


@dataclass
class PageResult:
    items: list[Any] = field(default_factory=list)
    has_more: bool = False
    total_count: int | None = None


class GitHubClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.time,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        self.settings = settings
        self.rate = RateLimitTracker(clock)
        self._clock = clock
        self._sleep = sleep
        self._policy = retry_policy or RetryPolicy(
            max_retries=settings.max_retries, max_rate_limit_wait=settings.max_rate_limit_wait
        )
        # Method allow-list: read paths physically cannot issue a write.
        self._allowed_methods = frozenset({"GET", "POST"} if settings.writes_enabled else {"GET"})

        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": settings.user_agent,
        }
        if settings.github_token:
            headers["Authorization"] = f"Bearer {settings.github_token}"

        self._http = httpx.AsyncClient(
            base_url=settings.api_base_url,
            headers=headers,
            timeout=httpx.Timeout(settings.request_timeout, connect=settings.connect_timeout),
            transport=transport,
            follow_redirects=True,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ public API

    async def get_json(
        self, path: str, params: dict[str, Any] | None = None, *, accept: str | None = None
    ) -> Any:
        response = await self._send("GET", path, params=params, accept=accept)
        return self._decode(response)

    async def get_text(
        self, path: str, params: dict[str, Any] | None = None, *, accept: str
    ) -> str:
        return (await self._send("GET", path, params=params, accept=accept)).text

    async def post_json(self, path: str, payload: dict[str, Any]) -> Any:
        return self._decode(await self._send("POST", path, json=payload))

    async def count(self, path: str, params: dict[str, Any] | None = None) -> int:
        """Count items of a list endpoint with ONE request, via the Link header's last page."""
        response = await self._send("GET", path, params={**(params or {}), "per_page": 1})
        last = parse_link_header(response.headers.get("link")).get("last")
        if last and (n := page_number(last)) is not None:
            return n
        data = self._decode(response)
        return len(data) if isinstance(data, list) else 0

    async def paginate(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        items_key: str | None = None,
        max_items: int = 30,
        max_pages: int = 3,
        predicate: Callable[[Any], bool] | None = None,
    ) -> PageResult:
        """Collect up to ``max_items`` items, following ``rel="next"`` for at most ``max_pages``.

        ``items_key`` is for wrapped responses (Search API: ``{"items": [...]}``).
        ``predicate`` filters client-side; max_items counts only items that pass it.
        """
        # With a client-side filter we fetch full pages to waste fewer requests.
        query: dict[str, Any] | None = {
            **(params or {}),
            "per_page": 100 if predicate else min(100, max(1, max_items)),
        }
        url = path
        result = PageResult()

        for page_index in range(max_pages):
            response = await self._send("GET", url, params=query)
            data = self._decode(response)
            batch = data[items_key] if items_key else data
            if items_key:
                result.total_count = data.get("total_count")
            if not isinstance(batch, list):
                raise UpstreamError("Unexpected response shape from GitHub (expected a list)")

            next_url = parse_link_header(response.headers.get("link")).get("next")
            if next_url and not same_origin(next_url, str(self._http.base_url)):
                next_url = None

            for item in batch:
                if predicate and not predicate(item):
                    continue
                if len(result.items) >= max_items:
                    result.has_more = True
                    return result
                result.items.append(item)

            if len(result.items) >= max_items:
                result.has_more = next_url is not None
                return result
            if next_url is None:
                return result
            if page_index == max_pages - 1:
                result.has_more = True
                return result
            url, query = next_url, None  # next_url already carries its query string
        return result

    # ------------------------------------------------------------------ internals

    @staticmethod
    def _decode(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            raise UpstreamError("GitHub returned a non-JSON response") from exc

    async def _send(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        accept: str | None = None,
    ) -> httpx.Response:
        if method not in self._allowed_methods:
            raise WriteDisabledError(f"{method} requests are disabled in the current configuration")

        headers = {"Accept": accept} if accept else None
        resource = resource_for(url)
        attempt = 0

        while True:
            # Pre-emptive guard: don't spend a request we know will be rejected.
            if (wait := self.rate.seconds_to_wait(resource)) > 0:
                if not self._policy.will_wait_for_rate_limit(wait):
                    raise self._exhausted_error(resource, wait)
                logger.info("Rate limit exhausted; sleeping %.1fs until reset", wait)
                await self._sleep(wait + 0.5)

            error: GitHubError
            started = time.perf_counter()
            try:
                response = await self._http.request(
                    method, url, params=params, json=json, headers=headers
                )
            except httpx.TimeoutException as exc:
                error = TransientError(f"Request to GitHub timed out ({type(exc).__name__})")
            except httpx.TransportError as exc:
                error = TransientError(f"Network error talking to GitHub ({type(exc).__name__})")
            else:
                logger.debug(
                    "%s %s -> %d (%.0f ms)",
                    method, url, response.status_code, (time.perf_counter() - started) * 1000,
                )
                if not url.endswith("/rate_limit"):
                    self.rate.update_from_headers(response.headers)
                if response.status_code < 400:
                    return response
                error = error_from_response(
                    response.status_code,
                    response.headers,
                    self._safe_json(response),
                    authenticated=self.settings.authenticated,
                    now=self._clock(),
                )

            if attempt >= self._policy.max_retries or not self._should_retry(method, error):
                raise error
            delay = (
                float(error.retry_after_seconds or 0) + 0.5
                if isinstance(error, RateLimitError)
                else self._policy.backoff(attempt)
            )
            logger.info("Retrying %s %s in %.1fs (%s)", method, url, delay, error.code)
            await self._sleep(delay)
            attempt += 1

    def _should_retry(self, method: str, error: GitHubError) -> bool:
        if isinstance(error, RateLimitError):
            # Rejected requests were never processed, so retrying is safe even for POST.
            return self._policy.will_wait_for_rate_limit(error.retry_after_seconds)
        if isinstance(error, TransientError):
            # Never auto-retry a write: a timeout may mean it succeeded (duplicate issue risk).
            return method == "GET"
        return False

    def _exhausted_error(self, resource: str, wait: float) -> RateLimitError:
        seconds = max(1, int(wait))
        hint = f"Quota for GitHub's '{resource}' bucket is exhausted. Wait {seconds}s before retrying."
        if not self.settings.authenticated:
            hint += " No token is configured (60 requests/hour); setting GITHUB_TOKEN raises this to 5,000."
        return RateLimitError(
            f"GitHub '{resource}' rate limit exhausted (no request sent)",
            hint=hint,
            retry_after_seconds=seconds,
        )

    @staticmethod
    def _safe_json(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            return None