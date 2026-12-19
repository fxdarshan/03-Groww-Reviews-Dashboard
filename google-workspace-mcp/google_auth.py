"""Google OAuth 2.0 (Desktop app): file paths, token load/refresh/save, consent flow, API clients.

In server mode this module never opens a browser. If there is no usable sign-in, tools
report AUTH_REQUIRED and tell the user to run ``python server.py --auth`` in a terminal.
Nothing in this module writes to stdout.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import threading
from pathlib import Path

import google_auth_httplib2
import httplib2
from google.auth.exceptions import RefreshError, TransportError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from errors import (
    AUTH_REQUIRED,
    CLIENT_SECRET_INVALID,
    CLIENT_SECRET_MISSING,
    NETWORK_ERROR,
    ToolFailure,
    map_auth_refresh_error,
    redact,
)

log = logging.getLogger("gws_mcp.auth")

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
# Drafts only: create_gmail_draft. gmail.compose can also send, but no tool here sends a draft.
GMAIL_COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"
DOCS_SCOPE = "https://www.googleapis.com/auth/documents"
# Only files this app created: move a new doc into a folder, find docs by exact title.
DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
SCOPES = [GMAIL_SEND_SCOPE, GMAIL_COMPOSE_SCOPE, DOCS_SCOPE, DRIVE_FILE_SCOPE]

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_CREDENTIALS_DIR = PROJECT_DIR / "credentials"
ENV_CLIENT_SECRET = "GWS_MCP_CLIENT_SECRET"
ENV_TOKEN = "GWS_MCP_TOKEN"
# Hosted mode (Railway): the full JSON text of each file, set as a secret variable.
# When set, these take priority over the file paths above.
ENV_CLIENT_SECRET_JSON = "GOOGLE_CLIENT_SECRET_JSON"
ENV_TOKEN_JSON = "GOOGLE_TOKEN_JSON"

HTTP_TIMEOUT_SECONDS = 30
CONSENT_TIMEOUT_SECONDS = 300

_AUTH_COMMAND = "python server.py --auth"
_credentials_lock = threading.Lock()
# Credentials loaded from GOOGLE_TOKEN_JSON live here, so refreshed access tokens are
# reused in memory (the container disk is ephemeral and the variable is read-only).
_env_credentials: Credentials | None = None
_env_credentials_source: str | None = None


def using_env_token() -> bool:
    return bool(os.environ.get(ENV_TOKEN_JSON, "").strip())


# --- Paths -----------------------------------------------------------------------------


def client_secret_path() -> Path:
    override = os.environ.get(ENV_CLIENT_SECRET, "").strip()
    return (
        Path(override).expanduser() if override else DEFAULT_CREDENTIALS_DIR / "client_secret.json"
    )


def token_path() -> Path:
    override = os.environ.get(ENV_TOKEN, "").strip()
    return Path(override).expanduser() if override else DEFAULT_CREDENTIALS_DIR / "token.json"


# --- Client secret ---------------------------------------------------------------------


def load_client_config(path: Path | None = None) -> dict:
    """Read and check the OAuth client JSON downloaded from Google Cloud.

    GOOGLE_CLIENT_SECRET_JSON (hosted mode) takes priority over the file.
    """
    env_json = os.environ.get(ENV_CLIENT_SECRET_JSON, "").strip()
    if env_json and path is None:
        try:
            config = json.loads(env_json)
        except ValueError:
            raise ToolFailure(
                CLIENT_SECRET_INVALID,
                f"{ENV_CLIENT_SECRET_JSON} is not valid JSON. Paste the whole content of "
                "client_secret.json into that variable.",
            ) from None
        return _check_client_config(config)
    path = path or client_secret_path()
    if not path.is_file():
        raise ToolFailure(
            CLIENT_SECRET_MISSING,
            f"OAuth client file not found at {path}. In Google Cloud Console create an OAuth "
            "client of type 'Desktop app', download its JSON, and save it there (see README).",
        )
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ToolFailure(
            CLIENT_SECRET_INVALID,
            f"The OAuth client file at {path} could not be read as JSON. Download it again "
            "from Google Cloud Console.",
        ) from None
    return _check_client_config(config)


def _check_client_config(config: object) -> dict:
    installed = config.get("installed") if isinstance(config, dict) else None
    if not isinstance(installed, dict) or not installed.get("client_id"):
        raise ToolFailure(
            CLIENT_SECRET_INVALID,
            "The OAuth client file is not a 'Desktop app' client. In Google Cloud Console "
            "create a new OAuth client with application type 'Desktop app' and download it.",
        )
    return config  # type: ignore[return-value]


# --- Token -----------------------------------------------------------------------------


def _scope_set(value: object) -> set[str]:
    if isinstance(value, str):
        return set(value.split())
    if isinstance(value, (list, tuple, set, frozenset)):
        return {str(item) for item in value}
    return set()


def save_credentials(creds: Credentials, path: Path | None = None) -> None:
    """Write the token atomically, readable only by the current user where the OS allows."""
    path = path or token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        with contextlib.suppress(OSError):
            os.chmod(path.parent, 0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(creds.to_json())
        if os.name != "nt":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)


def _refresh_request() -> google_auth_httplib2.Request:
    return google_auth_httplib2.Request(httplib2.Http(timeout=HTTP_TIMEOUT_SECONDS))


def get_credentials() -> Credentials:
    """Load the saved sign-in, refreshing and re-saving it if the access token has expired.

    Raises ToolFailure (AUTH_REQUIRED, CLIENT_SECRET_*, NETWORK_ERROR). Never opens a browser.
    """
    with _credentials_lock:
        if using_env_token():
            return _get_env_credentials()
        path = token_path()
        if not path.is_file():
            load_client_config()  # Tell the user about a missing client file first.
            raise ToolFailure(
                AUTH_REQUIRED,
                f"Google sign-in is needed. In a terminal, in the project folder, run: "
                f"{_AUTH_COMMAND}  (use the Python inside .venv). Nothing was sent or changed.",
            )
        try:
            creds = Credentials.from_authorized_user_file(str(path))
        except (OSError, ValueError, KeyError, TypeError):
            raise ToolFailure(
                AUTH_REQUIRED,
                f"The saved sign-in file ({path.name}) is damaged. Delete it, then run "
                f"{_AUTH_COMMAND}. Nothing was sent or changed.",
            ) from None

        missing = set(SCOPES) - _scope_set(creds.scopes)
        if missing:
            raise ToolFailure(
                AUTH_REQUIRED,
                f"The saved sign-in does not include every permission this server needs. Delete "
                f"{path.name}, run {_AUTH_COMMAND}, and allow all the Gmail, Google Docs and Drive "
                "access it asks for. Nothing was sent or changed.",
            )

        if not creds.valid:
            if not creds.refresh_token:
                raise ToolFailure(
                    AUTH_REQUIRED,
                    f"The saved sign-in cannot be renewed. Delete {path.name}, then run "
                    f"{_AUTH_COMMAND}. Nothing was sent or changed.",
                )
            try:
                creds.refresh(_refresh_request())
            except (RefreshError, TransportError) as exc:
                log.warning("Token refresh failed: %s", type(exc).__name__)
                raise map_auth_refresh_error(exc) from None
            try:
                save_credentials(creds, path)
            except OSError as exc:
                # The refreshed token still works for this call; it just is not persisted.
                log.warning("Could not save refreshed token: %s", type(exc).__name__)
        return creds


def _get_env_credentials() -> Credentials:
    """Hosted mode: credentials from GOOGLE_TOKEN_JSON, refreshed in memory only.

    Caller holds _credentials_lock.
    """
    global _env_credentials, _env_credentials_source
    raw = os.environ.get(ENV_TOKEN_JSON, "").strip()
    fix = (
        f"On your PC run {_AUTH_COMMAND}, then paste the new token.json into the "
        f"{ENV_TOKEN_JSON} variable. Nothing was sent or changed."
    )
    if _env_credentials is None or _env_credentials_source != raw:
        try:
            info = json.loads(raw)
            creds = Credentials.from_authorized_user_info(info)
        except (ValueError, KeyError, TypeError):
            raise ToolFailure(
                AUTH_REQUIRED, f"{ENV_TOKEN_JSON} is not a valid token.json. {fix}"
            ) from None
        if set(SCOPES) - _scope_set(creds.scopes):
            raise ToolFailure(
                AUTH_REQUIRED,
                f"{ENV_TOKEN_JSON} does not include every permission this server needs. {fix}",
            )
        _env_credentials, _env_credentials_source = creds, raw

    creds = _env_credentials
    if not creds.valid:
        if not creds.refresh_token:
            raise ToolFailure(
                AUTH_REQUIRED, f"The sign-in in {ENV_TOKEN_JSON} cannot be renewed. {fix}"
            )
        try:
            creds.refresh(_refresh_request())
        except RefreshError as exc:
            log.warning("Token refresh failed: %s", type(exc).__name__)
            raise ToolFailure(
                AUTH_REQUIRED,
                "Google sign-in has expired or was revoked (in Testing mode sign-ins expire "
                f"after 7 days). {fix}",
            ) from None
        except TransportError as exc:
            log.warning("Token refresh failed: %s", type(exc).__name__)
            raise map_auth_refresh_error(exc) from None
    return creds


def reset_env_credentials() -> None:
    """Forget cached hosted-mode credentials (used by tests)."""
    global _env_credentials, _env_credentials_source
    with _credentials_lock:
        _env_credentials = None
        _env_credentials_source = None


# --- API clients -----------------------------------------------------------------------


def _authorized_http(creds: Credentials) -> google_auth_httplib2.AuthorizedHttp:
    return google_auth_httplib2.AuthorizedHttp(
        creds, http=httplib2.Http(timeout=HTTP_TIMEOUT_SECONDS)
    )


def build_gmail_client():
    """Gmail v1 client for the authorised account (built per call from fresh credentials)."""
    creds = get_credentials()
    return build("gmail", "v1", http=_authorized_http(creds), cache_discovery=False)


def build_docs_client():
    """Google Docs v1 client for the authorised account (built per call from fresh credentials)."""
    creds = get_credentials()
    return build("docs", "v1", http=_authorized_http(creds), cache_discovery=False)


def build_drive_client():
    """Drive v3 client (drive.file scope: only files this app created)."""
    creds = get_credentials()
    return build("drive", "v3", http=_authorized_http(creds), cache_discovery=False)


# --- Terminal commands (--auth, --check) -------------------------------------------------


def _say(message: str = "") -> None:
    """Terminal output for --auth / --check. Goes to stderr; stdout belongs to MCP."""
    print(message, file=sys.stderr, flush=True)


def run_consent_flow() -> Credentials:
    """Open the browser for Google sign-in and return credentials that hold every scope."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    config = load_client_config()
    # Accept a partial grant from oauthlib so we can give a clear message ourselves.
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    # The library logs the redirect request at INFO, which includes the one-time
    # authorization code. Keep it out of the terminal and logs; the sign-in link is
    # still printed (to stderr) for the user.
    logging.getLogger("google_auth_oauthlib.flow").setLevel(logging.WARNING)
    flow = InstalledAppFlow.from_client_config(config, SCOPES)
    with contextlib.redirect_stdout(sys.stderr):
        creds = flow.run_local_server(
            port=0,
            open_browser=True,
            timeout_seconds=CONSENT_TIMEOUT_SECONDS,
            success_message=(
                "Sign-in complete. You can close this tab and go back to the terminal."
            ),
        )
    granted = _scope_set(getattr(creds, "granted_scopes", None)) or _scope_set(creds.scopes)
    if set(SCOPES) - granted:
        raise ToolFailure(
            AUTH_REQUIRED,
            "Not every permission was granted. Run --auth again and tick both boxes "
            "(send email on your behalf, and see/edit your Google Docs).",
        )
    return creds


