"""Test helpers: an in-memory MCP client session wired to a mocked GitHub."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any

import httpx
from mcp import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from github_mcp.config import Settings
from github_mcp.server import create_server


@asynccontextmanager
async def open_session(transport: httpx.AsyncBaseTransport, **settings: Any):
    server = create_server(Settings(**settings), transport=transport)
    async with create_connected_server_and_client_session(server._mcp_server) as session:
        yield session


async def call(session: ClientSession, name: str, **arguments: Any) -> tuple[CallToolResult, Any]:
    """Returns (raw result, parsed JSON from the text content the LLM would see)."""
    result = await session.call_tool(name, arguments)
    text = result.content[0].text  # type: ignore[union-attr]
    try:
        return result, json.loads(text)
    except json.JSONDecodeError:
        return result, text