"""Hosted mode (--http): config checks, bearer auth, Host check, health route, tool calls."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

import google_auth
import http_server
from conftest import FakeGmail

TOKEN = "t" * 48
GOOD = {"MCP_AUTH_TOKEN": TOKEN, "PUBLIC_HOST": "testserver"}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


def rpc(method, params=None, id_=1):
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}


@pytest.fixture
def client():
    app = http_server.build_app(http_server.load_config(GOOD))
    with TestClient(app) as test_client:
        yield test_client


def authed(token=TOKEN):
    return {**MCP_HEADERS, "Authorization": f"Bearer {token}"}


# --- Config: fail closed ------------------------------------------------------------------------


@pytest.mark.parametrize("token", ["", "short", "x" * 31])
def test_missing_or_weak_token_refuses_to_start(token):
    with pytest.raises(http_server.ConfigError, match="MCP_AUTH_TOKEN"):
        http_server.load_config({**GOOD, "MCP_AUTH_TOKEN": token})


def test_missing_public_host_refuses_to_start():
    with pytest.raises(http_server.ConfigError, match="PUBLIC_HOST"):
        http_server.load_config({"MCP_AUTH_TOKEN": TOKEN})


@pytest.mark.parametrize("host", ["https://example.up.railway.app", "example.com/mcp"])
def test_public_host_must_be_bare(host):
    with pytest.raises(http_server.ConfigError, match="bare hostnames"):
        http_server.load_config({**GOOD, "PUBLIC_HOST": host})


def test_railway_domain_fallback_and_port():
    config = http_server.load_config(
        {"MCP_AUTH_TOKEN": TOKEN, "RAILWAY_PUBLIC_DOMAIN": "Gws.up.railway.app", "PORT": "9123"}
    )
    assert config.allowed_hosts == ("gws.up.railway.app",)
    assert config.port == 9123


def test_render_hostname_fallback():
    config = http_server.load_config(
        {"MCP_AUTH_TOKEN": TOKEN, "RENDER_EXTERNAL_HOSTNAME": "gws-mcp.onrender.com"}
    )
    assert config.allowed_hosts == ("gws-mcp.onrender.com",)


def test_public_host_overrides_platform_hostnames():
    config = http_server.load_config(
        {**GOOD, "RENDER_EXTERNAL_HOSTNAME": "x.onrender.com", "RAILWAY_PUBLIC_DOMAIN": "y.app"}
    )
    assert config.allowed_hosts == ("testserver",)


def test_several_hosts():
    config = http_server.load_config({**GOOD, "PUBLIC_HOST": "a.example, b.example"})
    assert config.allowed_hosts == ("a.example", "b.example")


def test_bad_port():
    with pytest.raises(http_server.ConfigError, match="PORT"):
        http_server.load_config({**GOOD, "PORT": "eighty"})


def test_main_refuses_bad_config_without_starting(monkeypatch, capsys):
    monkeypatch.setattr(http_server.uvicorn, "run", lambda *a, **k: pytest.fail("started"))
    assert http_server.main({"PUBLIC_HOST": "testserver"}) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "Refusing to start" in err


def test_main_starts_uvicorn_with_safe_options(monkeypatch):
    seen = {}
    monkeypatch.setattr(http_server.uvicorn, "run", lambda app, **kwargs: seen.update(kwargs))
    assert http_server.main({**GOOD, "PORT": "8123"}) == 0
    assert seen["host"] == "0.0.0.0" and seen["port"] == 8123
    assert seen["access_log"] is False


# --- Routes -------------------------------------------------------------------------------------


def test_health_needs_no_auth(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_accepts_any_host(client):
    # The platform's health checker may use its own hostname.
    response = client.get("/healthz", headers={"Host": "healthcheck.railway.app"})
    assert response.status_code == 200


def test_mcp_without_token_is_rejected(client):
    response = client.post("/mcp", headers=MCP_HEADERS, json=rpc("tools/list"))
    assert response.status_code == 401


def test_mcp_with_wrong_token_is_rejected_and_no_tool_runs(client, monkeypatch):
    monkeypatch.setattr(google_auth, "build_gmail_client", lambda: pytest.fail("tool ran"))
    params = {"name": "send_email", "arguments": {"to": "a@b.com", "subject": "s", "body": "b"}}
    response = client.post("/mcp", headers=authed("w" * 48), json=rpc("tools/call", params))
    assert response.status_code == 401
    assert TOKEN not in response.text


def test_mcp_with_token_lists_the_tools(client):
    response = client.post("/mcp", headers=authed(), json=rpc("tools/list"))
    assert response.status_code == 200
    names = {tool["name"] for tool in response.json()["result"]["tools"]}
    assert names == {
        "send_email",
        "create_gmail_draft",
        "append_to_google_doc",
        "create_google_doc",
        "replace_google_doc_content",
        "find_google_docs",
    }


def test_wrong_host_is_rejected(client):
    headers = {**authed(), "Host": "evil.example"}
    response = client.post("/mcp", headers=headers, json=rpc("tools/list"))
    assert response.status_code == 421


def test_browser_origin_is_rejected(client):
    headers = {**authed(), "Origin": "https://evil.example"}
    response = client.post("/mcp", headers=headers, json=rpc("tools/list"))
    assert response.status_code == 403


def test_tool_call_over_http(client, monkeypatch):
    gmail = FakeGmail()
    monkeypatch.setattr(google_auth, "build_gmail_client", lambda: gmail)
    params = {
        "name": "send_email",
        "arguments": {"to": "alex@example.com", "subject": "Hi", "body": "Hello"},
    }
    response = client.post("/mcp", headers=authed(), json=rpc("tools/call", params))
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["message_id"] == "msg-123"
    assert len(gmail.calls) == 1


def test_tool_error_over_http_is_clear(client):
    params = {"name": "send_email", "arguments": {"to": "bad", "subject": "Hi", "body": "x"}}
    response = client.post("/mcp", headers=authed(), json=rpc("tools/call", params))
    result = response.json()["result"]
    assert result["isError"] is True
    assert "[INVALID_INPUT]" in result["content"][0]["text"]


def test_no_mcp_on_other_paths(client):
    assert client.post("/", headers=authed(), json=rpc("tools/list")).status_code == 404


# --- Deploy metadata ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"RENDER_GIT_COMMIT": "057771e1234abcd"}, "057771e"),
        ({"RAILWAY_GIT_COMMIT_SHA": "abcdef0123456"}, "abcdef0"),
        ({}, "unknown"),
    ],
)
def test_deployed_commit(env, expected):
    assert http_server.deployed_commit(env) == expected


def test_startup_log_names_the_commit(monkeypatch, caplog):
    monkeypatch.setattr(http_server.uvicorn, "run", lambda app, **kwargs: None)
    with caplog.at_level("INFO", logger="gws_mcp.http"):
        http_server.main({**GOOD, "RENDER_GIT_COMMIT": "1234567890"})
    assert "commit: 1234567" in caplog.text
    assert TOKEN not in caplog.text


def test_render_blueprint_matches_the_server():
    import pathlib

    text = (pathlib.Path(http_server.__file__).parent / "render.yaml").read_text(encoding="utf-8")
    assert "healthCheckPath: /healthz" in text
    assert "runtime: docker" in text
    for secret in ("MCP_AUTH_TOKEN", "GOOGLE_CLIENT_SECRET_JSON", "GOOGLE_TOKEN_JSON"):
        block = text.split(f"key: {secret}", 1)[1].split("- key:", 1)[0]
        assert "sync: false" in block, secret
        assert "value:" not in block, secret
