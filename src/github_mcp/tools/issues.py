from typing import Annotated, Any, Literal

from mcp.types import CallToolResult
from pydantic import Field

from github_mcp.errors import WriteDisabledError
from github_mcp.models.inputs import CreateIssuePayload, ItemState, LabelName, Owner, Repo
from github_mcp.models.outputs import IssueCreated, IssueCreationPreview, IssueList
from github_mcp.pruners.issues import is_real_issue, prune_issue
from github_mcp.tools._common import ToolContext, get_app, ok, tool_guard


@tool_guard
async def list_issues(
    ctx: ToolContext,
    owner: Owner,
    repo: Repo,
    state: ItemState = "open",
    labels: Annotated[
        list[LabelName] | None,
        Field(max_length=10, description="Only issues having ALL of these labels, e.g. ['bug']."),
    ] = None,
    assignee: Annotated[
        str | None,
        Field(max_length=39, description="Login to filter by, or 'none' for unassigned issues."),
    ] = None,
    sort: Annotated[
        Literal["created", "updated", "comments"],
        Field(description="Sort key, newest/most first. Default 'updated'."),
    ] = "updated",
    limit: Annotated[int, Field(ge=1, le=50, description="Max issues to return (default 20).")] = 20,
    include_body: Annotated[
        bool, Field(description="Include a 300-character preview of each issue body. Default false.")
    ] = False,
) -> CallToolResult:
    """List issues in a repository (pull requests are excluded; use list_pull_requests for those).

    Returns number, title, state, author, labels, assignees, comment count and dates. Set
    include_body=true only when titles are not enough, since it costs more tokens. Read-only.
    """
    params: dict[str, Any] = {"state": state, "sort": sort, "direction": "desc"}
    if labels:
        params["labels"] = ",".join(labels)
    if assignee:
        params["assignee"] = assignee

    page = await get_app(ctx).client.paginate(
        f"/repos/{owner}/{repo}/issues", params, max_items=limit, max_pages=3, predicate=is_real_issue
    )
    return ok(
        IssueList(
            repo=f"{owner}/{repo}",
            returned=len(page.items),
            has_more=page.has_more,
            issues=[prune_issue(i, include_body=include_body) for i in page.items],
        )
    )


@tool_guard
async def create_issue(
    ctx: ToolContext,
    owner: Owner,
    repo: Repo,
    title: Annotated[str, Field(min_length=1, max_length=256, description="Issue title, 1-256 characters.")],
    body: Annotated[
        str | None, Field(max_length=20_000, description="Issue body in Markdown. Optional.")
    ] = None,
    labels: Annotated[
        list[LabelName] | None, Field(max_length=10, description="Label names to apply (max 10). Optional.")
    ] = None,
    assignees: Annotated[
        list[str] | None, Field(max_length=5, description="GitHub logins to assign (max 5). Optional.")
    ] = None,
    dry_run: Annotated[
        bool,
        Field(
            description=(
                "DEFAULT TRUE: only validate and preview, nothing is created. Set false ONLY "
                "after the user has seen the preview and explicitly approved creating the issue."
            )
        ),
    ] = True,
) -> CallToolResult:
    """Create a GitHub issue. This is the only tool that WRITES.

    Workflow: call once with dry_run=true (the default) to validate and preview, show the
    user the preview, and only after explicit approval call again with identical arguments
    and dry_run=false. Real creation also requires the server to be started with
    GITHUB_ALLOW_WRITES=true and a token; otherwise it returns a writes_disabled error.
    """
    app = get_app(ctx)
    payload = CreateIssuePayload(
        title=title, body=body, labels=labels or [], assignees=assignees or []
    )
    request_body = payload.to_github()
    target = f"{owner}/{repo}"
    endpoint = f"/repos/{owner}/{repo}/issues"

    if dry_run:
        # Read-only checks: surfaces 404 / auth problems now, before the user approves.
        repo_info = await app.client.get_json(f"/repos/{owner}/{repo}")
        checks = ["Arguments valid", "Repository exists and is visible to the token"]
        if repo_info.get("archived"):
            checks.append("WARNING: repository is archived; GitHub will reject new issues")
        if repo_info.get("has_issues") is False:
            checks.append("WARNING: issues are disabled on this repository")
        if not app.settings.authenticated:
            checks.append("WARNING: no GITHUB_TOKEN configured; creating would fail")

        next_step = (
            "Show this preview to the user. If they approve, call create_issue again with the "
            "same arguments and dry_run=false."
        )
        if not app.settings.writes_enabled:
            next_step += (
                " NOTE: writes are currently disabled; the user must set GITHUB_ALLOW_WRITES=true "
                "and provide a token first."
            )
        return ok(
            IssueCreationPreview(
                target=target,
                would_create=request_body,
                checks=checks,
                writes_enabled=app.settings.writes_enabled,
                next_step=next_step,
            )
        )

    if not app.settings.writes_enabled:
        raise WriteDisabledError("Issue creation is disabled on this server")

    created = await app.client.post_json(endpoint, request_body)
    return ok(IssueCreated(number=created["number"], url=created["html_url"], title=created["title"]))