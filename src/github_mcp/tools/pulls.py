import asyncio
from typing import Annotated, Any, Literal

from mcp.types import CallToolResult
from pydantic import Field

from github_mcp.models.inputs import ItemState, Owner, Repo
from github_mcp.models.outputs import PullRequestList
from github_mcp.pruners.pulls import prune_pr_diff_summary, prune_pull_request
from github_mcp.tools._common import ToolContext, get_app, ok, tool_guard


@tool_guard
async def list_pull_requests(
    ctx: ToolContext,
    owner: Owner,
    repo: Repo,
    state: ItemState = "open",
    base: Annotated[
        str | None, Field(max_length=255, description="Only PRs targeting this base branch, e.g. 'main'.")
    ] = None,
    drafts: Annotated[
        Literal["include", "exclude", "only"],
        Field(description="Whether to include draft PRs. Default 'include'."),
    ] = "include",
    sort: Annotated[
        Literal["created", "updated", "popularity", "long-running"],
        Field(description="Sort key. Default 'updated' (most recently active first)."),
    ] = "updated",
    limit: Annotated[int, Field(ge=1, le=50, description="Max PRs to return (default 20).")] = 20,
) -> CallToolResult:
    """List pull requests with author, branches, draft status, labels, requested reviewers,
    auto-merge flag and age in days.

    This is a triage view. It does not include CI status or diffs: call get_pr_diff_summary
    for one specific PR to see what changed. Read-only.
    """
    params: dict[str, Any] = {"state": state, "sort": sort, "direction": "desc"}
    if base:
        params["base"] = base

    predicate = None
    if drafts == "exclude":
        predicate = lambda pr: not pr.get("draft")  # noqa: E731
    elif drafts == "only":
        predicate = lambda pr: bool(pr.get("draft"))  # noqa: E731

    page = await get_app(ctx).client.paginate(
        f"/repos/{owner}/{repo}/pulls", params, max_items=limit, max_pages=3, predicate=predicate
    )
    return ok(
        PullRequestList(
            repo=f"{owner}/{repo}",
            returned=len(page.items),
            has_more=page.has_more,
            pull_requests=[prune_pull_request(p) for p in page.items],
        )
    )


@tool_guard
async def get_pr_diff_summary(
    ctx: ToolContext,
    owner: Owner,
    repo: Repo,
    number: Annotated[int, Field(ge=1, description="Pull request number, e.g. 1234.")],
    include_patches: Annotated[
        bool,
        Field(description="Include a short excerpt of each file's diff. Default false (summary only)."),
    ] = False,
    max_files: Annotated[
        int, Field(ge=1, le=100, description="Max files to list, largest changes first (default 30).")
    ] = 30,
) -> CallToolResult:
    """Summarise what a pull request changes without returning the full diff.

    Gives per-file status and additions/deletions (largest first), exact totals, mergeable
    state, and heuristic risk notes (large change, CI/workflow edits, dependency changes,
    missing tests). Patches are omitted unless include_patches=true, and then capped per file.
    Read-only.
    """
    client = get_app(ctx).client
    base = f"/repos/{owner}/{repo}/pulls/{number}"
    pr, files = await asyncio.gather(
        client.get_json(base),
        client.paginate(f"{base}/files", max_items=300, max_pages=3),
    )
    return ok(
        prune_pr_diff_summary(
            pr, files.items, include_patches=include_patches, max_files=max_files
        )
    )