"""MCP Resources: addressable, read-only context a client can attach without a tool call.

Tools are model-controlled ("the LLM decides to call"); resources are application-controlled
("the user or client chooses to attach this"). READMEs and directory trees fit that model.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.fastmcp import FastMCP

from github_mcp.errors import GitHubError
from github_mcp.pruners.files import prune_directory
from github_mcp.tools._common import get_app, to_compact_json
from github_mcp.tools.meta import fetch_rate_limit

README_ACCEPT = "application/vnd.github.raw+json"


def _guard(fn: Callable[..., Awaitable[str]]) -> Callable[..., Awaitable[str]]:
    """Resource errors surface as JSON-RPC errors; keep the structured hint in the message."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> str:
        try:
            return await fn(*args, **kwargs)
        except GitHubError as err:
            raise ValueError(err.to_json()) from err

    return wrapper


def register(mcp: FastMCP) -> None:
    @mcp.resource(
        "github://repo/{owner}/{repo}/readme",
        name="repo_readme",
        title="Repository README",
        description="Decoded README text of a repository (truncated to the configured limit).",
        mime_type="text/markdown",
    )
    @_guard
    async def readme(owner: str, repo: str) -> str:
        app = get_app(mcp.get_context())
        text = await app.client.get_text(
            f"/repos/{owner}/{repo}/readme", accept=README_ACCEPT
        )
        limit = app.settings.max_file_chars
        if len(text) > limit:
            text = text[:limit] + f"\n\n[README truncated at {limit} characters]"
        return text

    @mcp.resource(
        "github://repo/{owner}/{repo}/tree",
        name="repo_tree",
        title="Repository top-level tree",
        description="Top-level files and directories of a repository's default branch.",
        mime_type="application/json",
    )
    @_guard
    async def tree(owner: str, repo: str) -> str:
        app = get_app(mcp.get_context())
        raw = await app.client.get_json(f"/repos/{owner}/{repo}/contents/")
        listing = prune_directory(raw, path="/", ref=None)
        return to_compact_json(listing.model_dump(mode="json"))

    @mcp.resource(
        "github://rate-limit",
        name="rate_limit",
        title="GitHub API rate limit",
        description="Current core/search quota and reset time. Free to read.",
        mime_type="application/json",
    )
    @_guard
    async def rate_limit() -> str:
        status = await fetch_rate_limit(get_app(mcp.get_context()).client)
        return to_compact_json(status.model_dump(mode="json"))