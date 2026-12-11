"""Typed errors that an LLM client can act on.

Every error serialises to the same shape::

    {"error": {"code": ..., "message": ..., "retryable": bool, "hint": ...,
               "retry_after_seconds": int | None, "status": int | None, "details": ...}}

``hint`` is written for the model: it says what to do next, not just what went wrong.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any


class GitHubError(Exception):
    code = "github_error"
    retryable = False
    default_hint: str | None = None

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        hint: str | None = None,
        retry_after_seconds: int | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.hint = hint or self.default_hint
        self.retry_after_seconds = retry_after_seconds
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "hint": self.hint,
            "retry_after_seconds": self.retry_after_seconds,
            "status": self.status,
            "details": self.details,
        }
        return {"error": {k: v for k, v in payload.items() if v is not None}}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), separators=(",", ":"))


class InvalidInputError(GitHubError):
    code = "invalid_input"
    default_hint = "Fix the arguments and call the tool again."


class AuthenticationError(GitHubError):
    code = "authentication_failed"
    default_hint = (
        "The GitHub token is invalid or expired. Do not retry; tell the user to check GITHUB_TOKEN."
    )


class PermissionDeniedError(GitHubError):
    code = "permission_denied"
    default_hint = (
        "The token lacks access to this resource (missing scope, SSO not authorised, or a "
        "private repo). Do not retry; tell the user which access is needed."
    )


class NotFoundError(GitHubError):
    code = "not_found"
    default_hint = (
        "Check the owner/repo/path spelling. GitHub also returns 404 for private repositories "
        "the token cannot see."
    )


class ValidationFailedError(GitHubError):
    code = "validation_failed"
    default_hint = "GitHub rejected the request body or query; see details and correct the input."


class RateLimitError(GitHubError):
    code = "rate_limited"
    retryable = True  # after waiting retry_after_seconds


class TransientError(GitHubError):
    code = "upstream_unavailable"
    retryable = True
    default_hint = "GitHub or the network failed after automatic retries. Try again shortly."


class WriteDisabledError(GitHubError):
    code = "writes_disabled"
    default_hint = (
        "Write operations are off. Ask the user to set GITHUB_ALLOW_WRITES=true and provide a "
        "token with write access, or use dry_run=true to preview."
    )


class UpstreamError(GitHubError):
    code = "upstream_error"
    default_hint = (
        "GitHub returned an unexpected response. Do not retry blindly; report the message to the "
        "user, or try different arguments."
    )


def error_from_response(
    status: int,
    headers: Mapping[str, str],
    body: Any,
    *,
    authenticated: bool,
    now: float,
) -> GitHubError:
    """Translate a failed GitHub response into the matching typed error."""
    message = body.get("message") if isinstance(body, dict) else None
    message = message if isinstance(message, str) and message else f"GitHub returned HTTP {status}"
    lowered = message.lower()

    if status == 401:
        return AuthenticationError(message, status=status)

    if status in (403, 429):
        remaining = headers.get("x-ratelimit-remaining")
        retry_after_header = headers.get("retry-after")
        looks_rate_limited = (
            status == 429
            or "rate limit" in lowered
            or remaining == "0"
            or retry_after_header is not None
        )
        if looks_rate_limited:
            return _rate_limit_error(
                message, status, headers, authenticated=authenticated, now=now,
                secondary="secondary" in lowered or (retry_after_header is not None and remaining != "0"),
            )
        return PermissionDeniedError(message, status=status)

    if status == 404:
        hint = None
        if not authenticated:
            hint = (
                "Check owner/repo/path spelling. No token is configured, so private repositories "
                "are invisible: ask the user to set GITHUB_TOKEN if this repo is private."
            )
        return NotFoundError(message, status=status, hint=hint)

    if status == 422:
        errors = body.get("errors") if isinstance(body, dict) else None
        trimmed = None
        if isinstance(errors, list):
            trimmed = [
                {k: e[k] for k in ("resource", "field", "code", "message") if k in e}
                for e in errors[:5]
                if isinstance(e, dict)
            ] or None
        return ValidationFailedError(message, status=status, details=trimmed)

    if status >= 500:
        return TransientError(f"GitHub server error (HTTP {status})", status=status)

    return UpstreamError(message, status=status)


def _rate_limit_error(
    message: str,
    status: int,
    headers: Mapping[str, str],
    *,
    authenticated: bool,
    now: float,
    secondary: bool,
) -> RateLimitError:
    retry_after: int | None = None
    if (raw := headers.get("retry-after")) is not None:
        try:
            retry_after = max(1, math.ceil(float(raw)))
        except ValueError:
            pass
    if retry_after is None and (reset := headers.get("x-ratelimit-reset")) is not None:
        try:
            retry_after = max(1, math.ceil(float(reset) - now))
        except ValueError:
            pass
    if retry_after is None:
        retry_after = 60  # GitHub's documented minimum wait for secondary limits

    kind = "secondary (abuse) rate limit" if secondary else "primary rate limit"
    hint = f"GitHub {kind} hit. Wait {retry_after}s before calling any GitHub tool again."
    if not authenticated:
        hint += " No token is configured (60 requests/hour); setting GITHUB_TOKEN raises this to 5,000."
    return RateLimitError(message, status=status, hint=hint, retry_after_seconds=retry_after)