"""Phase 4: publishing through MCP, against in-memory stub MCP servers (no network).

Named after edge cases PUB-01..16. The note is the synthetic golden file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from typer.testing import CliRunner

import groww_pulse.cli as cli
from groww_pulse.config import McpConfig
from groww_pulse.publish import mcp_client
from groww_pulse.publish.docs import DOC_URL
from groww_pulse.publish.mcp_client import McpTools, PublishError
from groww_pulse.publish.pipeline import doc_title, publish_week
from groww_pulse.store.db import connect
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden" / "pulse_2026-W48.md"
WEEK = "2026-W48"
RECIPIENT = "pulse-alias@example.com"


# --- stub servers ------------------------------------------------------------------------------


class Stub:
    """Google Docs + Gmail MCP stubs that record every call."""

    def __init__(self, *, with_search: bool = True, doc_url: bool = True) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.docs: dict[str, dict[str, str]] = {}
        self.drafts: dict[str, dict[str, str]] = {}
        self.created = 0
        self.fail: dict[str, list[str]] = {}  # tool -> error messages to raise, in order
        self.docs_server = MCPServer("docs-stub")
        self.gmail_server = MCPServer("gmail-stub")
        stub = self

        def maybe_fail(tool: str) -> None:
            queue = stub.fail.get(tool)
            if queue:
                raise ToolError(queue.pop(0))

        @self.docs_server.tool()
        def create_document(title: str, content: str, folder_id: str = "") -> dict:
            stub.calls.append(("create_document", {"title": title, "folder_id": folder_id}))
            maybe_fail("create_document")
            stub.created += 1
            doc_id = f"doc{stub.created:04d}abcdefgh"
            stub.docs[doc_id] = {"title": title, "content": content}
            out = {"documentId": doc_id}
            if doc_url:
                out["url"] = f"https://docs.example/{doc_id}"
            return out

        @self.docs_server.tool()
        def update_document(document_id: str, content: str) -> dict:
            stub.calls.append(("update_document", {"document_id": document_id}))
            maybe_fail("update_document")
            if document_id not in stub.docs:
                raise ToolError(f"Document {document_id} not found")
            stub.docs[document_id]["content"] = content
            return {"documentId": document_id}

        if with_search:

            @self.docs_server.tool()
            def search_documents(query: str) -> dict:
                stub.calls.append(("search_documents", {"query": query}))
                return {
                    "files": [
                        {"id": i, "name": d["title"]}
                        for i, d in stub.docs.items()
                        if query in d["title"]
                    ]
                }

        @self.gmail_server.tool()
        def create_draft(to: str, subject: str, body: str, html_body: str = "") -> dict:
            stub.calls.append(("create_draft", {"to": to, "subject": subject}))
            maybe_fail("create_draft")
            draft_id = f"r-{len(stub.drafts) + 1}"
            stub.drafts[draft_id] = {"to": to, "subject": subject, "body": body, "html": html_body}
            return {"id": draft_id, "message": {"id": "m1"}}

        @self.gmail_server.tool()
        def send_email(to: str, subject: str, body: str) -> str:  # must never be called
            stub.calls.append(("send_email", {"to": to}))
            return "sent"

    @property
    def targets(self) -> dict[str, Any]:
        return {"docs": self.docs_server, "gmail": self.gmail_server}

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def mcp_config(*, search: bool = True, **overrides: dict[str, Any]) -> McpConfig:
    tools: dict[str, Any] = {
        "docs.create": {"server": "docs", "tool": "create_document"},
        "docs.update": {"server": "docs", "tool": "update_document"},
        "gmail.create_draft": {"server": "gmail", "tool": "create_draft"},
    }
    if search:
        tools["docs.search"] = {"server": "docs", "tool": "search_documents"}
    for op, binding in overrides.items():
        tools[op.replace("__", ".")] = binding
    return McpConfig.model_validate(
        {
            "servers": {
                "docs": {"transport": "http", "url": "http://localhost:1/mcp"},
                "gmail": {"transport": "http", "url": "http://localhost:2/mcp"},
            },
            "tools": tools,
        }
    )


def settings_with_publish(tmp_path, folder: str | None = None):
    base = make_settings(tmp_path)
    publish = {"draft_recipient": RECIPIENT}
    if folder:
        publish["drive_folder_id"] = folder
    return base.model_validate({**base.model_dump(), "publish": publish})


def composed(tmp_path, *, status: str = "validated", markdown: str | None = None) -> Path:
    out = tmp_path / "out" / WEEK
    out.mkdir(parents=True)
    md = markdown if markdown is not None else GOLDEN.read_text(encoding="utf-8")
    (out / "pulse.md").write_text(md, encoding="utf-8")
    (out / "pulse.html").write_text(f"<html><body><p>{WEEK}</p></body></html>", encoding="utf-8")
    manifest = {
        "run_id": f"{WEEK}-test",
        "iso_week": WEEK,
        "counts": {"play": 1760, "analysis_corpus": 104},
        "publish": {"doc_id": None, "doc_url": None, "draft_id": None},
        "status": status,
    }
    (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return out


def manifest(out: Path) -> dict[str, Any]:
    return json.loads((out / "manifest.json").read_text(encoding="utf-8"))


def run(tmp_path, stub: Stub, config: McpConfig | None = None, **kwargs: Any):
    settings = kwargs.pop("settings", None) or settings_with_publish(tmp_path)
    return publish_week(settings, config or mcp_config(), WEEK, targets=stub.targets, **kwargs)


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(mcp_client.anyio, "sleep", instant)


# --- the happy path and idempotency ------------------------------------------------------------


def test_first_publish_creates_doc_then_draft_with_the_link(tmp_path):
    out = composed(tmp_path)
    stub = Stub()
    report = run(tmp_path, stub)

    assert stub.names() == ["search_documents", "create_document", "create_draft"]
    doc_id = report.doc.doc_id
    assert stub.docs[doc_id]["title"] == doc_title(WEEK) == "Groww Review Pulse — 2026-W48"
    assert stub.docs[doc_id]["content"] == GOLDEN.read_text(encoding="utf-8")  # PUB-15 unchanged
    draft = stub.drafts[report.draft.draft_id]
    assert draft["to"] == RECIPIENT and draft["subject"] == doc_title(WEEK)
    assert report.doc.doc_url in draft["body"] and report.doc.doc_url in draft["html"]
    url = report.doc.doc_url
    assert draft["body"] == (
        "Groww Weekly Pulse for week ending 2026-11-29 is ready.\n"
        "Review count: 1,760 (104 detailed reviews analysed).\n\n"
        f"Open the Google Doc:\n{url}\n\n"
        "— generated locally; published via MCP (no Google API client in app code).\n"
    )
    assert f'<a href="{url}">{url}</a>' in draft["html"]  # PUB-16: HTML and plain-text parts

    m = manifest(out)
    assert m["status"] == "published"
    assert m["publish"]["doc_id"] == doc_id and m["publish"]["draft_id"] == "r-1"
    assert m["publish"]["doc_url"] == report.doc.doc_url and m["publish"]["published_at"]


def test_rerun_updates_the_same_doc_and_makes_no_second_draft(tmp_path):
    composed(tmp_path)
    stub = Stub()
    first = run(tmp_path, stub)
    stub.calls.clear()
    second = run(tmp_path, stub)
    assert stub.names() == ["update_document"]
    assert second.doc.doc_id == first.doc.doc_id and second.doc.action == "updated"
    assert second.draft.skipped and len(stub.drafts) == 1 and len(stub.docs) == 1
    assert second.warnings == []  # PUB-13: the draft only points to the doc


def test_send_tool_is_never_called(tmp_path):
    composed(tmp_path)
    stub = Stub()
    run(tmp_path, stub)
    run(tmp_path, stub, force_new_draft=True)
    assert "send_email" not in stub.names()


def test_runs_row_gets_the_ids(tmp_path):
    out = composed(tmp_path)
    conn = connect(tmp_path / "data" / "pulse.db")
    conn.execute(
        "INSERT INTO runs (run_id, iso_week, status, manifest, created_at) "
        "VALUES (?, ?, 'validated', '{}', '2026-12-06T00:00:00')",
        (f"{WEEK}-test", WEEK),
    )
    conn.commit()
    report = run(tmp_path, Stub(), conn=conn)
    row = conn.execute("SELECT status, doc_id, draft_id, manifest FROM runs").fetchone()
    conn.close()
    assert tuple(row)[:3] == ("published", report.doc.doc_id, "r-1")
    assert json.loads(row[3]) == manifest(out)


def test_dry_run_makes_no_mcp_calls(tmp_path):
    composed(tmp_path)
    stub = Stub()
    report = run(tmp_path, stub, dry_run=True)
    assert stub.calls == [] and report.doc is None and report.dry_run


# --- pre-flight (PUB-01, G12) ------------------------------------------------------------------


def test_PUB_01_no_recipient_fails_before_any_call(tmp_path):
    composed(tmp_path)
    stub = Stub()
    with pytest.raises(PublishError, match="draft_recipient"):
        run(tmp_path, stub, settings=make_settings(tmp_path))
    assert stub.calls == []


def test_PUB_01_folder_placeholder_without_a_folder_fails(tmp_path):
    composed(tmp_path)
    stub = Stub()
    config = mcp_config(
        docs__create={
            "server": "docs",
            "tool": "create_document",
            "args": {"title": "$title", "content": "$markdown", "folder_id": "$folder_id"},
        }
    )
    with pytest.raises(PublishError, match="drive_folder_id"):
        run(tmp_path, stub, config)
    assert stub.calls == []
    report = run(tmp_path, stub, config, settings=settings_with_publish(tmp_path, "fold123"))
    assert ("create_document", {"title": doc_title(WEEK), "folder_id": "fold123"}) in stub.calls
    assert report.doc.action == "created"


def test_pii_in_the_note_blocks_publishing(tmp_path):
    composed(tmp_path, markdown="# Pulse\n\nWrite to someone@example.com for help.\n")
    stub = Stub()
    with pytest.raises(PublishError, match="PII lint failed on the doc body"):
        run(tmp_path, stub)
    assert stub.calls == []


@pytest.mark.parametrize("status", ["failed"])
def test_failed_compose_is_never_published(tmp_path, status):
    composed(tmp_path, status=status)
    with pytest.raises(PublishError, match="not validated"):
        run(tmp_path, Stub())


def test_missing_compose_output(tmp_path):
    with pytest.raises(PublishError, match="pulse compose --week 2026-W48"):
        run(tmp_path, Stub())


# --- server problems ---------------------------------------------------------------------------


def test_PUB_02_server_not_running(tmp_path):
    composed(tmp_path)
    settings = settings_with_publish(tmp_path)
    with pytest.raises(PublishError, match="Couldn't connect to the 'docs' MCP server"):
        publish_week(
            settings,
            mcp_config(),
            WEEK,
            targets={"docs": "http://127.0.0.1:9/mcp", "gmail": Stub().gmail_server},
        )
    assert manifest(tmp_path / "out" / WEEK)["publish"]["doc_id"] is None


def test_PUB_03_auth_error_gets_a_hint_and_no_retry(tmp_path):
    composed(tmp_path)
    stub = Stub()
    stub.fail["create_document"] = ["401 Unauthorized: invalid_grant"]
    with pytest.raises(PublishError, match="re-authenticate"):
        run(tmp_path, stub)
    assert stub.names().count("create_document") == 1


def test_PUB_04_missing_mapped_tool_fails_before_any_call(tmp_path):
    composed(tmp_path)
    stub = Stub()
    config = mcp_config(docs__update={"server": "docs", "tool": "replace_document_text"})
    with pytest.raises(PublishError, match=r"docs.update -> replace_document_text"):
        run(tmp_path, stub, config)
    assert stub.calls == []


def test_PUB_05_argument_shape_error_shows_the_server_message(tmp_path):
    composed(tmp_path)
    stub = Stub()
    config = mcp_config(
        docs__create={
            "server": "docs",
            "tool": "create_document",
            "args": {"name": "$title", "content": "$markdown"},
        }
    )
    with pytest.raises(PublishError, match=r"docs.create \(create_document\) failed"):
        run(tmp_path, stub, config)


def test_PUB_06_send_tool_mapping_is_refused():
    with pytest.raises(ValueError, match="send tool"):
        mcp_config(gmail__create_draft={"server": "gmail", "tool": "send_email"})
    config = mcp_config()
    config.tools["gmail.create_draft"] = config.tools["gmail.create_draft"].model_copy(
        update={"tool": "send_message"}
    )
    with pytest.raises(PublishError, match="send tool"):
        McpTools(config)


def test_PUB_07_search_finds_a_doc_from_a_lost_response(tmp_path):
    out = composed(tmp_path)
    stub = Stub()
    stub.docs["lost0001abcdefgh"] = {"title": doc_title(WEEK), "content": "old"}
    report = run(tmp_path, stub)
    assert stub.names()[:2] == ["search_documents", "update_document"]
    assert report.doc.doc_id == "lost0001abcdefgh" and report.doc.action == "found-and-updated"
    assert len(stub.docs) == 1
    assert manifest(out)["publish"]["doc_id"] == "lost0001abcdefgh"


def test_PUB_07_without_search_it_creates(tmp_path):
    composed(tmp_path)
    stub = Stub(with_search=False)
    report = run(tmp_path, stub, mcp_config(search=False))
    assert stub.names() == ["create_document", "create_draft"]
    assert report.doc.action == "created"


def test_PUB_08_doc_deleted_by_hand_is_recreated_with_a_warning(tmp_path):
    out = composed(tmp_path)
    stub = Stub()
    first = run(tmp_path, stub)
    del stub.docs[first.doc.doc_id]
    second = run(tmp_path, stub)
    assert second.doc.action == "recreated" and second.doc.doc_id != first.doc.doc_id
    assert any("wasn't found" in w for w in second.warnings)
    assert manifest(out)["publish"]["doc_id"] == second.doc.doc_id


def test_PUB_10_doc_id_without_url_gets_the_docs_url(tmp_path):
    composed(tmp_path)
    stub = Stub(doc_url=False)
    report = run(tmp_path, stub)
    assert report.doc.doc_url == DOC_URL.format(report.doc.doc_id)
    assert report.doc.doc_url in stub.drafts["r-1"]["body"]


def test_PUB_10_no_id_at_all_fails_before_the_draft(tmp_path):
    composed(tmp_path)
    stub = Stub()
    config = mcp_config(
        docs__create={"server": "docs", "tool": "create_document", "result": {"doc_id": "nope"}}
    )
    with pytest.raises(PublishError, match="no document id"):
        run(tmp_path, stub, config)
    assert "create_draft" not in stub.names()


def test_PUB_11_existing_draft_is_kept_unless_forced(tmp_path):
    composed(tmp_path)
    stub = Stub()
    run(tmp_path, stub)
    again = run(tmp_path, stub)
    assert again.draft.skipped and len(stub.drafts) == 1
    forced = run(tmp_path, stub, force_new_draft=True)
    assert not forced.draft.skipped and forced.draft.draft_id == "r-2"


def test_PUB_12_rate_limits_retry_three_times_then_fail(tmp_path):
    composed(tmp_path)
    stub = Stub()
    stub.fail["create_document"] = ["429 rate limit exceeded"] * 2
    report = run(tmp_path, stub)
    assert stub.names().count("create_document") == 3 and report.doc.action == "created"

    stub2 = Stub()
    stub2.fail["create_document"] = ["503 service unavailable"] * 5
    composed(tmp_path / "b")
    with pytest.raises(PublishError, match="503"):
        publish_week(
            settings_with_publish(tmp_path / "b"), mcp_config(), WEEK, targets=stub2.targets
        )
    assert stub2.names().count("create_document") == 4  # 1 call + 3 retries


def test_gmail_failure_keeps_the_doc_and_a_rerun_only_drafts(tmp_path):
    out = composed(tmp_path)
    stub = Stub()
    stub.fail["create_draft"] = ["Gmail API error: invalid recipient header"]
    with pytest.raises(PublishError, match="gmail.create_draft"):
        run(tmp_path, stub)
    m = manifest(out)
    assert m["publish"]["doc_id"] and m["publish"]["draft_id"] is None
    assert m["status"] == "validated"
    stub.calls.clear()
    report = run(tmp_path, stub)
    assert stub.names() == ["update_document", "create_draft"]
    assert report.draft.draft_id == "r-1" and len(stub.docs) == 1


def test_custom_argument_and_result_mapping(tmp_path):
    composed(tmp_path)
    stub = Stub()
    config = mcp_config(
        gmail__create_draft={
            "server": "gmail",
            "tool": "create_draft",
            "args": {"to": "$to", "subject": "$title", "body": "$text"},
            "result": {"draft_id": "message.id"},
        }
    )
    report = run(tmp_path, stub, config)
    assert report.draft.draft_id == "m1"
    assert stub.drafts["r-1"]["html"] == ""  # html_body wasn't mapped, so not sent


def test_unknown_placeholder_is_a_config_error():
    with pytest.raises(ValueError, match="unknown placeholders"):
        mcp_config(docs__create={"server": "docs", "tool": "x", "args": {"t": "$titel"}})


# --- repo hygiene ------------------------------------------------------------------------------


def test_repo_has_no_google_client_secrets_or_tokens():
    """The repo holds no Google client ids, secrets or tokens (architecture §10.1)."""
    patterns = [
        re.compile(r"\d{6,}-[a-z0-9]{20,}\.apps\.googleusercontent\.com"),
        re.compile(r"GOCSPX-[A-Za-z0-9_-]{10,}"),
        re.compile(r"ya29\.[A-Za-z0-9_-]{20,}"),
        re.compile(r"1//0[A-Za-z0-9_-]{20,}"),
    ]
    skip = {".venv", ".git", "graft", "data", "out", "google-workspace-mcp", "__pycache__"}
    hits = []
    for path in ROOT.rglob("*"):
        if any(part in skip for part in path.relative_to(ROOT).parts) or not path.is_file():
            continue
        if path.suffix not in {".py", ".toml", ".md", ".yaml", ".yml", ".json", ".txt", ".csv"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        hits += [path.name for p in patterns if p.search(text)]
    assert hits == []


# --- CLI ---------------------------------------------------------------------------------------


def _cli_config(tmp_path) -> list[str]:
    config = tmp_path / "config"
    config.mkdir()
    out = (tmp_path / "out").as_posix()
    data = (tmp_path / "data").as_posix()
    (config / "settings.toml").write_text(
        f'[paths]\ndata_dir = "{data}"\ndb_path = "{data}/pulse.db"\nout_dir = "{out}"\n'
        f'[publish]\ndraft_recipient = "{RECIPIENT}"\n',
        encoding="utf-8",
    )
    (config / "mcp.toml").write_text(
        '[servers.docs]\ntransport = "http"\nurl = "http://localhost:1/mcp"\n'
        '[servers.gmail]\ntransport = "http"\nurl = "http://localhost:2/mcp"\n'
        '[tools."docs.create"]\nserver = "docs"\ntool = "create_document"\n'
        '[tools."docs.update"]\nserver = "docs"\ntool = "update_document"\n'
        '[tools."gmail.create_draft"]\nserver = "gmail"\ntool = "create_draft"\n',
        encoding="utf-8",
    )
    return ["--config-dir", str(config)]


def test_cli_publish_and_dry_run(tmp_path, monkeypatch):
    base = _cli_config(tmp_path)
    composed(tmp_path)
    stub = Stub()
    monkeypatch.setattr(cli, "_mcp_targets", lambda: stub.targets)
    runner = CliRunner()

    result = runner.invoke(cli.app, [*base, "publish", "--week", WEEK, "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "No MCP calls were made" in result.output and stub.calls == []

    result = runner.invoke(cli.app, [*base, "publish", "--week", WEEK])
    assert result.exit_code == 0, result.output
    assert "doc created" in result.output and "Draft only: nothing was sent." in result.output
    assert RECIPIENT not in result.output

    result = runner.invoke(cli.app, [*base, "publish", "--week", WEEK])
    assert result.exit_code == 0
    assert "doc updated" in result.output and "not re-created" in result.output
    assert "Warning" not in result.output


def test_cli_publish_reports_errors_cleanly(tmp_path, monkeypatch):
    base = _cli_config(tmp_path)
    composed(tmp_path)
    stub = Stub()
    stub.fail["create_document"] = ["quota exhausted"] * 9
    monkeypatch.setattr(cli, "_mcp_targets", lambda: stub.targets)
    result = CliRunner().invoke(cli.app, [*base, "publish", "--week", WEEK])
    assert result.exit_code == 1
    assert "Error: docs.create (create_document) failed:" in result.output
    assert "quota exhausted" in result.output


# --- hosted servers: bearer token and timeout ---------------------------------------------------


def hosted_config(**server: Any) -> McpConfig:
    config = mcp_config()
    data = config.model_dump()
    data["servers"]["docs"] = {
        "transport": "http",
        "url": "https://gws.example.onrender.com/mcp",
        "bearer_token_env": "PULSE_MCP_TOKEN",
        **server,
    }
    return McpConfig.model_validate(data)


def test_missing_bearer_token_fails_in_preflight(tmp_path, monkeypatch):
    composed(tmp_path)
    monkeypatch.delenv("PULSE_MCP_TOKEN", raising=False)
    stub = Stub()
    with pytest.raises(PublishError, match="PULSE_MCP_TOKEN"):
        run(tmp_path, stub, hosted_config(), dry_run=True)
    assert stub.calls == []


def test_bearer_token_goes_in_the_authorization_header(monkeypatch):
    from contextlib import AsyncExitStack

    import anyio

    seen: dict[str, Any] = {}
    real = mcp_client.create_mcp_http_client

    def capture(headers=None, timeout=None, auth=None):
        seen.update(headers=headers, timeout=timeout)
        return real(headers=headers, timeout=timeout)

    monkeypatch.setattr(mcp_client, "create_mcp_http_client", capture)
    monkeypatch.setenv("PULSE_MCP_TOKEN", "t" * 40)
    server = hosted_config(timeout_seconds=90).servers["docs"]

    async def go():
        async with AsyncExitStack() as stack:
            return await mcp_client.open_target("docs", server, stack)

    anyio.run(go)
    assert seen["headers"] == {"Authorization": "Bearer " + "t" * 40}
    assert seen["timeout"].connect == 90


@pytest.mark.parametrize(
    ("server", "message"),
    [
        ({"url": "http://gws.example.com/mcp"}, "https"),
        ({"bearer_token_env": "lower_case"}, "pattern"),
    ],
)
def test_bearer_token_config_rules(server, message):
    with pytest.raises(ValueError, match=message):
        hosted_config(**server)
    stdio = {"transport": "stdio", "command": "x", "bearer_token_env": "PULSE_MCP_TOKEN"}
    with pytest.raises(ValueError, match="only applies to http"):
        McpConfig.model_validate(
            {**mcp_config().model_dump(), "servers": {"docs": stdio, "gmail": stdio}}
        )


def test_localhost_http_with_a_token_is_allowed():
    config = hosted_config(url="http://127.0.0.1:8000/mcp")
    assert config.servers["docs"].bearer_token_env == "PULSE_MCP_TOKEN"
