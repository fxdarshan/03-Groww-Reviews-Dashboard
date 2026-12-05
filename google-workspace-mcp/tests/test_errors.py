from __future__ import annotations

import pytest

from conftest import make_http_error
from errors import (
    API_DISABLED,
    AUTH_REQUIRED,
    GOOGLE_API_ERROR,
    INSUFFICIENT_SCOPE,
    NOT_FOUND,
    OUTCOME_UNKNOWN,
    PERMISSION_DENIED,
    RATE_LIMITED,
    ToolFailure,
    http_error_info,
    map_http_error,
    mask_email,
    redact,
)

MESSAGES = dict(
    api_name="Gmail",
    nothing_changed="Nothing was sent.",
    outcome_unknown="maybe",
    forbidden="Forbidden.",
    not_found="Not found.",
)


def test_tool_failure_text_has_code_prefix():
    failure = ToolFailure("INVALID_INPUT", "bad")
    assert str(failure) == "[INVALID_INPUT] bad"


def test_http_error_info_reads_status_reasons_and_message():
    status, reasons, message = http_error_info(
        make_http_error(403, "accessNotConfigured", "API off", api_status="PERMISSION_DENIED")
    )
    assert status == 403
    assert reasons == {"accessNotConfigured", "PERMISSION_DENIED"}
    assert message == "API off"


@pytest.mark.parametrize(
    ("error", "write", "code"),
    [
        (make_http_error(403, "accessNotConfigured"), True, API_DISABLED),
        (make_http_error(403, None, api_status="SERVICE_DISABLED"), True, API_DISABLED),
        (make_http_error(401, "authError"), True, AUTH_REQUIRED),
        (make_http_error(403, "insufficientPermissions"), True, INSUFFICIENT_SCOPE),
        (make_http_error(429, None), True, RATE_LIMITED),
        (make_http_error(403, "userRateLimitExceeded"), True, RATE_LIMITED),
        (make_http_error(403, None), True, PERMISSION_DENIED),
        (make_http_error(404, "notFound"), True, NOT_FOUND),
        (make_http_error(400, "invalidArgument"), True, GOOGLE_API_ERROR),
        (make_http_error(500, None), True, OUTCOME_UNKNOWN),
        (make_http_error(502, None), False, GOOGLE_API_ERROR),
    ],
)
def test_map_http_error(error, write, code):
    assert map_http_error(error, during_write=write, **MESSAGES).code == code


def test_google_message_is_trimmed_and_scrubbed():
    long_message = (
        "Token ya29.SECRETSECRET rejected; see https://console.cloud.google.com/x " + "x" * 400
    )
    failure = map_http_error(
        make_http_error(400, None, long_message), during_write=True, **MESSAGES
    )
    assert "ya29.SECRET" not in failure.message
    assert "https://" not in failure.message
    assert len(failure.message) < 300


@pytest.mark.parametrize(
    "secret",
    [
        "ya29.a0AfH6SMBx-abc_def",
        "1//0gAbCdEf-ghIJ",
        "GOCSPX-abcDEF123_-",
        "Authorization: Bearer abc.def.ghi",
        '"refresh_token": "abc123"',
        "client_secret=xyz789&",
    ],
)
def test_redact_removes_secrets(secret):
    cleaned = redact(f"before {secret} after")
    assert "[REDACTED]" in cleaned
    for fragment in ("a0AfH6SMBx", "0gAbCdEf", "abcDEF123", "abc.def.ghi", "abc123", "xyz789"):
        assert fragment not in cleaned


def test_mask_email():
    assert mask_email("alex@example.com") == "a***@example.com"
    assert mask_email(None) == "***"
    assert mask_email("nonsense") == "***"
