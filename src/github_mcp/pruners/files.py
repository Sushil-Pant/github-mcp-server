from __future__ import annotations

import base64
import binascii
from typing import Any

from github_mcp.errors import UpstreamError
from github_mcp.models.outputs import DirectoryEntry, DirectoryListing, FileContents

LARGE_FILE_NOTE = (
    "GitHub does not inline files over 1 MB. Open download_url, or ask for a smaller file."
)


def prune_directory(raw: list[dict[str, Any]], *, path: str, ref: str | None) -> DirectoryListing:
    entries = [
        DirectoryEntry(
            name=e["name"],
            path=e["path"],
            type=e["type"],
            size=e.get("size") if e["type"] == "file" else None,
        )
        for e in raw
    ]
    entries.sort(key=lambda e: (e.type != "dir", e.name.lower()))  # directories first
    return DirectoryListing(path=path, ref=ref, entries=entries)


def prune_file(raw: dict[str, Any], *, ref: str | None, max_chars: int) -> FileContents:
    base = {
        "path": raw["path"],
        "size_bytes": raw.get("size", 0),
        "ref": ref,
        "sha": raw.get("sha"),
    }
    if raw.get("type") != "file":
        # symlink / submodule: nothing readable to return
        return FileContents(
            **base, type=raw.get("type", "unknown"), note=f"Entry is a {raw.get('type')}, not a file."
        )

    encoded = raw.get("content")
    if not encoded or raw.get("encoding") != "base64":
        return FileContents(
            **base, truncated=True, note=LARGE_FILE_NOTE, download_url=raw.get("download_url")
        )

    try:
        data = base64.b64decode(encoded)
    except (binascii.Error, ValueError) as exc:
        raise UpstreamError("GitHub returned undecodable file content") from exc

    if b"\x00" in data[:8000]:
        return FileContents(
            **base, binary=True, note="Binary file; contents not returned.",
            download_url=raw.get("download_url"),
        )

    text = data.decode("utf-8", errors="replace")
    truncated = len(text) > max_chars
    return FileContents(
        **base,
        content=text[:max_chars],
        truncated=truncated,
        note=(
            f"Truncated to {max_chars} of {len(text)} characters. "
            "Ask for a more specific file, or use the download_url."
            if truncated
            else None
        ),
        download_url=raw.get("download_url") if truncated else None,
    )