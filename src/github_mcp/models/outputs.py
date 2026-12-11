"""Compact output schemas. Every field here earned its place; anything GitHub returns that is
not listed (URL templates, node_ids, avatar URLs, permissions...) is dropped by the pruners."""

from __future__ import annotations

from pydantic import BaseModel, Field


class RepoSummary(BaseModel):
    full_name: str
    description: str | None = None
    language: str | None = None
    stars: int
    forks: int
    topics: list[str] = Field(default_factory=list)
    updated_at: str
    url: str


class RepoSearchResult(BaseModel):
    total_matches: int | None = None
    returned: int
    has_more: bool
    repositories: list[RepoSummary]


class RepoOverview(BaseModel):
    full_name: str
    description: str | None = None
    homepage: str | None = None
    url: str
    default_branch: str
    language: str | None = None
    languages_pct: dict[str, float] = Field(default_factory=dict)
    topics: list[str] = Field(default_factory=list)
    stars: int
    forks: int
    watchers: int | None = None
    open_issues: int | None = Field(default=None, description="Open issues, excluding PRs")
    open_pull_requests: int | None = None
    license: str | None = None
    created_at: str
    pushed_at: str | None = None
    archived: bool = False
    is_fork: bool = False
    size_kb: int | None = None


class DirectoryEntry(BaseModel):
    name: str
    path: str
    type: str  # file | dir | symlink | submodule
    size: int | None = None


class FileContents(BaseModel):
    path: str
    type: str = "file"
    size_bytes: int
    ref: str | None = None
    sha: str | None = None
    binary: bool = False
    truncated: bool = False
    content: str | None = None
    note: str | None = None
    download_url: str | None = None


class DirectoryListing(BaseModel):
    path: str
    type: str = "dir"
    ref: str | None = None
    entries: list[DirectoryEntry]


class IssueItem(BaseModel):
    number: int
    title: str
    state: str
    author: str | None = None
    labels: list[str] = Field(default_factory=list)
    assignees: list[str] = Field(default_factory=list)
    comments: int = 0
    created_at: str
    updated_at: str
    url: str
    body_preview: str | None = None


class IssueList(BaseModel):
    repo: str
    returned: int
    has_more: bool
    issues: list[IssueItem]


class PullRequestItem(BaseModel):
    number: int
    title: str
    state: str
    draft: bool = False
    author: str | None = None
    base: str
    head: str
    labels: list[str] = Field(default_factory=list)
    requested_reviewers: list[str] = Field(default_factory=list)
    auto_merge: bool = False
    age_days: int | None = None
    created_at: str
    updated_at: str
    merged: bool = False
    url: str


class PullRequestList(BaseModel):
    repo: str
    returned: int
    has_more: bool
    pull_requests: list[PullRequestItem]


class ChangedFile(BaseModel):
    filename: str
    status: str
    additions: int
    deletions: int
    previous_filename: str | None = None
    patch_excerpt: str | None = None


class PRDiffSummary(BaseModel):
    number: int
    title: str
    state: str
    draft: bool = False
    author: str | None = None
    base: str
    head: str
    mergeable_state: str | None = None
    commits: int | None = None
    files_changed: int
    additions: int
    deletions: int
    files_shown: int
    files_omitted: int = 0
    files: list[ChangedFile]
    risk_notes: list[str] = Field(default_factory=list)
    url: str


class RateBucket(BaseModel):
    limit: int
    remaining: int
    resets_in_seconds: int


class RateLimitStatus(BaseModel):
    authenticated: bool
    core: RateBucket | None = None
    search: RateBucket | None = None
    advice: str


class IssueCreationPreview(BaseModel):
    dry_run: bool = True
    target: str
    would_create: dict[str, object]
    checks: list[str]
    writes_enabled: bool
    next_step: str


class IssueCreated(BaseModel):
    dry_run: bool = False
    number: int
    url: str
    title: str