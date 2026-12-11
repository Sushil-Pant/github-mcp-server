import asyncio
from typing import Annotated, Any, Literal

from mcp.types import CallToolResult
from pydantic import Field

from github_mcp.errors import GitHubError
from github_mcp.models.inputs import Owner, Repo
from github_mcp.models.outputs import RepoSearchResult
from github_mcp.pruners.repos import prune_repo_overview, prune_repo_summary
from github_mcp.tools._common import ToolContext, get_app, ok, tool_guard


@tool_guard
async def search_repositories(
    ctx: ToolContext,
    query: Annotated[
        str,
        Field(
            min_length=1,
            max_length=256,
            description=(
                "Search terms, GitHub search syntax allowed, e.g. 'mcp server', "
                "'topic:fastapi', 'user:anthropics'. Do not put language/stars here; use the "
                "dedicated arguments."
            ),
        ),
    ],
    language: Annotated[
        str | None,
        Field(
            pattern=r"^[A-Za-z0-9+#.\- ]{1,40}$",
            description="Primary language filter, e.g. 'Python' or 'C++'. Omit for any language.",
        ),
    ] = None,
    min_stars: Annotated[
        int | None, Field(ge=0, le=10_000_000, description="Minimum star count. Omit for no minimum.")
    ] = None,
    sort: Annotated[
        Literal["best-match", "stars", "forks", "updated"],
        Field(description="Ranking. 'best-match' (default) is relevance; 'stars' for most popular."),
    ] = "best-match",
    limit: Annotated[int, Field(ge=1, le=30, description="Max repositories to return (default 10).")] = 10,
) -> CallToolResult:
    """Find GitHub repositories matching keywords. Returns a compact ranked list.

    Use when you do NOT yet know the exact repository. If you already have owner and repo
    names, call get_repo_overview instead. Counts against the stricter Search API quota
    (30 requests/minute).
    """
    client = get_app(ctx).client
    q = query.strip()
    if language:
        q += f' language:"{language}"' if " " in language else f" language:{language}"
    if min_stars:
        q += f" stars:>={min_stars}"

    params: dict[str, Any] = {"q": q}
    if sort != "best-match":
        params |= {"sort": sort, "order": "desc"}

    page = await client.paginate(
        "/search/repositories", params, items_key="items", max_items=limit, max_pages=1
    )
    total = page.total_count
    return ok(
        RepoSearchResult(
            total_matches=total,
            returned=len(page.items),
            has_more=page.has_more or (total is not None and total > len(page.items)),
            repositories=[prune_repo_summary(r) for r in page.items],
        )
    )


def _value_or_none(result: Any) -> Any:
    """For optional enrichment calls: a GitHub error becomes None, anything else is a real bug."""
    if isinstance(result, GitHubError):
        return None
    if isinstance(result, BaseException):
        raise result
    return result


@tool_guard
async def get_repo_overview(ctx: ToolContext, owner: Owner, repo: Repo) -> CallToolResult:
    """Get one compact snapshot of a repository: description, topics, language mix, stars/forks,
    license, default branch, last push, and open issue / pull request counts.

    Use first when the user asks 'what is this repo' or before drilling into issues, PRs or
    files. Needs the exact owner and repo name; use search_repositories to discover them.
    Read-only.
    """
    client = get_app(ctx).client
    base = f"/repos/{owner}/{repo}"
    results: list[Any] = list(
        await asyncio.gather(
            client.get_json(base),
            client.get_json(f"{base}/languages"),
            client.count(f"{base}/pulls", {"state": "open"}),
            return_exceptions=True,
        )
    )
    raw, languages, open_prs = results
    if isinstance(raw, BaseException):
        raise raw  # the repo itself failing (404, 401, rate limit) is the real error
    return ok(
        prune_repo_overview(
            raw, languages=_value_or_none(languages), open_pull_requests=_value_or_none(open_prs)
        )
    )