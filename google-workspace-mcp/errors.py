"""Error codes, redaction, and the mapping from Google and network errors to tool failures.

Every failure a tool reports is a ``ToolFailure``. The MCP SDK turns it into an
``isError: true`` result that contains only our message, so raw exception text
(which might include URLs, paths or token fragments) never reaches Claude.
"""

from __future__ import annotations

import errno
import http.client
import json
import re
import socket
import ssl

import httplib2
from google.auth.exceptions import RefreshError, TransportError
from googleapiclient.errors import HttpError
from mcp.server.mcpserver.exceptions import ToolError

# Error codes (see Docs/architecture.md §8.1).
INVALID_INPUT = "INVALID_INPUT"
CLIENT_SECRET_MISSING = "CLIENT_SECRET_MISSING"
CLIENT_SECRET_INVALID = "CLIENT_SECRET_INVALID"
AUTH_REQUIRED = "AUTH_REQUIRED"
API_DISABLED = "API_DISABLED"
PERMISSION_DENIED = "PERMISSION_DENIED"
INSUFFICIENT_SCOPE = "INSUFFICIENT_SCOPE"
NOT_FOUND = "NOT_FOUND"
RATE_LIMITED = "RATE_LIMITED"
GOOGLE_API_ERROR = "GOOGLE_API_ERROR"
NETWORK_ERROR = "NETWORK_ERROR"
OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
INTERNAL_ERROR = "INTERNAL_ERROR"


