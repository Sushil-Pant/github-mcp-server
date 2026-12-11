from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from github_mcp.models.outputs import ChangedFile, PRDiffSummary, PullRequestItem

MAX_FILES_SHOWN = 50

_DEPENDENCY_FILES = {
    "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "pyproject.toml",
    "poetry.lock", "uv.lock", "requirements.txt", "pipfile.lock", "go.mod", "go.sum",
    "cargo.toml", "cargo.lock", "gemfile.lock", "pom.xml", "build.gradle",
}


def _age_days(created_at: str, now: datetime | None = None) -> int | None:
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0, ((now or datetime.now(UTC)) - created).days)


def prune_pull_request(raw: dict[str, Any], *, now: datetime | None = None) -> PullRequestItem:
    return PullRequestItem(
        number=raw["number"],
        title=raw["title"],
        state=raw["state"],
        draft=bool(raw.get("draft")),
        author=(raw.get("user") or {}).get("login"),
        base=raw["base"]["ref"],
        head=raw["head"]["ref"],
        labels=[lbl["name"] for lbl in raw.get("labels", [])],
        requested_reviewers=[r["login"] for r in raw.get("requested_reviewers", [])],
        auto_merge=raw.get("auto_merge") is not None,
        age_days=_age_days(raw["created_at"], now),
        created_at=raw["created_at"],
        updated_at=raw["updated_at"],
        merged=raw.get("merged_at") is not None,
        url=raw["html_url"],
    )


def _is_test_file(name: str) -> bool:
    lowered = name.lower()
    return "test" in lowered or "spec" in lowered or "__tests__" in lowered


def assess_risk(files: list[dict[str, Any]], additions: int, deletions: int) -> list[str]:
    """Cheap, transparent heuristics. These are prompts for a human look, not verdicts."""
    notes: list[str] = []
    names = [f["filename"] for f in files]

    if additions + deletions > 1000:
        notes.append(f"Very large change ({additions + deletions} lines); review in pieces.")
    elif additions + deletions > 400:
        notes.append(f"Large change ({additions + deletions} lines).")
    if len(files) > 30:
        notes.append(f"Touches {len(files)} files.")
    if any(n.startswith(".github/workflows/") for n in names):
        notes.append("Modifies CI workflows; check for permission or secret-handling changes.")
    if any(n.rsplit("/", 1)[-1].lower() in _DEPENDENCY_FILES for n in names):
        notes.append("Changes dependency manifests or lockfiles.")
    if any("migration" in n.lower() for n in names):
        notes.append("Includes database migrations.")
    if any(n.rsplit("/", 1)[-1].lower().startswith(".env") for n in names):
        notes.append("Touches .env-style files; check that no secrets are committed.")
    source = [n for n in names if not _is_test_file(n) and n.rsplit(".", 1)[-1] in
              {"py", "js", "ts", "tsx", "jsx", "go", "rs", "java", "rb", "cs", "cpp", "c", "kt", "swift"}]
    if source and not any(_is_test_file(n) for n in names):
        notes.append("Source files changed but no test files were touched.")
    return notes


def prune_pr_diff_summary(
    pr: dict[str, Any],
    files: list[dict[str, Any]],
    *,
    include_patches: bool = False,
    max_patch_chars: int = 500,
    max_files: int = MAX_FILES_SHOWN,
) -> PRDiffSummary:
    ranked = sorted(files, key=lambda f: f.get("changes", 0), reverse=True)
    shown = ranked[:max_files]

    def to_file(f: dict[str, Any]) -> ChangedFile:
        patch = f.get("patch") if include_patches else None
        if patch and len(patch) > max_patch_chars:
            patch = patch[:max_patch_chars] + "\n…[patch truncated]"
        return ChangedFile(
            filename=f["filename"],
            status=f["status"],
            additions=f.get("additions", 0),
            deletions=f.get("deletions", 0),
            previous_filename=f.get("previous_filename"),
            patch_excerpt=patch,
        )

    # Prefer the PR's own totals; they are exact even when we fetched a capped file list.
    additions = pr.get("additions", sum(f.get("additions", 0) for f in files))
    deletions = pr.get("deletions", sum(f.get("deletions", 0) for f in files))
    total_files = pr.get("changed_files", len(files))

    return PRDiffSummary(
        number=pr["number"],
        title=pr["title"],
        state="merged" if pr.get("merged") else pr["state"],
        draft=bool(pr.get("draft")),
        author=(pr.get("user") or {}).get("login"),
        base=pr["base"]["ref"],
        head=pr["head"]["ref"],
        mergeable_state=pr.get("mergeable_state"),
        commits=pr.get("commits"),
        files_changed=total_files,
        additions=additions,
        deletions=deletions,
        files_shown=len(shown),
        files_omitted=max(0, total_files - len(shown)),
        files=[to_file(f) for f in shown],
        risk_notes=assess_risk(files, additions, deletions),
        url=pr["html_url"],
    )