"""Input types. The ``description`` strings ARE the prompt the LLM sees in the tool schema,
so they say what to pass, give an example, and state the default behaviour."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, StringConstraints, field_validator


def _repo_name(value: str) -> str:
    # Rust regex (used by pydantic) has no look-ahead, so '.' and '..' are rejected here.
    if value in {".", ".."}:
        raise ValueError("invalid repository name")
    return value


def _safe_path(value: str) -> str:
    value = value.strip().lstrip("/")
    if any(part == ".." for part in value.split("/")):
        raise ValueError("path must not contain '..' segments")
    if "\x00" in value:
        raise ValueError("path contains a null byte")
    return value


Owner = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$",
        description="GitHub user or organisation login, e.g. 'modelcontextprotocol'.",
    ),
]

Repo = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9._-]{1,100}$",
        description="Repository name WITHOUT the owner, e.g. 'python-sdk'.",
    ),
    AfterValidator(_repo_name),
]

RepoPath = Annotated[
    str,
    Field(
        max_length=500,
        description=(
            "Path inside the repo, e.g. 'src/main.py'. Use '' (empty) for the repository root "
            "directory listing."
        ),
    ),
    AfterValidator(_safe_path),
]

Ref = Annotated[
    str | None,
    Field(
        default=None,
        max_length=255,
        description="Branch, tag or commit SHA. Omit to use the repository's default branch.",
    ),
]

ItemState = Annotated[
    Literal["open", "closed", "all"],
    Field(description="Which items to return. Defaults to 'open'."),
]

LabelName = Annotated[str, StringConstraints(min_length=1, max_length=50, strip_whitespace=True)]


class CreateIssuePayload(BaseModel):
    """Validated body for creating an issue. Used by dry-run AND real execution so both
    paths accept exactly the same input."""

    title: Annotated[str, StringConstraints(min_length=1, max_length=256, strip_whitespace=True)]
    body: Annotated[str, StringConstraints(max_length=20_000)] | None = None
    labels: list[LabelName] = Field(default_factory=list, max_length=10)
    assignees: list[Annotated[str, StringConstraints(min_length=1, max_length=39)]] = Field(
        default_factory=list, max_length=5
    )

    @field_validator("labels", "assignees")
    @classmethod
    def _dedupe(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(values))

    def to_github(self) -> dict[str, object]:
        """Request body for POST /repos/{owner}/{repo}/issues (empty optionals omitted)."""
        data = self.model_dump(exclude_none=True)
        return {k: v for k, v in data.items() if v != []}