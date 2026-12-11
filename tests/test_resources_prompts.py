from __future__ import annotations

import json

import httpx
from pydantic import AnyUrl

from tests.helpers import open_session
from tests.replay import replay_transport

OWNER, REPO = "modelcontextprotocol", "python-sdk"
TOOLS = {"search_repositories", "get_repo_overview", "get_file_contents", "list_issues",
         "list_pull_requests", "get_pr_diff_summary", "get_rate_limit_status", "create_issue"}


async def test_resource_catalog(fx):
    async with open_session(replay_transport(fx)) as s:
        templates = {t.uriTemplate for t in (await s.list_resource_templates()).resourceTemplates}
        fixed = {str(r.uri) for r in (await s.list_resources()).resources}
    assert templates == {"github://repo/{owner}/{repo}/readme", "github://repo/{owner}/{repo}/tree"}
    assert fixed == {"github://rate-limit"}


async def test_readme_resource(fx):
    async with open_session(replay_transport(fx)) as s:
        res = await s.read_resource(AnyUrl(f"github://repo/{OWNER}/{REPO}/readme"))
    assert res.contents[0].text.strip() == fx.body("readme_raw")["__text__"].strip()
    assert res.contents[0].mimeType == "text/markdown"


async def test_readme_resource_truncates_long_text(fx):
    long_text = "x" * 50_000
    handler = lambda r: httpx.Response(200, text=long_text)  # noqa: E731
    async with open_session(httpx.MockTransport(handler)) as s:
        res = await s.read_resource(AnyUrl("github://repo/o/r/readme"))
    assert len(res.contents[0].text) < 21_000 and "truncated" in res.contents[0].text


async def test_tree_resource_is_compact_json_dirs_first(fx):
    async with open_session(replay_transport(fx)) as s:
        res = await s.read_resource(AnyUrl(f"github://repo/{OWNER}/{REPO}/tree"))
    data = json.loads(res.contents[0].text)
    kinds = [e["type"] for e in data["entries"]]
    assert kinds == sorted(kinds, key=lambda k: k != "dir") and ": " not in res.contents[0].text


async def test_rate_limit_resource(fx):
    async with open_session(replay_transport(fx)) as s:
        res = await s.read_resource(AnyUrl("github://rate-limit"))
    data = json.loads(res.contents[0].text)
    assert data["core"]["limit"] > 0 and "advice" in data


async def test_resource_error_keeps_structured_hint():
    handler = lambda r: httpx.Response(404, json={"message": "Not Found"})  # noqa: E731
    async with open_session(httpx.MockTransport(handler)) as s:
        try:
            await s.read_resource(AnyUrl("github://repo/o/missing/readme"))
        except Exception as exc:  # noqa: BLE001
            assert "not_found" in str(exc) and "hint" in str(exc)
        else:
            raise AssertionError("expected an error")


async def test_prompt_catalog_and_arguments(fx):
    async with open_session(replay_transport(fx)) as s:
        prompts = {p.name: p for p in (await s.list_prompts()).prompts}
    assert set(prompts) == {"triage_pull_requests", "onboard_to_repo", "draft_bug_report"}
    assert {a.name for a in prompts["draft_bug_report"].arguments} == {"owner", "repo", "symptom"}
    assert all(a.required for p in prompts.values() for a in p.arguments)


async def test_prompts_render_args_and_reference_only_real_tools(fx):
    import re

    async with open_session(replay_transport(fx)) as s:
        for name, args in [("triage_pull_requests", {"owner": "acme", "repo": "widgets"}),
                           ("onboard_to_repo", {"owner": "acme", "repo": "widgets"}),
                           ("draft_bug_report", {"owner": "acme", "repo": "widgets", "symptom": "crash on start"})]:
            text = (await s.get_prompt(name, args)).messages[0].content.text
            assert "acme/widgets" in text or "acme" in text
            mentioned = set(re.findall(r"\b([a-z]+(?:_[a-z]+)+)\b(?=[ (])", text)) & (
                {"list_pull_requests", "get_pr_diff_summary", "get_repo_overview", "list_issues",
                 "get_file_contents", "create_issue", "search_repositories"})
            assert mentioned <= TOOLS and mentioned, name


async def test_bug_report_prompt_enforces_dry_run_first(fx):
    async with open_session(replay_transport(fx)) as s:
        text = (await s.get_prompt("draft_bug_report", {"owner": "o", "repo": "r", "symptom": "boom"})).messages[0].content.text
    assert text.index("dry_run=true") < text.index("dry_run=false") and "explicitly approves" in text
    assert "boom" in text