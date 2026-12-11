from __future__ import annotations

import json

import httpx
import pytest

from github_mcp.client.pagination import page_number, parse_link_header
from github_mcp.models.outputs import (
    DirectoryListing,
    FileContents,
    IssueList,
    PRDiffSummary,
    PullRequestList,
    RateLimitStatus,
    RepoOverview,
    RepoSearchResult,
)
from tests.helpers import call, open_session
from tests.replay import replay_transport

OWNER, REPO = "modelcontextprotocol", "python-sdk"
READ_TOOLS = {
    "search_repositories", "get_repo_overview", "get_file_contents", "list_issues",
    "list_pull_requests", "get_pr_diff_summary", "get_rate_limit_status",
}


@pytest.fixture
def transport(fx):
    methods: list[str] = []

    def spy(request: httpx.Request, _size: int) -> None:
        methods.append(request.method)

    t = replay_transport(fx, on_response=spy)
    t.methods = methods  # type: ignore[attr-defined]
    return t


# ----------------------------------------------------------------- discovery
async def test_tool_catalog_and_annotations(transport):
    async with open_session(transport) as s:
        tools = {t.name: t for t in (await s.list_tools()).tools}
    assert set(tools) == READ_TOOLS | {"create_issue"}
    assert all(tools[n].annotations.readOnlyHint for n in READ_TOOLS)
    assert tools["create_issue"].annotations.readOnlyHint is False
    assert tools["create_issue"].annotations.destructiveHint is False


async def test_every_tool_has_a_real_description_and_described_params(transport):
    async with open_session(transport) as s:
        tools = (await s.list_tools()).tools
    for t in tools:
        assert t.description and len(t.description) > 60, t.name
        for name, schema in t.inputSchema["properties"].items():
            assert schema.get("description"), f"{t.name}.{name} has no description"


async def test_dry_run_defaults_to_true_in_schema(transport):
    async with open_session(transport) as s:
        tool = next(t for t in (await s.list_tools()).tools if t.name == "create_issue")
    assert tool.inputSchema["properties"]["dry_run"]["default"] is True
    assert "dry_run" not in tool.inputSchema["required"]


# ----------------------------------------------------------------- read tools on real payloads
async def test_search_repositories(transport, fx):
    async with open_session(transport) as s:
        result, data = await call(s, "search_repositories", query="mcp server", language="Python",
                                  min_stars=1000, sort="stars", limit=10)
    assert not result.isError
    out = RepoSearchResult.model_validate(data)
    assert out.returned == 10 == len(out.repositories)
    assert out.total_matches == fx.body("search_repos")["total_count"]
    assert out.has_more  # 99 matches, 10 returned


async def test_get_repo_overview(transport, fx):
    async with open_session(transport) as s:
        result, data = await call(s, "get_repo_overview", owner=OWNER, repo=REPO)
    assert not result.isError
    out = RepoOverview.model_validate(data)
    assert out.full_name == f"{OWNER}/{REPO}"
    last_url = parse_link_header(fx.entry("pulls_count")["link"])["last"]
    expected_prs = page_number(last_url)  # per_page=1, so last page number == PR count
    assert expected_prs and expected_prs > 1
    assert out.open_pull_requests == expected_prs
    assert out.open_issues == max(0, fx.body("repo")["open_issues_count"] - expected_prs)
    assert out.languages_pct and out.default_branch


async def test_get_file_contents_file_and_directory(transport, fx):
    async with open_session(transport) as s:
        _, file_data = await call(s, "get_file_contents", owner=OWNER, repo=REPO, path="README.md")
        _, dir_data = await call(s, "get_file_contents", owner=OWNER, repo=REPO)
    f = FileContents.model_validate(file_data)
    assert f.content.strip() == fx.body("readme_raw")["__text__"].strip()
    d = DirectoryListing.model_validate(dir_data)
    assert any(e.name == "README.md" for e in d.entries)


async def test_list_issues_excludes_prs(transport, fx):
    expected = [i["number"] for i in fx.body("issues_list") if "pull_request" not in i]
    async with open_session(transport) as s:
        result, data = await call(s, "list_issues", owner=OWNER, repo=REPO, limit=30)
    out = IssueList.model_validate(data)
    assert not result.isError
    assert [i.number for i in out.issues] == expected


async def test_list_issues_include_body_is_opt_in(transport):
    async with open_session(transport) as s:
        _, off = await call(s, "list_issues", owner=OWNER, repo=REPO, limit=5)
        _, on = await call(s, "list_issues", owner=OWNER, repo=REPO, limit=5, include_body=True)
    assert all("body_preview" not in i for i in off["issues"])
    assert any("body_preview" in i for i in on["issues"])


