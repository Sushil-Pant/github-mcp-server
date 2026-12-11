"""MCP Prompts: reusable, parameterised developer workflows.

A prompt does not execute anything. It hands the model a well-structured plan that names
the exact tools to call, so the workflow is consistent across clients and sessions.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP


def register(mcp: FastMCP) -> None:
    @mcp.prompt(
        name="triage_pull_requests",
        title="Triage open pull requests",
        description="Rank a repository's open PRs by how urgently they need review.",
    )
    def triage_pull_requests(owner: str, repo: str) -> str:
        return f"""You are triaging open pull requests for {owner}/{repo}.

1. Call list_pull_requests (state="open", drafts="exclude", sort="updated", limit=20).
2. Pick the 5 most promising candidates: prefer PRs that are waiting on review, have no
   requested reviewers, or have been open longest (age_days).
3. For each candidate call get_pr_diff_summary (include_patches=false) and read the
   risk_notes, mergeable_state and size.
4. Produce a ranked table: PR number and title, author, age, size (+/- lines), risk notes,
   and a one-line recommendation (review now / needs author action / likely stale).
5. Finish with the single PR you would review first and why.

Rules: base every claim on tool output; say "unknown" rather than guessing. Do not call
create_issue. If a tool returns a rate_limited error, stop and report the wait time."""

    @mcp.prompt(
        name="onboard_to_repo",
        title="Onboard to a repository",
        description="Produce a 'start here' guide for a repository you have never seen.",
    )
    def onboard_to_repo(owner: str, repo: str) -> str:
        return f"""Create a concise onboarding guide for a new contributor to {owner}/{repo}.

1. Call get_repo_overview to learn what the project is, its languages, license and activity.
2. Read the resource github://repo/{owner}/{repo}/readme for purpose and setup instructions.
3. Read github://repo/{owner}/{repo}/tree, then call get_file_contents on at most 3 files that
   explain how to contribute or build (e.g. CONTRIBUTING.md, pyproject.toml, package.json).
4. Call list_issues (state="open", labels=["good first issue"], limit=10); if there are none,
   retry once with labels=["help wanted"].

Write the guide with these sections: What it is; Tech stack; How to run it locally; Repo
layout (top-level folders only); Good first issues (number, title, link); Where to ask for help.
Cite which tool or resource each fact came from. Skip any section you could not verify."""

    @mcp.prompt(
        name="draft_bug_report",
        title="Draft a bug report issue",
        description="Gather context and draft a GitHub issue; previews only, never files it.",
    )
    def draft_bug_report(owner: str, repo: str, symptom: str) -> str:
        return f"""Help the user file a high-quality bug report on {owner}/{repo}.

Symptom reported by the user: {symptom}

1. Call list_issues (state="all", sort="updated", limit=30) and look for likely duplicates.
   If one matches, show it to the user and stop: suggest commenting there instead.
2. Call get_repo_overview to learn the default branch and whether the repo is archived.
3. Draft the issue: a specific title (under 80 characters) and a Markdown body with
   "Summary", "Steps to reproduce", "Expected behaviour", "Actual behaviour", "Environment".
   Use placeholders like <version> for anything the user has not told you. Never invent details.
4. Call create_issue with dry_run=true to validate and preview. Show the user the preview.
5. Only if the user explicitly approves, call create_issue again with identical arguments
   and dry_run=false. Otherwise stop here."""