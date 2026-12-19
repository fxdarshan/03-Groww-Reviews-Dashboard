from __future__ import annotations

import json
import os
import stat

import pytest
from google.auth.exceptions import RefreshError, TransportError
from google.oauth2.credentials import Credentials

import google_auth
from errors import (
    AUTH_REQUIRED,
    CLIENT_SECRET_INVALID,
    CLIENT_SECRET_MISSING,
    NETWORK_ERROR,
    ToolFailure,
)

CLIENT = {
    "installed": {
        "client_id": "test-client.apps.googleusercontent.com",
        "client_secret": "test-secret",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }
}


def write_client(tmp_path, data=CLIENT):
    path = tmp_path / "client_secret.json"
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
    return path


def write_token(tmp_path, *, scopes=google_auth.SCOPES, expiry="2099-01-01T00:00:00Z", **extra):
    data = {
        "token": "test-access-token",
        "refresh_token": "test-refresh-token",
        "client_id": "test-client.apps.googleusercontent.com",
        "client_secret": "test-secret",
        "token_uri": "https://oauth2.googleapis.com/token",
        "scopes": scopes,
        "expiry": expiry,
        **extra,
    }
    path = tmp_path / "token.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


# --- Paths -----------------------------------------------------------------------------------


def test_paths_come_from_env_overrides(tmp_path):
    assert google_auth.client_secret_path() == tmp_path / "client_secret.json"
    assert google_auth.token_path() == tmp_path / "token.json"


def test_default_paths_are_next_to_server_not_cwd(monkeypatch):
    monkeypatch.delenv("GWS_MCP_CLIENT_SECRET")
    monkeypatch.delenv("GWS_MCP_TOKEN")
    assert google_auth.token_path() == google_auth.PROJECT_DIR / "credentials" / "token.json"
    assert google_auth.client_secret_path().parent == google_auth.PROJECT_DIR / "credentials"


# --- Client secret ---------------------------------------------------------------------------


def test_missing_client_secret_and_token(tmp_path):
    with pytest.raises(ToolFailure) as info:
        google_auth.get_credentials()
    assert info.value.code == CLIENT_SECRET_MISSING


@pytest.mark.parametrize("data", ["not json", {"web": CLIENT["installed"]}, {"installed": {}}])
def test_wrong_or_damaged_client_secret(tmp_path, data):
    write_client(tmp_path, data)
    with pytest.raises(ToolFailure) as info:
        google_auth.load_client_config()
    assert info.value.code == CLIENT_SECRET_INVALID


# --- Token -----------------------------------------------------------------------------------


