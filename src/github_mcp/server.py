"""FastMCP server assembly: lifecycle + registration of tools, resources and prompts."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import ValidationError

from github_mcp import __version__, prompts, resources
from github_mcp.client.github_client import GitHubClient
from github_mcp.config import Settings
from github_mcp.context import AppContext
from github_mcp.errors import InvalidInputError
from github_mcp.tools import files, issues, meta, pulls, repos
from github_mcp.tools._common import fail

logger = logging.getLogger(__name__)

INSTRUCTIONS = """GitHub tools for exploring repositories, issues and pull requests.

Typical flow: search_repositories (if the repo is unknown) -> get_repo_overview ->
list_issues / list_pull_requests / get_file_contents -> get_pr_diff_summary for one PR.
All tools except create_issue are read-only. create_issue defaults to dry_run=true; never
set dry_run=false without the user's explicit approval of the previewed issue.
Results are compact by design: if has_more or truncated is true, narrow the query rather
than asking for everything. On a rate_limited error, wait retry_after_seconds."""

_READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
_WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
)


class GitHubFastMCP(FastMCP):
    """FastMCP validates arguments BEFORE a tool body (and our tool_guard) runs, and reports
    failures as a raw multi-line pydantic traceback. Intercept that one case so bad arguments
    get the same compact, structured error as every other failure."""

    async def call_tool(self, name, arguments):  # type: ignore[no-untyped-def]
        try:
            return await super().call_tool(name, arguments)
        except ToolError as exc:
            if isinstance(exc.__cause__, ValidationError):
                problems = [
                    f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
                    for e in exc.__cause__.errors()[:5]
                ]
                return fail(
                    InvalidInputError(
                        "Invalid arguments", hint="Fix the arguments listed in details; "
                        "see the tool's input schema for formats.", details=problems,
                    )
                )
            raise


def create_server(
    settings: Settings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> FastMCP:
    """Build the server. ``transport`` lets tests and the benchmark inject a mock HTTP layer."""
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncIterator[AppContext]:
        client = GitHubClient(settings, transport=transport)
        logger.info(
            "github-mcp %s starting (auth=%s, writes=%s)",
            __version__, "token" if settings.authenticated else "none", settings.writes_enabled,
        )
        if not settings.authenticated:
            logger.warning(
                "No GITHUB_TOKEN set: public repos only, 60 requests/hour. "
                "Create a free token and add it to .env for 5,000/hour."
            )
        try:
            yield AppContext(settings=settings, client=client)
        finally:
            await client.aclose()  # always release the connection pool
            logger.info("github-mcp stopped")

    mcp = GitHubFastMCP(
        "github-mcp",
        instructions=INSTRUCTIONS,
        lifespan=lifespan,
        host=host,
        port=port,
        log_level=settings.log_level,
    )

    for tool in (
        repos.search_repositories,
        repos.get_repo_overview,
        files.get_file_contents,
        issues.list_issues,
        pulls.list_pull_requests,
        pulls.get_pr_diff_summary,
        meta.get_rate_limit_status,
    ):
        mcp.tool(annotations=_READ_ONLY)(tool)
    mcp.tool(annotations=_WRITE)(issues.create_issue)

    resources.register(mcp)
    prompts.register(mcp)
    return mcp