from typing import Annotated, Any
from urllib.parse import quote

from mcp.types import CallToolResult
from pydantic import Field

from github_mcp.models.inputs import Owner, Ref, Repo, RepoPath
from github_mcp.pruners.files import prune_directory, prune_file
from github_mcp.tools._common import ToolContext, get_app, ok, tool_guard

HARD_MAX_CHARS = 100_000


@tool_guard
async def get_file_contents(
    ctx: ToolContext,
    owner: Owner,
    repo: Repo,
    path: RepoPath = "",
    ref: Ref = None,
    max_chars: Annotated[
        int | None,
        Field(
            ge=500,
            le=HARD_MAX_CHARS,
            description="Cap on returned characters. Omit for the default (20,000). "
            "If the result says truncated=true, the file is longer than this.",
        ),
    ] = None,
) -> CallToolResult:
    """Read a file's text, or list a directory, at a given branch/tag/commit.

    Pass a directory path (or '' for the repo root) to get its entries; pass a file path to
    get its text. Binary files are detected and not returned. Large files are truncated and
    flagged with truncated=true. Use list_issues / list_pull_requests for discussions, not this.
    """
    app = get_app(ctx)
    limit = min(max_chars or app.settings.max_file_chars, HARD_MAX_CHARS)
    params = {"ref": ref} if ref else None

    raw: Any = await app.client.get_json(f"/repos/{owner}/{repo}/contents/{quote(path, safe='/')}", params)
    if isinstance(raw, list):
        return ok(prune_directory(raw, path=path or "/", ref=ref))
    return ok(prune_file(raw, ref=ref, max_chars=limit))