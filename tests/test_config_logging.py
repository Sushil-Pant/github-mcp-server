from __future__ import annotations

import logging

import pytest

from github_mcp.config import Settings
from github_mcp.logging_config import configure_logging


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in ("GITHUB_TOKEN", "GITHUB_ALLOW_WRITES", "LOG_LEVEL"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def restore_logger():
    """configure_logging() binds a handler to the *current* sys.stderr, which pytest closes."""
    logger = logging.getLogger("github_mcp")
    saved = (list(logger.handlers), logger.level, logger.propagate)
    yield
    logger.handlers[:], logger.level, logger.propagate = saved[0], saved[1], saved[2]


def test_defaults_are_safe(tmp_path):
    s = Settings.from_env(tmp_path / "missing.env")
    assert not s.authenticated and not s.allow_writes and not s.writes_enabled


@pytest.mark.parametrize("placeholder", ["", "your_token_here", "  ", "changeme"])
def test_placeholder_token_means_unauthenticated(monkeypatch, tmp_path, placeholder):
    monkeypatch.setenv("GITHUB_TOKEN", placeholder)
    assert Settings.from_env(tmp_path / "x.env").github_token is None


def test_writes_require_flag_and_token(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_ALLOW_WRITES", "true")
    assert not Settings.from_env(tmp_path / "x.env").writes_enabled  # flag without token
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_" + "a" * 36)
    assert Settings.from_env(tmp_path / "x.env").writes_enabled


def test_env_file_is_read_and_real_env_wins(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=from_file_token\nLOG_LEVEL=debug\n")
    assert Settings.from_env(env).github_token == "from_file_token"
    monkeypatch.setenv("GITHUB_TOKEN", "from_real_env")
    assert Settings.from_env(env).github_token == "from_real_env"


def test_token_never_appears_in_repr():
    s = Settings(github_token="ghp_" + "s" * 36)
    assert "ghp_" not in repr(s) and "ghp_" not in str(s)


def test_logs_go_to_stderr_only_and_are_redacted(capsys):
    configure_logging("INFO")
    token = "ghp_" + "A1b2C3d4E5" * 4
    logging.getLogger("github_mcp.test").info("calling with %s and Bearer abcdefghijklmnop", token)
    captured = capsys.readouterr()
    assert captured.out == ""  # stdout is the JSON-RPC channel
    assert token not in captured.err and "abcdefghijklmnop" not in captured.err
    assert "[REDACTED]" in captured.err


def test_fine_grained_pat_is_redacted(capsys):
    configure_logging("INFO")
    logging.getLogger("github_mcp.test").warning("tok=github_pat_%s", "X" * 40)
    assert "github_pat_" not in capsys.readouterr().err


def test_invalid_log_level_falls_back_instead_of_crashing(monkeypatch, tmp_path):
    monkeypatch.setenv("LOG_LEVEL", "verbose")
    assert Settings.from_env(tmp_path / "x.env").log_level == "INFO"
    monkeypatch.setenv("LOG_LEVEL", "debug")
    assert Settings.from_env(tmp_path / "x.env").log_level == "DEBUG"