async def test_list_pull_requests_and_draft_filter(transport, fx):
    async with open_session(transport) as s:
        _, data = await call(s, "list_pull_requests", owner=OWNER, repo=REPO, limit=10)
        _, no_drafts = await call(s, "list_pull_requests", owner=OWNER, repo=REPO, limit=10, drafts="exclude")
        _, only = await call(s, "list_pull_requests", owner=OWNER, repo=REPO, limit=10, drafts="only")
    out = PullRequestList.model_validate(data)
    n_drafts = sum(bool(p.get("draft")) for p in fx.body("pulls_list"))
    assert out.returned == 10
    assert len(no_drafts["pull_requests"]) == 10 - n_drafts
    assert len(only.get("pull_requests", [])) == n_drafts


async def test_get_pr_diff_summary(transport, fx):
    number = fx.meta["pr_number"]
    async with open_session(transport) as s:
        result, data = await call(s, "get_pr_diff_summary", owner=OWNER, repo=REPO, number=number)
    out = PRDiffSummary.model_validate(data)
    assert not result.isError and out.number == number
    assert out.files_changed == fx.body("pr_detail")["changed_files"]


async def test_rate_limit_status_tool(transport):
    async with open_session(transport) as s:
        _, data = await call(s, "get_rate_limit_status")
    out = RateLimitStatus.model_validate(data)
    assert out.core and out.core.limit > 0 and out.advice


async def test_read_tools_only_ever_issue_get(transport, fx):
    number = fx.meta["pr_number"]
    async with open_session(transport) as s:
        await call(s, "search_repositories", query="mcp")
        await call(s, "get_repo_overview", owner=OWNER, repo=REPO)
        await call(s, "get_file_contents", owner=OWNER, repo=REPO, path="README.md")
        await call(s, "list_issues", owner=OWNER, repo=REPO)
        await call(s, "list_pull_requests", owner=OWNER, repo=REPO)
        await call(s, "get_pr_diff_summary", owner=OWNER, repo=REPO, number=number)
        await call(s, "get_rate_limit_status")
        await call(s, "create_issue", owner=OWNER, repo=REPO, title="dry")  # default dry_run
    assert transport.methods and set(transport.methods) == {"GET"}


# ----------------------------------------------------------------- failures the LLM must recover from
async def test_not_found_is_structured_with_hint(transport):
    async with open_session(transport) as s:
        result, data = await call(s, "get_repo_overview", owner=OWNER, repo="this-repo-does-not-exist-xyz")
    assert result.isError
    err = data["error"]
    assert err["code"] == "not_found" and err["retryable"] is False and err["hint"]
    assert result.structuredContent == data


async def test_rate_limit_is_structured_with_wait_time(fx):
    def handler(req):
        return httpx.Response(429, json={"message": "slow down"}, headers={"retry-after": "120"})

    async with open_session(httpx.MockTransport(handler)) as s:
        result, data = await call(s, "list_issues", owner=OWNER, repo=REPO)
    assert result.isError
    assert data["error"]["code"] == "rate_limited" and data["error"]["retry_after_seconds"] == 120
    assert data["error"]["retryable"] is True


async def test_auth_failure(fx):
    def handler(req):
        return httpx.Response(401, json=fx.body("error_401"))

    async with open_session(httpx.MockTransport(handler), github_token="ghp_" + "x" * 36) as s:
        _, data = await call(s, "get_repo_overview", owner=OWNER, repo=REPO)
    assert data["error"]["code"] == "authentication_failed" and data["error"]["retryable"] is False


@pytest.mark.parametrize(
    ("tool", "args", "field"),
    [
        ("get_repo_overview", {"owner": "bad owner!", "repo": "r"}, "owner"),
        ("get_repo_overview", {"owner": "o", "repo": ".."}, "repo"),
        ("get_file_contents", {"owner": "o", "repo": "r", "path": "../../etc/passwd"}, "path"),
        ("list_issues", {"owner": "o", "repo": "r", "limit": 9999}, "limit"),
        ("list_issues", {"owner": "o", "repo": "r", "state": "banana"}, "state"),
        ("get_pr_diff_summary", {"owner": "o", "repo": "r", "number": 0}, "number"),
        ("search_repositories", {"query": ""}, "query"),
    ],
)
async def test_bad_input_is_structured_and_never_reaches_github(tool, args, field):
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(200, json={})

    async with open_session(httpx.MockTransport(handler)) as s:
        result, data = await call(s, tool, **args)
    assert result.isError and data["error"]["code"] == "invalid_input"
    assert any(field in d for d in data["error"]["details"])
    assert "Traceback" not in json.dumps(data) and calls == []


