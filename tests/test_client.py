from __future__ import annotations

import httpx
import pytest

from github_mcp.client.pagination import page_number, parse_link_header, same_origin
from github_mcp.client.rate_limit import RateLimitTracker, resource_for
from github_mcp.errors import (
    RateLimitError,
    TransientError,
    WriteDisabledError,
)
from tests.conftest import NOW

RESET_FAR = str(int(NOW) + 3600)


def _json(data=None, status=200, **headers):
    return httpx.Response(status, json=data if data is not None else {"ok": True}, headers=headers)


# ----------------------------------------------------------------- auth & headers
async def test_sends_auth_and_version_headers(make_client):
    seen = {}

    def handler(req):
        seen.update(req.headers)
        return _json()

    await make_client(handler, github_token="tok123").get_json("/x")
    assert seen["authorization"] == "Bearer tok123"
    assert seen["x-github-api-version"] == "2022-11-28"
    assert "github-mcp-server" in seen["user-agent"]


async def test_no_auth_header_without_token(make_client):
    seen = {}
    await make_client(lambda r: (seen.update(r.headers), _json())[1]).get_json("/x")
    assert "authorization" not in seen


# ----------------------------------------------------------------- retries
async def test_retries_5xx_with_exponential_backoff(make_client):
    attempts, sleeps = [], []

    def handler(req):
        attempts.append(1)
        return httpx.Response(503) if len(attempts) < 3 else _json()

    assert await make_client(handler, sleeps=sleeps).get_json("/x") == {"ok": True}
    assert len(attempts) == 3
    assert sleeps == [0.5, 1.0]  # base 0.5 * 2^n, jitter pinned to its cap


async def test_gives_up_after_max_retries(make_client):
    attempts, sleeps = [], []

    def handler(req):
        attempts.append(1)
        return httpx.Response(502)

    with pytest.raises(TransientError) as exc:
        await make_client(handler, sleeps=sleeps, max_retries=2).get_json("/x")
    assert len(attempts) == 3 and exc.value.retryable


async def test_get_timeout_is_retried(make_client):
    attempts = []

    def handler(req):
        attempts.append(1)
        raise httpx.ReadTimeout("slow")

    with pytest.raises(TransientError):
        await make_client(handler, max_retries=3).get_json("/x")
    assert len(attempts) == 4


async def test_post_is_never_retried_on_timeout(make_client):
    attempts = []

    def handler(req):
        attempts.append(1)
        raise httpx.ReadTimeout("slow")

    client = make_client(handler, github_token="t", allow_writes=True)
    with pytest.raises(TransientError):
        await client.post_json("/x", {})
    assert len(attempts) == 1  # a retry could create a duplicate issue


async def test_non_retryable_status_fails_fast(make_client):
    attempts = []

    def handler(req):
        attempts.append(1)
        return httpx.Response(404, json={"message": "Not Found"})

    with pytest.raises(Exception):  # noqa: B017
        await make_client(handler).get_json("/x")
    assert len(attempts) == 1


# ----------------------------------------------------------------- rate limits
async def test_primary_rate_limit_raises_without_sleeping(make_client):
    sleeps = []
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-limit": "60", "x-ratelimit-reset": RESET_FAR}
    client = make_client(
        lambda r: httpx.Response(403, json={"message": "API rate limit exceeded"}, headers=headers),
        sleeps=sleeps,
    )
    with pytest.raises(RateLimitError) as exc:
        await client.get_json("/x")
    assert exc.value.retry_after_seconds == 3600
    assert sleeps == []  # too long to block a tool call


async def test_preemptive_guard_skips_network_when_exhausted(make_client):
    calls = []
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-limit": "60", "x-ratelimit-reset": RESET_FAR}

    def handler(req):
        calls.append(1)
        return httpx.Response(403, json={"message": "API rate limit exceeded"}, headers=headers)

    client = make_client(handler)
    for _ in range(3):
        with pytest.raises(RateLimitError):
            await client.get_json("/x")
    assert len(calls) == 1  # calls 2 and 3 never left the process


async def test_short_secondary_limit_is_waited_out(make_client):
    sleeps, n = [], []

    def handler(req):
        n.append(1)
        if len(n) == 1:
            return httpx.Response(
                403,
                json={"message": "You have exceeded a secondary rate limit"},
                headers={"retry-after": "2", "x-ratelimit-remaining": "40"},
            )
        return _json()

    assert await make_client(handler, sleeps=sleeps).get_json("/x") == {"ok": True}
    assert sleeps == [2.5]


async def test_search_and_core_buckets_are_independent(make_client):
    exhausted = {
        "x-ratelimit-remaining": "0", "x-ratelimit-limit": "30",
        "x-ratelimit-reset": RESET_FAR, "x-ratelimit-resource": "search",
    }

    def handler(req):
        if req.url.path.startswith("/search"):
            return httpx.Response(200, json={"items": []}, headers=exhausted)
        return _json()

    client = make_client(handler)
    await client.get_json("/search/repositories")
    assert await client.get_json("/repos/o/r") == {"ok": True}  # core still works
    with pytest.raises(RateLimitError):
        await client.get_json("/search/repositories")


