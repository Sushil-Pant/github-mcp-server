#!/usr/bin/env python
"""Record REAL GitHub API responses into tests/fixtures/ (run once, commit the result).

    python scripts/capture_fixtures.py                 # unauthenticated: needs ~20 of 60 req/hour
    GITHUB_TOKEN=... python scripts/capture_fixtures.py

Only the response body, status and Link header are stored. Rate-limit headers and anything
auth-related are NOT recorded.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

OWNER, REPO = "modelcontextprotocol", "python-sdk"
R = f"/repos/{OWNER}/{REPO}"
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
SEARCH_Q = "mcp server language:Python stars:>=1000"
MIN_REQUESTS_NEEDED = 22


def main() -> int:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "github-mcp-server-fixture-capture"}
    if token := os.getenv("GITHUB_TOKEN", "").strip():
        headers["Authorization"] = f"Bearer {token}"
    client = httpx.Client(base_url="https://api.github.com", headers=headers, timeout=20)

    rl = client.get("/rate_limit").json()["resources"]["core"]
    if rl["remaining"] < MIN_REQUESTS_NEEDED:
        wait = max(0, rl["reset"] - int(time.time()))
        print(f"Only {rl['remaining']} requests left (need ~{MIN_REQUESTS_NEEDED}); resets in {wait}s.\n"
              "Wait, or set GITHUB_TOKEN for a 5,000/hour quota.", file=sys.stderr)
        return 1

    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json"):
        old.unlink()
    saved: list[str] = []

    def record(name: str, path: str, params: dict[str, Any] | None = None, *, kind: str = "full",
               raw: bool = False, extra_headers: dict[str, str] | None = None) -> httpx.Response:
        h = dict(extra_headers or {})
        if raw:
            h["Accept"] = "application/vnd.github.raw+json"
        resp = client.get(path, params=params, headers=h)
        body: Any = {"__text__": resp.text} if raw else resp.json()
        entry = {"method": "GET", "path": path, "kind": kind, "status": resp.status_code,
                 "link": resp.headers.get("link"), "captured_params": params or {}, "body": body}
        (OUT / f"{name}.json").write_text(json.dumps(entry, indent=1, ensure_ascii=False), encoding="utf-8")
        saved.append(f"{name}: HTTP {resp.status_code}, {len(resp.content):,} bytes")
        return resp

    record("repo", R)
    record("languages", f"{R}/languages")
    record("pulls_count", f"{R}/pulls", {"state": "open", "per_page": 1}, kind="count")
    pulls = record("pulls_list", f"{R}/pulls",
                   {"state": "open", "sort": "updated", "direction": "desc", "per_page": 10})
    record("issues_list", f"{R}/issues",
           {"state": "open", "sort": "updated", "direction": "desc", "per_page": 30})
    record("search_repos", "/search/repositories",
           {"q": SEARCH_Q, "sort": "stars", "order": "desc", "per_page": 10})
    record("file_readme", f"{R}/contents/README.md")
    record("contents_root", f"{R}/contents/")
    record("readme_raw", f"{R}/readme", raw=True)
    record("rate_limit", "/rate_limit")

    # Pick a mid-sized open PR (2-30 files) so the diff summary is realistic but small.
    pr_number = None
    candidates = [p["number"] for p in pulls.json()][:5]
    for number in candidates:
        detail = client.get(f"{R}/pulls/{number}").json()
        if 2 <= detail.get("changed_files", 0) <= 30:
            pr_number = number
            break
    pr_number = pr_number or candidates[0]
    record("pr_detail", f"{R}/pulls/{pr_number}")
    record("pr_files", f"{R}/pulls/{pr_number}/files", {"per_page": 100})

    # Real error bodies.
    record("error_404", f"/repos/{OWNER}/this-repo-does-not-exist-xyz")
    bad = httpx.get("https://api.github.com/user", headers={
        "Authorization": "Bearer ghp_invalidtokeninvalidtokeninvalid0000", "User-Agent": headers["User-Agent"]})
    (OUT / "error_401.json").write_text(json.dumps(
        {"method": "GET", "path": "/user", "kind": "full", "status": bad.status_code,
         "link": None, "captured_params": {}, "body": bad.json()}, indent=1), encoding="utf-8")
    saved.append(f"error_401: HTTP {bad.status_code}")

    meta = {"owner": OWNER, "repo": REPO, "pr_number": pr_number, "search_query": SEARCH_Q,
            "captured_at_unix": int(time.time()), "authenticated": "Authorization" in headers}
    (OUT / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    print("\n".join(saved))
    print(f"\nWrote {len(saved)} fixtures to {OUT} (PR #{pr_number})")
    return 0


if __name__ == "__main__":
    sys.exit(main())