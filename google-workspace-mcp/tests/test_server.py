from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import google_auth
import server
from conftest import FakeDocs, FakeGmail

PROJECT_DIR = Path(server.__file__).resolve().parent


def run(coro):
    return asyncio.run(coro)


async def _list_tools():
    async with Client(server.mcp) as client:
        return (await client.list_tools()).tools


async def _call(name, arguments):
    async with Client(server.mcp) as client:
        return await client.call_tool(name, arguments)


def text_of(result) -> str:
    return "\n".join(part.text for part in result.content if getattr(part, "text", None))


# --- Discovery ------------------------------------------------------------------------------


def test_exactly_these_tools_are_exposed():
    tools = {tool.name: tool for tool in run(_list_tools())}
    assert set(tools) == {
        "send_email",
        "create_gmail_draft",
        "append_to_google_doc",
        "create_google_doc",
        "replace_google_doc_content",
        "find_google_docs",
    }


def test_send_email_schema():
    tool = next(t for t in run(_list_tools()) if t.name == "send_email")
    schema = tool.input_schema
    assert set(schema["properties"]) == {"to", "subject", "body", "cc", "bcc"}
    assert set(schema["required"]) == {"to", "subject", "body"}
    assert "from" not in schema["properties"]
    assert "confirm" in tool.description.lower()
    assert all(prop.get("description") for prop in schema["properties"].values())


def test_append_schema():
    tool = next(t for t in run(_list_tools()) if t.name == "append_to_google_doc")
    assert set(tool.input_schema["required"]) == {"document_id", "content"}
    assert set(tool.input_schema["properties"]) == {"document_id", "content"}
    assert "confirm" in tool.description.lower()


# --- Calls through MCP ------------------------------------------------------------------------


def test_send_email_success_through_mcp(monkeypatch):
    gmail = FakeGmail()
    monkeypatch.setattr(google_auth, "build_gmail_client", lambda: gmail)
    result = run(_call("send_email", {"to": "alex@example.com", "subject": "Hi", "body": "Hello"}))
    assert result.is_error is False
    assert result.structured_content["message_id"] == "msg-123"
    assert len(gmail.calls) == 1


def test_validation_error_is_a_clear_tool_error():
    result = run(_call("send_email", {"to": "bad", "subject": "Hi", "body": "Hello"}))
    assert result.is_error is True
    assert "[INVALID_INPUT]" in text_of(result)


def test_missing_required_argument_is_rejected_by_schema():
    result = run(_call("send_email", {"subject": "Hi", "body": "Hello"}))
    assert result.is_error is True


def test_auth_error_is_reported_without_opening_a_browser(tmp_path):
    (tmp_path / "client_secret.json").write_text(
        json.dumps({"installed": {"client_id": "x"}}), encoding="utf-8"
    )
    result = run(_call("send_email", {"to": "alex@example.com", "subject": "Hi", "body": "Hello"}))
    assert result.is_error is True
    assert "[AUTH_REQUIRED]" in text_of(result)


def test_append_success_through_mcp(monkeypatch):
    docs = FakeDocs()
    monkeypatch.setattr(google_auth, "build_docs_client", lambda: docs)
    result = run(_call("append_to_google_doc", {"document_id": FakeDocs.DOC_ID, "content": "Note"}))
    assert result.is_error is False
    assert result.structured_content["status"] == "appended"


def test_unexpected_exception_is_hidden_from_claude(monkeypatch):
    def boom():
        raise RuntimeError("secret detail ya29.TOKENVALUE at C:/private/path")

    monkeypatch.setattr(google_auth, "build_docs_client", boom)
    result = run(_call("append_to_google_doc", {"document_id": FakeDocs.DOC_ID, "content": "Note"}))
    text = text_of(result)
    assert result.is_error is True
    assert "[INTERNAL_ERROR]" in text
    assert "ya29" not in text and "private" not in text


# --- stdout hygiene -----------------------------------------------------------------------------


def test_source_never_prints_to_stdout():
    for path in PROJECT_DIR.glob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if "print(" in line:
                assert "file=sys.stderr" in line, f"{path.name}: {line.strip()}"


def test_main_check_mode_writes_nothing_to_stdout(capsys):
    assert server.main(["--check"]) == 1
    assert capsys.readouterr().out == ""


async def _stdio_session(tmp_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(PROJECT_DIR / "server.py")],
        env={
            "GWS_MCP_TOKEN": str(tmp_path / "token.json"),
            "GWS_MCP_CLIENT_SECRET": str(tmp_path / "client_secret.json"),
        },
        cwd=str(tmp_path),  # Claude Desktop does not start the server in the project folder
    )
    with open(tmp_path / "server.log", "w", encoding="utf-8") as errlog:
        async with (
            stdio_client(params, errlog=errlog) as (read_stream, write_stream, *_),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools
            result = await session.call_tool(
                "send_email", {"to": "alex@example.com", "subject": "Hi", "body": "Hello"}
            )
            return tools, result


def test_server_runs_over_stdio_from_another_directory(tmp_path):
    tools, result = run(_stdio_session(tmp_path))
    assert {tool.name for tool in tools} == {
        "send_email",
        "create_gmail_draft",
        "append_to_google_doc",
        "create_google_doc",
        "replace_google_doc_content",
        "find_google_docs",
    }
    assert result.is_error is True
    assert "[CLIENT_SECRET_MISSING]" in text_of(result)
    log = (tmp_path / "server.log").read_text(encoding="utf-8")
    assert "Starting google-workspace MCP server" in log
    assert "Hello" not in log  # the body is never logged
