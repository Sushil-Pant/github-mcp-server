from __future__ import annotations

import json

import pytest

from github_mcp.errors import (
    AuthenticationError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    TransientError,
    UpstreamError,
    ValidationFailedError,
    error_from_response,
)

NOW = 1000.0


def translate(status, body=None, headers=None, authenticated=True):
    return error_from_response(status, headers or {}, body, authenticated=authenticated, now=NOW)


@pytest.mark.parametrize(
    ("status", "body", "headers", "expected", "retryable"),
    [
        (401, {"message": "Bad credentials"}, {}, AuthenticationError, False),
        (404, {"message": "Not Found"}, {}, NotFoundError, False),
        (403, {"message": "Resource not accessible"}, {"x-ratelimit-remaining": "10"}, PermissionDeniedError, False),
        (403, {"message": "API rate limit exceeded"}, {}, RateLimitError, True),
        (403, {"message": "nope"}, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1100"}, RateLimitError, True),
        (429, {"message": "slow down"}, {"retry-after": "30"}, RateLimitError, True),
        (422, {"message": "Validation Failed"}, {}, ValidationFailedError, False),
        (500, {"message": "oops"}, {}, TransientError, True),
        (503, None, {}, TransientError, True),
        (418, {"message": "teapot"}, {}, UpstreamError, False),
    ],
)
def test_status_translation(status, body, headers, expected, retryable):
    err = translate(status, body, headers)
    assert type(err) is expected
    assert err.retryable is retryable
    assert err.hint  # every error tells the model what to do next


def test_real_recorded_error_bodies(fx):
    assert type(translate(404, fx.body("error_404"))) is NotFoundError
    assert type(translate(401, fx.body("error_401"))) is AuthenticationError


def test_retry_after_header_wins_over_reset():
    err = translate(429, {"message": "x"}, {"retry-after": "42", "x-ratelimit-reset": "9999"})
    assert err.retry_after_seconds == 42


def test_retry_after_derived_from_reset_epoch():
    err = translate(403, {"message": "API rate limit exceeded"}, {"x-ratelimit-reset": "1090.2"})
    assert err.retry_after_seconds == 91  # ceil(1090.2 - 1000)


def test_retry_after_defaults_to_60_when_unknown():
    assert translate(429, {"message": "x"}).retry_after_seconds == 60


def test_secondary_limit_is_labelled():
    err = translate(403, {"message": "You have exceeded a secondary rate limit"}, {"retry-after": "5"})
    assert "secondary" in err.hint and err.retry_after_seconds == 5


def test_unauthenticated_hints_mention_token():
    assert "GITHUB_TOKEN" in translate(404, {"message": "Not Found"}, authenticated=False).hint
    assert "GITHUB_TOKEN" in translate(429, {"message": "x"}, authenticated=False).hint
    assert "GITHUB_TOKEN" not in translate(429, {"message": "x"}, authenticated=True).hint


def test_422_details_are_trimmed_to_useful_fields():
    errors = [{"resource": "Issue", "field": "title", "code": "missing_field", "documentation_url": "x"}] * 9
    err = translate(422, {"message": "Validation Failed", "errors": errors})
    assert len(err.details) == 5
    assert set(err.details[0]) == {"resource", "field", "code"}


def test_serialisation_shape_is_stable_and_omits_nulls():
    payload = json.loads(translate(429, {"message": "x"}, {"retry-after": "7"}).to_json())
    assert set(payload) == {"error"}
    assert payload["error"]["code"] == "rate_limited"
    assert payload["error"]["retryable"] is True
    assert payload["error"]["retry_after_seconds"] == 7
    assert "details" not in payload["error"]


def test_non_json_body_does_not_crash():
    assert type(translate(404, None)) is NotFoundError
    assert type(translate(502, "<html>bad gateway</html>")) is TransientError