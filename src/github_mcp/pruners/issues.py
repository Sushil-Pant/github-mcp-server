from __future__ import annotations

from typing import Any

from github_mcp.models.outputs import IssueItem

BODY_PREVIEW_CHARS = 300


def is_real_issue(raw: dict[str, Any]) -> bool:
    """GitHub's /issues endpoint also returns pull requests; they carry a 'pull_request' key."""
    return "pull_request" not in raw


def _preview(body: str | None) -> str | None:
    if not body:
        return None
    flat = " ".join(body.split())
    return flat if len(flat) <= BODY_PREVIEW_CHARS else flat[: BODY_PREVIEW_CHARS - 1] + "…"


def prune_issue(raw: dict[str, Any], *, include_body: bool = False) -> IssueItem:
    return IssueItem(
        number=raw["number"],
        title=raw["title"],
        state=raw["state"],
        author=(raw.get("user") or {}).get("login"),
        labels=[lbl["name"] if isinstance(lbl, dict) else str(lbl) for lbl in raw.get("labels", [])],
        assignees=[a["login"] for a in raw.get("assignees", [])],
        comments=raw.get("comments", 0),
        created_at=raw["created_at"],
        updated_at=raw["updated_at"],
        url=raw["html_url"],
        body_preview=_preview(raw.get("body")) if include_body else None,
    )