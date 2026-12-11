"""Serve recorded REAL GitHub responses through httpx.MockTransport.

Shared by the test suite and scripts/benchmark.py so both exercise identical data.
Fixtures are produced by scripts/capture_fixtures.py. Rate-limit headers are deliberately
not recorded: the replay supplies synthetic, healthy ones so runs are deterministic.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

FIXTURE_DIR = Path(__file__).parent / "fixtures"
HEALTHY_HEADERS = {
    "x-ratelimit-limit": "5000",
    "x-ratelimit-remaining": "4999",
    "x-ratelimit-reset": "4102444800",  # year 2100: never blocks
}


class Fixtures:
    def __init__(self, directory: Path = FIXTURE_DIR) -> None:
        self.directory = directory
        self.meta: dict[str, Any] = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
        self._entries: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._by_name: dict[str, dict[str, Any]] = {}
        for f in sorted(directory.glob("*.json")):
            if f.name == "meta.json":
                continue
            entry = json.loads(f.read_text(encoding="utf-8"))
            self._entries[(entry["method"], entry["path"], entry["kind"])] = entry
            self._by_name[f.stem] = entry

    def entry(self, name: str) -> dict[str, Any]:
        return self._by_name[name]

    def body(self, name: str) -> Any:
        return self._by_name[name]["body"]

    @staticmethod
    def kind_for(request: httpx.Request) -> str:
        return "count" if request.url.params.get("per_page") == "1" else "full"

    def lookup(self, request: httpx.Request) -> dict[str, Any] | None:
        key = (request.method, request.url.path, self.kind_for(request))
        return self._entries.get(key) or self._entries.get((request.method, request.url.path, "full"))

    def body_bytes(self, entry: dict[str, Any]) -> bytes:
        body = entry["body"]
        if isinstance(body, dict) and "__text__" in body:
            return body["__text__"].encode()
        return json.dumps(body, separators=(",", ":")).encode()

    @staticmethod
    def is_followup_page(request: httpx.Request) -> bool:
        q = request.url.params
        return q.get("page", "1") != "1" or "after" in q or "before" in q

    def response(self, request: httpx.Request) -> httpx.Response:
        # Only the first page of each list was recorded; any follow-up page is empty, so a
        # paginating client sees a realistic end-of-list instead of duplicated data.
        if self.is_followup_page(request):
            return httpx.Response(200, json=[], headers=dict(HEALTHY_HEADERS))
        entry = self.lookup(request)
        if entry is None:
            return httpx.Response(404, json={"message": f"No fixture for {request.url.path}"})
        headers = dict(HEALTHY_HEADERS)
        if entry.get("link"):
            headers["link"] = entry["link"]
        if isinstance(entry["body"], dict) and "__text__" in entry["body"]:
            return httpx.Response(entry["status"], content=self.body_bytes(entry), headers=headers)
        return httpx.Response(entry["status"], json=entry["body"], headers=headers)


def replay_transport(
    fixtures: Fixtures, on_response: Callable[[httpx.Request, int], None] | None = None
) -> httpx.MockTransport:
    """``on_response(request, body_size_bytes)`` lets callers measure raw payload sizes."""

    def handler(request: httpx.Request) -> httpx.Response:
        response = fixtures.response(request)
        if on_response:
            on_response(request, len(response.content))
        return response

    return httpx.MockTransport(handler)