def cli_auth() -> int:
    """``python server.py --auth``: sign in once and save the token."""
    _say("Google Workspace MCP server: sign-in")
    if using_env_token():
        _say(f"{ENV_TOKEN_JSON} is set, so the server uses that token, not a file. Unset it")
        _say("in this terminal to sign in and create credentials/token.json.")
        return 1
    path = token_path()
    if path.is_file():
        try:
            get_credentials()
        except ToolFailure as failure:
            if failure.code == NETWORK_ERROR:
                _say(f"[{failure.code}] {failure.message}")
                return 1
            _say(f"Existing sign-in is not usable: [{failure.code}]")
            _say("Starting a new sign-in...")
        else:
            _say(f"Already signed in. Token: {path}")
            _say("To switch accounts or re-consent, delete that file and run --auth again.")
            return 0

    _say("A browser window will open. Sign in with the Google account you added as a test")
    minutes = CONSENT_TIMEOUT_SECONDS // 60
    _say(f"user, and allow both permissions. Waiting up to {minutes} minutes...")
    try:
        creds = run_consent_flow()
    except ToolFailure as failure:
        _say(f"Sign-in failed: [{failure.code}] {failure.message}")
        return 1
    except KeyboardInterrupt:
        _say("Sign-in cancelled. No token was saved.")
        return 1
    except Exception as exc:  # noqa: BLE001 - report any consent failure without a traceback
        name = type(exc).__name__
        if "AccessDenied" in name or "access_denied" in str(exc):
            _say("Sign-in was cancelled or access was denied in the browser. No token was saved.")
        elif "Timeout" in name:
            _say("Timed out waiting for the browser sign-in. No token was saved. Try again.")
        else:
            _say(f"Sign-in failed ({name}): {redact(str(exc))[:300]}")
            _say("No token was saved. See the README troubleshooting section.")
        return 1

    save_credentials(creds, path)
    _say(f"Signed in. Token saved to {path}")
    _say("Keep this file private. Never commit it.")
    return 0


