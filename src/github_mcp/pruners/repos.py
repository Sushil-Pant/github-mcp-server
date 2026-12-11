"""Raw GitHub repository JSON -> compact models (whitelist, not blacklist)."""

from __future__ import annotations

from typing import Any

from github_mcp.models.outputs import RepoOverview, RepoSummary


def prune_repo_summary(raw: dict[str, Any]) -> RepoSummary:
    return RepoSummary(
        full_name=raw["full_name"],
        description=raw.get("description"),
        language=raw.get("language"),
        stars=raw.get("stargazers_count", 0),
        forks=raw.get("forks_count", 0),
        topics=raw.get("topics") or [],
        updated_at=raw["updated_at"],
        url=raw["html_url"],
    )


def language_percentages(languages: dict[str, int], top: int = 5) -> dict[str, float]:
    """Bytes-per-language -> top-N percentages (the tail is folded into 'Other')."""
    total = sum(languages.values())
    if total <= 0:
        return {}
    ranked = sorted(languages.items(), key=lambda kv: kv[1], reverse=True)
    result = {name: round(100 * size / total, 1) for name, size in ranked[:top]}
    rest = sum(size for _, size in ranked[top:])
    if rest:
        result["Other"] = round(100 * rest / total, 1)
    return result


def prune_repo_overview(
    raw: dict[str, Any],
    *,
    languages: dict[str, int] | None,
    open_pull_requests: int | None,
) -> RepoOverview:
    # GitHub's open_issues_count includes PRs; subtract so the number means what it says.
    open_issues = raw.get("open_issues_count")
    if open_issues is not None and open_pull_requests is not None:
        open_issues = max(0, open_issues - open_pull_requests)
    elif open_pull_requests is None:
        open_issues = None  # can't give an honest number without the PR count

    license_info = raw.get("license") or {}
    return RepoOverview(
        full_name=raw["full_name"],
        description=raw.get("description"),
        homepage=raw.get("homepage") or None,
        url=raw["html_url"],
        default_branch=raw["default_branch"],
        language=raw.get("language"),
        languages_pct=language_percentages(languages or {}),
        topics=raw.get("topics") or [],
        stars=raw.get("stargazers_count", 0),
        forks=raw.get("forks_count", 0),
        watchers=raw.get("subscribers_count"),
        open_issues=open_issues,
        open_pull_requests=open_pull_requests,
        license=license_info.get("spdx_id") if license_info.get("spdx_id") != "NOASSERTION" else None,
        created_at=raw["created_at"],
        pushed_at=raw.get("pushed_at"),
        archived=bool(raw.get("archived")),
        is_fork=bool(raw.get("fork")),
        size_kb=raw.get("size"),
    )