def test_tracker_self_heals_after_reset():
    now = [100.0]
    t = RateLimitTracker(clock=lambda: now[0])
    t.update_from_headers(
        {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "160"}
    )
    assert t.seconds_to_wait("core") == 60
    now[0] = 161.0
    assert t.seconds_to_wait("core") == 0


def test_tracker_ignores_missing_headers():
    t = RateLimitTracker()
    t.update_from_headers({})
    assert t.snapshot() == {}


def test_resource_buckets():
    assert resource_for("/search/code") == "search"
    assert resource_for("https://api.github.com/search/issues?q=x") == "search"
    assert resource_for("/repos/o/r") == "core"


# ----------------------------------------------------------------- write allow-list
async def test_post_blocked_unless_writes_enabled(make_client):
    calls = []
    client = make_client(lambda r: (calls.append(1), _json())[1])
    with pytest.raises(WriteDisabledError):
        await client.post_json("/x", {})
    assert calls == []


async def test_writes_need_both_flag_and_token(make_client):
    for settings in ({"allow_writes": True}, {"github_token": "t"}):
        with pytest.raises(WriteDisabledError):
            await make_client(lambda r: _json(), **settings).post_json("/x", {})
    assert await make_client(lambda r: _json(), github_token="t", allow_writes=True).post_json("/x", {})


# ----------------------------------------------------------------- pagination
def test_parse_link_header():
    link = '<https://api.github.com/x?page=2>; rel="next", <https://api.github.com/x?page=9>; rel="last"'
    parsed = parse_link_header(link)
    assert parsed["next"].endswith("page=2") and page_number(parsed["last"]) == 9
    assert parse_link_header(None) == {} and parse_link_header("garbage") == {}


def test_same_origin():
    assert same_origin("https://api.github.com/a", "https://api.github.com")
    assert not same_origin("https://evil.example/a", "https://api.github.com")
    assert not same_origin("http://api.github.com/a", "https://api.github.com")


def _paged_handler():
    def handler(req):
        page = int(req.url.params.get("page", "1"))
        items = [{"id": page * 10 + i, "keep": i % 2 == 0} for i in range(4)]
        headers = {"link": f'<https://api.github.com/x?page={page + 1}>; rel="next"'} if page < 5 else {}
        return httpx.Response(200, json=items, headers=headers)

    return handler


async def test_paginate_follows_next_and_stops_at_max_items(make_client):
    result = await make_client(_paged_handler()).paginate("/x", max_items=6, max_pages=5)
    assert len(result.items) == 6 and result.has_more


async def test_paginate_respects_page_cap(make_client):
    result = await make_client(_paged_handler()).paginate("/x", max_items=100, max_pages=2)
    assert len(result.items) == 8 and result.has_more


async def test_paginate_predicate_counts_only_matches(make_client):
    result = await make_client(_paged_handler()).paginate(
        "/x", max_items=5, max_pages=3, predicate=lambda i: i["keep"]
    )
    assert len(result.items) == 5 and all(i["keep"] for i in result.items)


async def test_paginate_exact_fit_has_no_more(make_client):
    result = await make_client(
        lambda r: httpx.Response(200, json=[{"a": 1}, {"a": 2}])
    ).paginate("/x", max_items=2)
    assert len(result.items) == 2 and not result.has_more


async def test_paginate_ignores_off_host_next_link(make_client):
    link = {"link": '<https://evil.example/x?page=2>; rel="next"'}
    result = await make_client(lambda r: httpx.Response(200, json=[{"id": 1}], headers=link)).paginate(
        "/x", max_items=10, max_pages=3
    )
    assert len(result.items) == 1 and not result.has_more


async def test_paginate_unwraps_search_envelope(make_client):
    result = await make_client(
        lambda r: _json({"total_count": 42, "items": [{"id": 1}]})
    ).paginate("/search/x", items_key="items", max_items=5)
    assert result.total_count == 42 and result.items == [{"id": 1}]


async def test_count_uses_last_page_from_link(make_client):
    link = {"link": '<https://api.github.com/x?per_page=1&page=2>; rel="next", '
                    '<https://api.github.com/x?per_page=1&page=37>; rel="last"'}
    calls = []

    def handler(req):
        calls.append(req.url.params["per_page"])
        return httpx.Response(200, json=[{}], headers=link)

    assert await make_client(handler).count("/x") == 37
    assert calls == ["1"]


async def test_count_without_link_counts_items(make_client):
    assert await make_client(lambda r: httpx.Response(200, json=[{}])).count("/x") == 1