class ToolFailure(ToolError):
    """A failure reported to Claude as ``[CODE] message``."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"[{code}] {message}")


# --- Redaction -------------------------------------------------------------------------

_SECRET_PATTERNS = [
    re.compile(r"ya29\.[0-9A-Za-z_\-.]+"),  # OAuth access token
    re.compile(r"1//[0-9A-Za-z_\-]+"),  # OAuth refresh token
    re.compile(r"GOCSPX-[0-9A-Za-z_\-]+"),  # OAuth client secret
    re.compile(r"(?i)(bearer\s+)[0-9A-Za-z_\-.~+/=]+"),
    re.compile(
        r"(?i)(\"?(?:access_token|refresh_token|client_secret|id_token|code)\"?\s*[:=]\s*\"?)"
        r"[^\"\s,&}]+"
    ),
]
_URL_PATTERN = re.compile(r"https?://\S+")


def redact(text: str) -> str:
    """Replace anything that looks like an OAuth token or client secret."""
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: m.group(1) + "[REDACTED]", text)
        else:
            text = pattern.sub("[REDACTED]", text)
    return text


def mask_email(address: str | None) -> str:
    """``alex@example.com`` -> ``a***@example.com`` (for debug logs only)."""
    if not address or "@" not in address:
        return "***"
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain}"


def _short_google_message(message: str) -> str:
    message = _URL_PATTERN.sub("(link removed)", redact(message)).strip()
    if len(message) > 200:
        message = message[:197].rstrip() + "..."
    return message


# --- Google HTTP errors ----------------------------------------------------------------

_API_DISABLED_REASONS = {"accessNotConfigured", "SERVICE_DISABLED"}
_SCOPE_REASONS = {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}
_RATE_REASONS = {
    "rateLimitExceeded",
    "userRateLimitExceeded",
    "dailyLimitExceeded",
    "quotaExceeded",
    "RATE_LIMIT_EXCEEDED",
    "RESOURCE_EXHAUSTED",
}


def http_error_info(exc: HttpError) -> tuple[int, set[str], str]:
    """Return ``(status, reasons, message)`` from a Google ``HttpError``."""
    status = int(getattr(exc.resp, "status", 0) or 0)
    reasons: set[str] = set()
    message = ""
    content = exc.content
    try:
        data = json.loads(content.decode("utf-8") if isinstance(content, bytes) else content)
    except (ValueError, TypeError, AttributeError):
        data = None
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        err = data["error"]
        message = str(err.get("message") or "")
        if err.get("status"):
            reasons.add(str(err["status"]))
        for key in ("errors", "details"):
            for item in err.get(key) or []:
                if isinstance(item, dict) and item.get("reason"):
                    reasons.add(str(item["reason"]))
    return status, reasons, message


def map_http_error(
    exc: HttpError,
    *,
    api_name: str,
    during_write: bool,
    nothing_changed: str,
    outcome_unknown: str,
    forbidden: str,
    not_found: str,
) -> ToolFailure:
    """Turn a Google ``HttpError`` into a ``ToolFailure`` with a next step for the user.

    ``during_write`` is True for the call that changes something (send / batchUpdate).
    A server error (5xx) there might have happened after Google acted, so the outcome is
    reported as unknown. On a read-only call, nothing can have changed.
    """
    status, reasons, message = http_error_info(exc)
    short = _short_google_message(message) or f"HTTP {status}"

    if reasons & _API_DISABLED_REASONS:
        return ToolFailure(
            API_DISABLED,
            f"The {api_name} API is not enabled in your Google Cloud project. Enable it under "
            "APIs & Services → Library, wait a minute, then try again. " + nothing_changed,
        )
    if status == 401:
        return ToolFailure(
            AUTH_REQUIRED,
            "Google rejected the saved sign-in. In a terminal, run: python server.py --auth. "
            + nothing_changed,
        )
    if reasons & _SCOPE_REASONS:
        return ToolFailure(
            INSUFFICIENT_SCOPE,
            "The saved sign-in is missing a required permission. Delete credentials/token.json, "
            "run python server.py --auth, and tick both permission boxes. " + nothing_changed,
        )
    if status == 429 or reasons & _RATE_REASONS:
        return ToolFailure(
            RATE_LIMITED,
            "Google rate limit or quota reached. "
            + nothing_changed
            + " Wait a few minutes, then try again.",
        )
    if status == 403:
        return ToolFailure(PERMISSION_DENIED, f"{forbidden} ({short}) {nothing_changed}")
    if status == 404:
        return ToolFailure(NOT_FOUND, f"{not_found} {nothing_changed}")
    if status >= 500:
        if during_write:
            return ToolFailure(OUTCOME_UNKNOWN, outcome_unknown)
        return ToolFailure(
            GOOGLE_API_ERROR,
            f"{api_name} is having trouble right now ({short}). {nothing_changed} "
            "Try again in a few minutes.",
        )
    return ToolFailure(
        GOOGLE_API_ERROR, f"{api_name} rejected the request: {short}. {nothing_changed}"
    )


# --- Network errors --------------------------------------------------------------------

_UNREACHABLE_ERRNOS = {
    errno.ENETUNREACH,
    errno.EHOSTUNREACH,
    errno.ECONNREFUSED,
    getattr(errno, "WSAENETUNREACH", -1),
    getattr(errno, "WSAEHOSTUNREACH", -1),
    getattr(errno, "WSAECONNREFUSED", -1),
}


def request_never_left(exc: BaseException) -> bool:
    """True when the error proves the request never reached Google."""
    if isinstance(
        exc,
        httplib2.ServerNotFoundError
        | ConnectionRefusedError
        | socket.gaierror
        | ssl.SSLCertVerificationError,
    ):
        return True
    if isinstance(exc, (TimeoutError, ConnectionResetError, ConnectionAbortedError)):
        return False
    return isinstance(exc, OSError) and exc.errno in _UNREACHABLE_ERRNOS


def is_network_error(exc: BaseException) -> bool:
    return isinstance(
        exc,
        OSError | httplib2.HttpLib2Error | http.client.HTTPException | TransportError,
    )


def execute_google_request(
    request,
    *,
    api_name: str,
    during_write: bool,
    nothing_changed: str,
    outcome_unknown: str,
    forbidden: str,
    not_found: str,
):
    """Run ``request.execute`` exactly once (no retries) and map every failure.

    For the write call, anything that does not prove the request never reached Google is
    reported as OUTCOME_UNKNOWN: retrying could send an email twice or append text twice.
    """
    try:
        return request.execute(num_retries=0)
    except HttpError as exc:
        raise map_http_error(
            exc,
            api_name=api_name,
            during_write=during_write,
            nothing_changed=nothing_changed,
            outcome_unknown=outcome_unknown,
            forbidden=forbidden,
            not_found=not_found,
        ) from None
    except RefreshError as exc:
        # The client library refreshed the token itself and Google refused it.
        raise map_auth_refresh_error(exc) from None
    except Exception as exc:
        log_name = type(exc).__name__
        if not during_write or (is_network_error(exc) and request_never_left(exc)):
            if not is_network_error(exc):
                raise  # A bug on a read-only call: let the server report INTERNAL_ERROR.
            raise ToolFailure(
                NETWORK_ERROR,
                f"Could not reach {api_name} ({log_name}). {nothing_changed} "
                "Check your internet connection and try again.",
            ) from None
        raise ToolFailure(OUTCOME_UNKNOWN, outcome_unknown) from None


def map_auth_refresh_error(exc: BaseException) -> ToolFailure:
    """Map an error raised while refreshing the access token (before any API call)."""
    if isinstance(exc, RefreshError):
        return ToolFailure(
            AUTH_REQUIRED,
            "Google sign-in has expired or was revoked. Common causes: access was removed in "
            "your Google Account, your password changed, or the app is in Testing mode, where "
            "sign-ins expire after 7 days. Delete credentials/token.json, then in a terminal "
            "run: python server.py --auth. Nothing was sent or changed.",
        )
    return ToolFailure(
        NETWORK_ERROR,
        "Could not reach Google to refresh the sign-in. Nothing was sent or changed. "
        "Check your internet connection and try again.",
    )