def test_missing_token_asks_for_auth_and_never_opens_browser(tmp_path, monkeypatch):
    write_client(tmp_path)
    import google_auth_oauthlib.flow as flow_module

    def no_browser(*args, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("server mode opened the consent flow")

    monkeypatch.setattr(flow_module.InstalledAppFlow, "run_local_server", no_browser)
    with pytest.raises(ToolFailure) as info:
        google_auth.get_credentials()
    assert info.value.code == AUTH_REQUIRED
    assert "--auth" in info.value.message


def test_damaged_token(tmp_path):
    (tmp_path / "token.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(ToolFailure) as info:
        google_auth.get_credentials()
    assert info.value.code == AUTH_REQUIRED
    assert "damaged" in info.value.message


def test_token_missing_a_scope(tmp_path):
    write_token(tmp_path, scopes=[google_auth.GMAIL_SEND_SCOPE])
    with pytest.raises(ToolFailure) as info:
        google_auth.get_credentials()
    assert info.value.code == AUTH_REQUIRED


def test_valid_token_is_used_without_refresh(tmp_path, monkeypatch):
    write_token(tmp_path)
    monkeypatch.setattr(Credentials, "refresh", lambda self, request: pytest.fail("refreshed"))
    creds = google_auth.get_credentials()
    assert creds.token == "test-access-token"


def test_expired_token_is_refreshed_and_saved_atomically(tmp_path, monkeypatch):
    path = write_token(tmp_path, expiry="2000-01-01T00:00:00Z")

    def fake_refresh(self, request):
        self.token = "new-access-token"
        self.expiry = None

    monkeypatch.setattr(Credentials, "refresh", fake_refresh)
    creds = google_auth.get_credentials()
    assert creds.token == "new-access-token"
    assert json.loads(path.read_text(encoding="utf-8"))["token"] == "new-access-token"
    assert not (tmp_path / "token.json.tmp").exists()


@pytest.mark.parametrize(
    ("exc", "code"),
    [(RefreshError("invalid_grant"), AUTH_REQUIRED), (TransportError("offline"), NETWORK_ERROR)],
)
def test_refresh_failures(tmp_path, monkeypatch, exc, code):
    write_token(tmp_path, expiry="2000-01-01T00:00:00Z")

    def failing_refresh(self, request):
        raise exc

    monkeypatch.setattr(Credentials, "refresh", failing_refresh)
    with pytest.raises(ToolFailure) as info:
        google_auth.get_credentials()
    assert info.value.code == code
    assert "test-refresh-token" not in info.value.message


def test_expired_token_without_refresh_token(tmp_path):
    path = tmp_path / "token.json"
    data = {
        "token": "t",
        "refresh_token": None,
        "client_id": "c",
        "client_secret": "s",
        "scopes": google_auth.SCOPES,
        "expiry": "2000-01-01T00:00:00Z",
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ToolFailure) as info:
        google_auth.get_credentials()
    assert info.value.code == AUTH_REQUIRED


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_saved_token_is_user_only(tmp_path):
    creds = Credentials(token="t", refresh_token="r", client_id="c", client_secret="s")
    path = tmp_path / "sub" / "token.json"
    google_auth.save_credentials(creds, path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


# --- Consent flow (--auth) -------------------------------------------------------------------


class FakeFlow:
    granted: list[str] = google_auth.SCOPES

    @classmethod
    def from_client_config(cls, config, scopes):
        assert scopes == google_auth.SCOPES  # least privilege: exactly these four
        return cls()

    def run_local_server(self, **kwargs):
        print("Please visit this URL")  # the real flow prints to stdout
        assert kwargs["port"] == 0
        return Credentials(
            token="t",
            refresh_token="r",
            client_id="c",
            client_secret="s",
            token_uri="https://oauth2.googleapis.com/token",
            scopes=google_auth.SCOPES,
            granted_scopes=self.granted,
        )


@pytest.fixture
def fake_flow(monkeypatch, tmp_path):
    import google_auth_oauthlib.flow as flow_module

    write_client(tmp_path)
    monkeypatch.setattr(flow_module, "InstalledAppFlow", FakeFlow)
    return FakeFlow


def test_cli_auth_saves_token_and_keeps_stdout_clean(fake_flow, tmp_path, capsys):
    assert google_auth.cli_auth() == 0
    out, err = capsys.readouterr()
    assert out == ""
    assert "Please visit this URL" in err
    assert (tmp_path / "token.json").is_file()


def test_consent_flow_does_not_log_authorization_code(fake_flow):
    import logging

    google_auth.run_consent_flow()
    assert logging.getLogger("google_auth_oauthlib.flow").getEffectiveLevel() >= logging.WARNING


def test_cli_auth_rejects_partial_grant(fake_flow, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fake_flow, "granted", [google_auth.GMAIL_SEND_SCOPE])
    assert google_auth.cli_auth() == 1
    assert not (tmp_path / "token.json").exists()
    assert "both" in capsys.readouterr().err


def test_cli_auth_reports_cancelled_consent(fake_flow, tmp_path, monkeypatch, capsys):
    class AccessDeniedError(Exception):
        pass

    def denied(self, **kwargs):
        raise AccessDeniedError("(access_denied) User denied access")

    monkeypatch.setattr(fake_flow, "run_local_server", denied)
    assert google_auth.cli_auth() == 1
    assert "cancelled or access was denied" in capsys.readouterr().err
    assert not (tmp_path / "token.json").exists()


def test_cli_auth_with_existing_valid_token(tmp_path, capsys):
    write_token(tmp_path)
    assert google_auth.cli_auth() == 0
    assert "Already signed in" in capsys.readouterr().err


def test_cli_check_fails_without_setup_and_writes_only_to_stderr(capsys):
    assert google_auth.cli_check() == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "[FAIL]" in err


def test_cli_check_passes_with_client_and_token(tmp_path, capsys):
    write_client(tmp_path)
    write_token(tmp_path)
    assert google_auth.cli_check() == 0
    err = capsys.readouterr().err
    assert "Ready for Claude Desktop" in err
    assert "test-access-token" not in err and "test-secret" not in err


# --- Hosted mode: GOOGLE_TOKEN_JSON / GOOGLE_CLIENT_SECRET_JSON ---------------------------------


def token_json(*, scopes=google_auth.SCOPES, expiry="2099-01-01T00:00:00Z") -> str:
    return json.dumps(
        {
            "token": "env-access-token",
            "refresh_token": "env-refresh-token",
            "client_id": "test-client.apps.googleusercontent.com",
            "client_secret": "test-secret",
            "token_uri": "https://oauth2.googleapis.com/token",
            "scopes": scopes,
            "expiry": expiry,
        }
    )


def test_env_token_is_used_instead_of_file(tmp_path, monkeypatch):
    write_token(tmp_path)  # a file token exists too; the variable wins
    monkeypatch.setenv("GOOGLE_TOKEN_JSON", token_json())
    assert google_auth.get_credentials().token == "env-access-token"


def test_env_token_refreshes_in_memory_without_writing_files(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_TOKEN_JSON", token_json(expiry="2000-01-01T00:00:00Z"))
    calls = []

    def fake_refresh(self, request):
        calls.append(1)
        self.token = "refreshed"
        self.expiry = None

    monkeypatch.setattr(Credentials, "refresh", fake_refresh)
    assert google_auth.get_credentials().token == "refreshed"
    assert google_auth.get_credentials().token == "refreshed"  # cached, not refreshed again
    assert calls == [1]
    assert not (tmp_path / "token.json").exists()


@pytest.mark.parametrize(
    ("value", "fragment"),
    [
        ("{broken", "not a valid token.json"),
        (token_json(scopes=[google_auth.DOCS_SCOPE]), "permission"),
    ],
)
def test_bad_env_token(monkeypatch, value, fragment):
    monkeypatch.setenv("GOOGLE_TOKEN_JSON", value)
    with pytest.raises(ToolFailure) as info:
        google_auth.get_credentials()
    assert info.value.code == AUTH_REQUIRED
    assert fragment in info.value.message
    assert "GOOGLE_TOKEN_JSON" in info.value.message


def test_env_token_refresh_failure_explains_how_to_update_the_variable(monkeypatch):
    monkeypatch.setenv("GOOGLE_TOKEN_JSON", token_json(expiry="2000-01-01T00:00:00Z"))

    def failing_refresh(self, request):
        raise RefreshError("invalid_grant")

    monkeypatch.setattr(Credentials, "refresh", failing_refresh)
    with pytest.raises(ToolFailure) as info:
        google_auth.get_credentials()
    assert info.value.code == AUTH_REQUIRED
    assert "GOOGLE_TOKEN_JSON" in info.value.message
    assert "env-refresh-token" not in info.value.message


def test_changed_env_token_is_reloaded(monkeypatch):
    monkeypatch.setenv("GOOGLE_TOKEN_JSON", token_json())
    google_auth.get_credentials()
    monkeypatch.setenv("GOOGLE_TOKEN_JSON", token_json().replace("env-access-token", "second"))
    assert google_auth.get_credentials().token == "second"


def test_env_client_secret(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET_JSON", json.dumps(CLIENT))
    assert google_auth.load_client_config()["installed"]["client_id"].startswith("test-client")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET_JSON", "not json")
    with pytest.raises(ToolFailure) as info:
        google_auth.load_client_config()
    assert info.value.code == CLIENT_SECRET_INVALID


def test_cli_check_passes_in_hosted_mode(monkeypatch, capsys):
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET_JSON", json.dumps(CLIENT))
    monkeypatch.setenv("GOOGLE_TOKEN_JSON", token_json())
    assert google_auth.cli_check() == 0
    err = capsys.readouterr().err
    assert "GOOGLE_TOKEN_JSON" in err and "env-access-token" not in err


def test_cli_auth_refuses_while_env_token_is_set(monkeypatch, capsys):
    monkeypatch.setenv("GOOGLE_TOKEN_JSON", token_json())
    assert google_auth.cli_auth() == 1
    assert "Unset it" in capsys.readouterr().err
