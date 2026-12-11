"""Objects created once in the server lifespan and shared by every request."""

from __future__ import annotations

from dataclasses import dataclass

from github_mcp.client.github_client import GitHubClient
from github_mcp.config import Settings


@dataclass
class AppContext:
    settings: Settings
    client: GitHubClient