"""Runtime configuration, loaded from environment variables and an optional .env file."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, get_args

from dotenv import find_dotenv, load_dotenv
from pydantic import BaseModel, ConfigDict, Field

from github_mcp import __version__

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
_PLACEHOLDERS = {"", "your_token_here", "changeme", "ghp_xxx"}


def _env_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class Settings(BaseModel):
    """Immutable settings. Build with :meth:`Settings.from_env`."""

    model_config = ConfigDict(frozen=True)

    github_token: str | None = Field(default=None, repr=False)  # repr=False: never print it
    allow_writes: bool = False
    log_level: LogLevel = "INFO"
    api_base_url: str = "https://api.github.com"
    connect_timeout: float = 5.0
    request_timeout: float = 15.0
    max_retries: int = Field(default=3, ge=0, le=6)
    max_rate_limit_wait: float = 5.0  # auto-sleep for a rate limit only if reset is this close
    max_file_chars: int = 20_000
    user_agent: str = f"github-mcp-server/{__version__}"

    @property
    def authenticated(self) -> bool:
        return self.github_token is not None

    @property
    def writes_enabled(self) -> bool:
        """Writes need BOTH the explicit opt-in flag and a token."""
        return self.allow_writes and self.authenticated

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> Settings:
        # usecwd=True: search from the working directory, not from site-packages.
        path = str(env_file) if env_file else find_dotenv(usecwd=True)
        if path:
            load_dotenv(path, override=False)  # real environment variables win over .env

        token = (os.getenv("GITHUB_TOKEN") or "").strip()
        level = (os.getenv("LOG_LEVEL") or "INFO").strip().upper()
        if level not in get_args(LogLevel):
            level = "INFO"  # a typo in .env must not stop the server from starting
        return cls(
            github_token=None if token.lower() in _PLACEHOLDERS else token,
            allow_writes=_env_bool(os.getenv("GITHUB_ALLOW_WRITES")),
            log_level=level,
        )