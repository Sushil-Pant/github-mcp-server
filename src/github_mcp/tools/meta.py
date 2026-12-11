from typing import Any

from mcp.types import CallToolResult

from github_mcp.client.github_client import GitHubClient
from github_mcp.models.outputs import RateBucket, RateLimitStatus
from github_mcp.tools._common import ToolContext, get_app, ok, tool_guard


async def fetch_rate_limit(client: GitHubClient) -> RateLimitStatus:
    """Shared by the tool and the github://rate-limit resource. Calling /rate_limit is free:
    it does not count against the quota."""
    body: Any = await client.get_json("/rate_limit")
    client.rate.update_from_body(body.get("resources", {}))
    snapshot = client.rate.snapshot()

    def bucket(name: str) -> RateBucket | None:
        s = snapshot.get(name)
        if s is None:
            return None
        return RateBucket(
            limit=s["limit"], remaining=s["remaining"], resets_in_seconds=s["seconds_until_reset"]
        )

    core = bucket("core")
    if core is None:
        advice = "Rate limit information unavailable."
    elif core.remaining == 0:
        advice = f"Core quota exhausted. Stop calling GitHub tools for {core.resets_in_seconds}s."
    elif core.remaining <= max(10, core.limit // 10):
        advice = "Core quota is low. Prefer fewer, more targeted calls and smaller limits."
    else:
        advice = "Plenty of quota left."
    if not client.settings.authenticated:
        advice += " Unauthenticated (60/hour); setting GITHUB_TOKEN raises this to 5,000."
    return RateLimitStatus(
        authenticated=client.settings.authenticated, core=core, search=bucket("search"), advice=advice
    )


@tool_guard
async def get_rate_limit_status(ctx: ToolContext) -> CallToolResult:
    """Report remaining GitHub API quota (core and search) and when it resets.

    Free to call: it does not consume quota. Use before a large batch of calls, or after a
    rate_limited error, to decide how long to wait.
    """
    return ok(await fetch_rate_limit(get_app(ctx).client))