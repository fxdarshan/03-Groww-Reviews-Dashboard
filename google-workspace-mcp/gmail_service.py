"""Send a plain-text email through the Gmail API (users.messages.send, userId="me").

Validation happens before any credential load or network call. The sender is always the
authorised account: no From header is set and no input can change it.
"""

from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass
from email.message import EmailMessage

import google_auth
from errors import INVALID_INPUT, OUTCOME_UNKNOWN, ToolFailure, execute_google_request

log = logging.getLogger("gws_mcp.gmail")

MAX_SUBJECT_CHARS = 998  # RFC 5322 line-length limit
MAX_BODY_CHARS = 1_000_000  # far below Gmail's 25 MB message limit
MAX_ADDRESS_CHARS = 254
MAX_LOCAL_PART_CHARS = 64

_ADDRESS_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$"
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")  # all C0 controls except tab

NOTHING_SENT = "Nothing was sent."
OUTCOME_UNKNOWN_MESSAGE = (
    "The email may or may not have been sent: the connection to Gmail was interrupted "
    "before Gmail confirmed it. Open Gmail, go to Sent, and look for this subject. If it is "
    "there, do not send it again. If it is not, you can ask to send it again."
)


@dataclass(frozen=True)
class EmailRequest:
    to: str
    subject: str
    body: str
    cc: str | None = None
    bcc: str | None = None


def _validate_address(field: str, value: str | None, *, required: bool) -> str | None:
    if value is None or not value.strip():
        if required:
            raise ToolFailure(INVALID_INPUT, f"'{field}' is required. {NOTHING_SENT}")
        return None
    address = value.strip()
    if _CONTROL_RE.search(address):
        raise ToolFailure(INVALID_INPUT, f"'{field}' must be a single line. {NOTHING_SENT}")
    if "<" in address or ">" in address:
        raise ToolFailure(
            INVALID_INPUT,
            f"'{field}' must be a bare address like name@example.com, without a display "
            f"name or angle brackets. {NOTHING_SENT}",
        )
    if any(sep in address for sep in ",;") or len(address.split()) > 1:
        raise ToolFailure(
            INVALID_INPUT,
            f"Only one email address is allowed in '{field}'. {NOTHING_SENT}",
        )
    local = address.rpartition("@")[0]
    if (
        len(address) > MAX_ADDRESS_CHARS
        or len(local) > MAX_LOCAL_PART_CHARS
        or not _ADDRESS_RE.match(address)
        or ".." in address
        or local.startswith(".")
        or local.endswith(".")
    ):
        raise ToolFailure(INVALID_INPUT, f"'{field}' is not a valid email address. {NOTHING_SENT}")
    return address


def validate_email_request(
    to: str | None,
    subject: str | None,
    body: str | None,
    cc: str | None = None,
    bcc: str | None = None,
) -> EmailRequest:
    """Check every field. Raises ToolFailure(INVALID_INPUT) without echoing the values."""
    to_address = _validate_address("to", to, required=True)
    cc_address = _validate_address("cc", cc, required=False)
    bcc_address = _validate_address("bcc", bcc, required=False)

    if subject is None or not subject.strip():
        raise ToolFailure(INVALID_INPUT, f"'subject' is required. {NOTHING_SENT}")
    if _CONTROL_RE.search(subject):
        raise ToolFailure(INVALID_INPUT, f"'subject' must be a single line of text. {NOTHING_SENT}")
    if len(subject) > MAX_SUBJECT_CHARS:
        raise ToolFailure(
            INVALID_INPUT,
            f"'subject' is too long (max {MAX_SUBJECT_CHARS} characters). {NOTHING_SENT}",
        )

    if body is None or not body.strip():
        raise ToolFailure(INVALID_INPUT, f"'body' is required. {NOTHING_SENT}")
    normalized_body = body.replace("\r\n", "\n").replace("\r", "\n")
    if len(normalized_body) > MAX_BODY_CHARS:
        raise ToolFailure(
            INVALID_INPUT,
            f"'body' is too long (max {MAX_BODY_CHARS:,} characters). {NOTHING_SENT}",
        )

    return EmailRequest(
        to=to_address,  # type: ignore[arg-type]  # required=True never returns None
        subject=subject,
        body=normalized_body,
        cc=cc_address,
        bcc=bcc_address,
    )