async def test_upstream_5xx_surfaces_as_retryable_after_retries():
    async with open_session(httpx.MockTransport(lambda r: httpx.Response(500)), max_retries=0) as s:
        result, data = await call(s, "get_repo_overview", owner="o", repo="r")
    assert result.isError and data["error"]["code"] == "upstream_unavailable"
    assert data["error"]["retryable"] is True


# ----------------------------------------------------------------- create_issue guardrails
def _write_handler(fx, posts):
    def handler(req):
        if req.method == "POST":
            posts.append(json.loads(req.content))
            return httpx.Response(201, json={"number": 77, "html_url": "https://github.com/o/r/issues/77",
                                             "title": posts[-1]["title"]})
        return fx.response(req)

    return handler


async def test_dry_run_previews_and_creates_nothing(fx):
    posts = []
    async with open_session(httpx.MockTransport(_write_handler(fx, posts)),
                            github_token="t", allow_writes=True) as s:
        result, data = await call(s, "create_issue", owner=OWNER, repo=REPO, title="  Hello  ",
                                  body="b", labels=["bug", "bug"])
    assert not result.isError and posts == []
    assert data["dry_run"] is True and data["writes_enabled"] is True
    assert data["would_create"] == {"title": "Hello", "body": "b", "labels": ["bug"]}  # trimmed + deduped
    assert "dry_run=false" in data["next_step"]


async def test_real_creation_when_enabled(fx):
    posts = []
    async with open_session(httpx.MockTransport(_write_handler(fx, posts)),
                            github_token="t", allow_writes=True) as s:
        result, data = await call(s, "create_issue", owner=OWNER, repo=REPO, title="Real", dry_run=False)
    assert not result.isError and posts == [{"title": "Real"}]
    assert data == {"dry_run": False, "number": 77, "url": "https://github.com/o/r/issues/77", "title": "Real"}


@pytest.mark.parametrize("settings", [{}, {"allow_writes": True}, {"github_token": "t"}])
async def test_real_creation_blocked_unless_flag_and_token(fx, settings):
    posts = []
    async with open_session(httpx.MockTransport(_write_handler(fx, posts)), **settings) as s:
        result, data = await call(s, "create_issue", owner=OWNER, repo=REPO, title="Nope", dry_run=False)
    assert result.isError and data["error"]["code"] == "writes_disabled" and posts == []


async def test_dry_run_reports_missing_repo_before_user_approves(fx):
    async with open_session(replay_transport(fx)) as s:
        result, data = await call(s, "create_issue", owner=OWNER, repo="this-repo-does-not-exist-xyz", title="x")
    assert result.isError and data["error"]["code"] == "not_found"


async def test_dry_run_warns_on_archived_repo(fx):
    def handler(req):
        return httpx.Response(200, json={**fx.body("repo"), "archived": True, "has_issues": False})

    async with open_session(httpx.MockTransport(handler)) as s:
        _, data = await call(s, "create_issue", owner=OWNER, repo=REPO, title="x")
    joined = " ".join(data["checks"])
    assert "archived" in joined and "disabled" in joined and "no GITHUB_TOKEN" in joined


async def test_github_422_on_create_is_translated(fx):
    def handler(req):
        if req.method == "POST":
            return httpx.Response(422, json={"message": "Validation Failed",
                                             "errors": [{"resource": "Issue", "field": "labels", "code": "invalid"}]})
        return fx.response(req)

    async with open_session(httpx.MockTransport(handler), github_token="t", allow_writes=True) as s:
        result, data = await call(s, "create_issue", owner=OWNER, repo=REPO, title="x", dry_run=False)
    assert result.isError and data["error"]["code"] == "validation_failed"
    assert data["error"]["details"][0]["field"] == "labels"


@pytest.mark.parametrize(
    "args",
    [{"title": ""}, {"title": "x" * 257}, {"title": "ok", "labels": ["l"] * 11}, {"title": "ok", "assignees": ["a"] * 6}],
)
async def test_create_issue_input_limits(fx, args):
    async with open_session(replay_transport(fx)) as s:
        result, data = await call(s, "create_issue", owner=OWNER, repo=REPO, **args)
    assert result.isError and data["error"]["code"] == "invalid_input"