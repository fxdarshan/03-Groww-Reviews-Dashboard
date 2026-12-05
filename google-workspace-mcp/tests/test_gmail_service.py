from __future__ import annotations

import base64
import email
import socket
from email import policy

import httplib2
import pytest
from google.auth.exceptions import RefreshError

import gmail_service
from conftest import FakeGmail, make_http_error
from errors import (
    API_DISABLED,
    AUTH_REQUIRED,
    GOOGLE_API_ERROR,
    INVALID_INPUT,
    NETWORK_ERROR,
    OUTCOME_UNKNOWN,
    PERMISSION_DENIED,
    RATE_LIMITED,
    ToolFailure,
)

VALID = {"to": "alex@example.com", "subject": "Project update", "body": "The prototype is ready."}


def send(service, **overrides):
    return gmail_service.send_email(**{**VALID, **overrides}, service=service)


def decode(raw: str) -> email.message.EmailMessage:
    return email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)


# --- Success ---------------------------------------------------------------------------


def test_valid_email_is_sent_once_with_message_id():
    gmail = FakeGmail()
    result = send(gmail)
    assert result["status"] == "sent"
    assert result["message_id"] == "msg-123"
    assert "msg-123" in result["summary"]
    assert len(gmail.calls) == 1
    call = gmail.calls[0]
    assert call.kwargs["userId"] == "me"
    assert call.num_retries == 0


def test_result_does_not_echo_body():
    result = send(FakeGmail(), body="secret body text")
    assert "secret body text" not in str(result)


def test_mime_message_has_headers_and_plain_text_body():
    gmail = FakeGmail()
    send(gmail, cc="cc@example.com", bcc="bcc@example.com")
    msg = decode(gmail.calls[0].kwargs["body"]["raw"])
    assert msg["To"] == "alex@example.com"
    assert msg["Cc"] == "cc@example.com"
    assert msg["Bcc"] == "bcc@example.com"
    assert msg["Subject"] == "Project update"
    assert msg["From"] is None  # Gmail sets the sender; no impersonation possible
    assert msg.get_content_type() == "text/plain"
    assert msg.get_content().strip() == "The prototype is ready."


def test_cc_and_bcc_omitted_when_not_given_or_blank():
    gmail = FakeGmail()
    result = send(gmail, cc="", bcc="   ")
    msg = decode(gmail.calls[0].kwargs["body"]["raw"])
    assert msg["Cc"] is None and msg["Bcc"] is None
    assert result["cc"] is None and result["bcc"] is None


def test_unicode_subject_and_body_survive():
    gmail = FakeGmail()
    send(gmail, subject="Mise à jour ✓ रिपोर्ट", body="Héllo 👋\r\nline two")
    msg = decode(gmail.calls[0].kwargs["body"]["raw"])
    assert msg["Subject"] == "Mise à jour ✓ रिपोर्ट"
    assert msg.get_content() == "Héllo 👋\nline two\n"


# --- Validation (no network call is made) -------------------------------------------------


@pytest.mark.parametrize("field", ["to", "subject", "body"])
@pytest.mark.parametrize("value", ["", "   ", None])
def test_missing_required_field_is_rejected(field, value):
    gmail = FakeGmail()
    with pytest.raises(ToolFailure) as info:
        send(gmail, **{field: value})
    assert info.value.code == INVALID_INPUT
    assert f"'{field}'" in info.value.message
    assert gmail.calls == []


@pytest.mark.parametrize(
    "address",
    [
        "alex",
        "alex@",
        "@example.com",
        "alex@example",
        "alex@@example.com",
        "alex@exa mple.com",
        "alex..b@example.com",
        ".alex@example.com",
        "alex@-example.com",
        "a" * 65 + "@example.com",
    ],
)
def test_invalid_recipient_is_rejected(address):
    gmail = FakeGmail()
    with pytest.raises(ToolFailure) as info:
        send(gmail, to=address)
    assert info.value.code == INVALID_INPUT
    assert address not in info.value.message  # values are not echoed (or logged)
    assert gmail.calls == []


@pytest.mark.parametrize(
    "address", ["a@example.com,b@example.com", "a@example.com; b@example.com", "a@x.com b@x.com"]
)
def test_multiple_addresses_are_rejected(address):
    with pytest.raises(ToolFailure, match="Only one email address"):
        send(FakeGmail(), cc=address)


def test_display_name_form_is_rejected():
    with pytest.raises(ToolFailure, match="bare address"):
        send(FakeGmail(), to="Alex <alex@example.com>")