def build_raw_message(request: EmailRequest) -> str:
    """Build a text/plain UTF-8 MIME message and encode it as Gmail's base64url ``raw``."""
    message = EmailMessage()
    message["To"] = request.to
    if request.cc:
        message["Cc"] = request.cc
    if request.bcc:
        # Gmail delivers to Bcc recipients and removes this header from what others see.
        message["Bcc"] = request.bcc
    message["Subject"] = request.subject
    message.set_content(request.body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def send_email(
    to: str,
    subject: str,
    body: str,
    cc: str | None = None,
    bcc: str | None = None,
    *,
    service=None,
) -> dict:
    """Validate, then send exactly once. ``service`` is injectable for tests."""
    request = validate_email_request(to, subject, body, cc, bcc)
    raw = build_raw_message(request)
    gmail = service if service is not None else google_auth.build_gmail_client()

    response = execute_google_request(
        gmail.users().messages().send(userId="me", body={"raw": raw}),
        api_name="Gmail",
        during_write=True,
        nothing_changed=NOTHING_SENT,
        outcome_unknown=OUTCOME_UNKNOWN_MESSAGE,
        forbidden="Gmail refused to send this email.",
        not_found="Gmail could not find the account to send from.",
    )

    message_id = response.get("id") if isinstance(response, dict) else None
    if not message_id:
        log.warning("Gmail returned success without a message id")
        raise ToolFailure(OUTCOME_UNKNOWN, OUTCOME_UNKNOWN_MESSAGE)

    recipients = (
        f"{request.to}"
        + (f", cc {request.cc}" if request.cc else "")
        + (f", bcc {request.bcc}" if request.bcc else "")
    )
    return {
        "status": "sent",
        "message_id": message_id,
        "thread_id": response.get("threadId"),
        "to": request.to,
        "cc": request.cc,
        "bcc": request.bcc,
        "subject": request.subject,
        "summary": f"Email sent to {recipients}. Gmail message ID {message_id}.",
    }


# --- Drafts (used by the Groww pulse publisher). Creating a draft never sends it. --------

NO_DRAFT = "No draft was created."
DRAFT_UNKNOWN = (
    "The draft may or may not have been created: the connection to Gmail was interrupted "
    "before Gmail confirmed it. Check the Drafts folder before trying again."
)
MAX_HTML_CHARS = 2_000_000


def build_draft_message(request: EmailRequest, html_body: str | None) -> str:
    """text/plain, or multipart/alternative with an HTML part, as base64url ``raw``."""
    message = EmailMessage()
    message["To"] = request.to
    if request.cc:
        message["Cc"] = request.cc
    if request.bcc:
        message["Bcc"] = request.bcc
    message["Subject"] = request.subject
    message.set_content(request.body)
    if html_body:
        message.add_alternative(html_body, subtype="html")
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def create_gmail_draft(
    to: str,
    subject: str,
    body: str,
    html_body: str | None = None,
    cc: str | None = None,
    bcc: str | None = None,
    *,
    service=None,
) -> dict:
    """Validate, then create one draft in the authorised account. Nothing is sent."""
    request = validate_email_request(to, subject, body, cc, bcc)
    html = html_body if html_body and html_body.strip() else None
    if html and len(html) > MAX_HTML_CHARS:
        raise ToolFailure(
            INVALID_INPUT,
            f"'html_body' is too long (max {MAX_HTML_CHARS:,} characters). {NO_DRAFT}",
        )
    raw = build_draft_message(request, html)
    gmail = service if service is not None else google_auth.build_gmail_client()

    response = execute_google_request(
        gmail.users().drafts().create(userId="me", body={"message": {"raw": raw}}),
        api_name="Gmail",
        during_write=True,
        nothing_changed=NO_DRAFT,
        outcome_unknown=DRAFT_UNKNOWN,
        forbidden="Gmail refused to create this draft.",
        not_found="Gmail could not find the account to create the draft in.",
    )
    draft_id = response.get("id") if isinstance(response, dict) else None
    if not draft_id:
        log.warning("Gmail returned success without a draft id")
        raise ToolFailure(OUTCOME_UNKNOWN, DRAFT_UNKNOWN)
    message = response.get("message") or {}
    return {
        "status": "drafted",
        "draft_id": draft_id,
        "message_id": message.get("id"),
        "to": request.to,
        "subject": request.subject,
        "has_html": html is not None,
        "summary": f"Draft created for {request.to} (draft ID {draft_id}). It was not sent.",
    }