def cli_check() -> int:
    """``python server.py --check``: verify setup without calling Gmail or Docs."""
    ok = True

    def report(passed: bool, message: str) -> None:
        nonlocal ok
        ok = ok and passed
        _say(f"[{'OK' if passed else 'FAIL'}] {message}")

    version = sys.version_info
    report(version >= (3, 11), f"Python {version.major}.{version.minor} (3.11 or newer needed)")
    report(True, f"Python executable: {sys.executable}")

    try:
        load_client_config()
        source = (
            ENV_CLIENT_SECRET_JSON
            if os.environ.get(ENV_CLIENT_SECRET_JSON, "").strip()
            else str(client_secret_path())
        )
        report(True, f"OAuth client: {source}")
    except ToolFailure as failure:
        report(False, failure.message)

    token_source = ENV_TOKEN_JSON if using_env_token() else f"Token file: {token_path()}"
    if not using_env_token() and not token_path().is_file():
        report(False, f"No saved sign-in at {token_path()}. Run: {_AUTH_COMMAND}")
        _say()
        _say("Fix the FAIL items above, then run --check again.")
        return 1
    try:
        creds = get_credentials()
        report(True, f"Signed in; token is valid. {token_source}")
        report(True, "Scopes: " + ", ".join(sorted(_scope_set(creds.scopes))))
    except ToolFailure as failure:
        report(False, f"[{failure.code}] {failure.message}")

    _say()
    _say("Ready for Claude Desktop." if ok else "Fix the FAIL items above, then run --check again.")
    return 0 if ok else 1