@pytest.mark.parametrize("field", ["cc", "bcc"])
def test_invalid_optional_address_is_rejected(field):
    with pytest.raises(ToolFailure) as info:
        send(FakeGmail(), **{field: "not-an-address"})
    assert info.value.code == INVALID_INPUT
    assert f"'{field}'" in info.value.message


@pytest.mark.parametrize("subject", ["Hi\r\nBcc: evil@example.com", "Hi\nthere", "Hi\x00"])
def test_header_injection_in_subject_is_rejected(subject):
    with pytest.raises(ToolFailure, match="single line"):
        send(FakeGmail(), subject=subject)


def test_header_injection_in_address_is_rejected():
    with pytest.raises(ToolFailure) as info:
        send(FakeGmail(), to="alex@example.com\r\nBcc: evil@example.com")
    assert info.value.code == INVALID_INPUT


def test_overlong_subject_and_body_are_rejected():
    with pytest.raises(ToolFailure, match="too long"):
        send(FakeGmail(), subject="x" * 999)
    with pytest.raises(ToolFailure, match="too long"):
        send(FakeGmail(), body="x" * (gmail_service.MAX_BODY_CHARS + 1))


def test_addresses_are_trimmed():
    gmail = FakeGmail()
    result = send(gmail, to="  alex@example.com  ")
    assert result["to"] == "alex@example.com"


# --- API and network failures are never reported as success -------------------------------


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (make_http_error(400, "invalidArgument", "Invalid To header"), GOOGLE_API_ERROR),
        (make_http_error(401, "authError", "Invalid Credentials"), AUTH_REQUIRED),
        (make_http_error(403, "accessNotConfigured", "Gmail API has not been used"), API_DISABLED),
        (
            make_http_error(403, None, "disabled", api_status="PERMISSION_DENIED"),
            PERMISSION_DENIED,
        ),
        (make_http_error(429, "rateLimitExceeded"), RATE_LIMITED),
        (make_http_error(403, "dailyLimitExceeded"), RATE_LIMITED),
        (make_http_error(500, "backendError"), OUTCOME_UNKNOWN),
        (make_http_error(503, None, "unavailable"), OUTCOME_UNKNOWN),
    ],
)
def test_api_errors_are_failures(error, code):
    gmail = FakeGmail(outcome=error)
    with pytest.raises(ToolFailure) as info:
        send(gmail)
    assert info.value.code == code
    assert len(gmail.calls) == 1  # never retried


@pytest.mark.parametrize(
    "exc",
    [TimeoutError("timed out"), TimeoutError(), ConnectionResetError(), BrokenPipeError()],
)
def test_ambiguous_network_failures_report_outcome_unknown(exc):
    gmail = FakeGmail(outcome=exc)
    with pytest.raises(ToolFailure) as info:
        send(gmail)
    assert info.value.code == OUTCOME_UNKNOWN
    assert "Sent" in info.value.message
    assert len(gmail.calls) == 1


@pytest.mark.parametrize(
    "exc",
    [httplib2.ServerNotFoundError("dns"), ConnectionRefusedError(), socket.gaierror()],
)
def test_request_that_never_left_is_a_network_error(exc):
    gmail = FakeGmail(outcome=exc)
    with pytest.raises(ToolFailure) as info:
        send(gmail)
    assert info.value.code == NETWORK_ERROR
    assert "Nothing was sent" in info.value.message


def test_unexpected_exception_during_send_is_outcome_unknown():
    gmail = FakeGmail(outcome=ValueError("could not parse response"))
    with pytest.raises(ToolFailure) as info:
        send(gmail)
    assert info.value.code == OUTCOME_UNKNOWN


@pytest.mark.parametrize("response", [{}, {"id": ""}, {"threadId": "t"}, None, "ok"])
def test_success_without_message_id_is_not_reported_as_sent(response):
    gmail = FakeGmail(outcome=response if response is not None else {})
    with pytest.raises(ToolFailure) as info:
        send(gmail)
    assert info.value.code == OUTCOME_UNKNOWN


def test_refresh_error_from_client_library_is_auth_required():
    gmail = FakeGmail(outcome=RefreshError("invalid_grant"))
    with pytest.raises(ToolFailure) as info:
        send(gmail)
    assert info.value.code == AUTH_REQUIRED


def test_validation_happens_before_credentials_are_loaded(monkeypatch):
    def fail():  # pragma: no cover - must not be called
        raise AssertionError("credentials were loaded before validation")

    monkeypatch.setattr(gmail_service.google_auth, "build_gmail_client", fail)
    with pytest.raises(ToolFailure) as info:
        gmail_service.send_email(to="bad", subject="s", body="b")
    assert info.value.code == INVALID_INPUT
