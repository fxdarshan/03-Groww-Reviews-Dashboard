"""Draft and whole-document tools: create_gmail_draft, create_google_doc,
replace_google_doc_content and find_google_docs. Fakes only; Google is never called."""

from __future__ import annotations

import asyncio
import base64
import email
from email import policy

import pytest
from mcp import Client

import docs_service
import gmail_service
import server
from conftest import FakeDocs, FakeDrive, FakeGmail, make_http_error
from errors import INVALID_INPUT, OUTCOME_UNKNOWN, ToolFailure

PULSE = (
    "# Groww Review Pulse — 2026-W48\n\n"
    "## Top themes\n\n"
    "1. **Withdrawals** — 31% · ★2.4\n"
    "   _Withdrawals stall for days._\n\n"
    "- “Quote with an emoji 🙂 inside.” — ★2\n"
    "Price \\*not\\* bold, 5\\_000 units\n"
)


def decode(raw: str) -> email.message.EmailMessage:
    return email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)


# --- markdown_to_doc -------------------------------------------------------------------------


def test_markdown_headings_bullets_bold_italic_and_escapes():
    text, styles = docs_service.markdown_to_doc(PULSE)
    lines = text.split("\n")
    assert lines[0] == "Groww Review Pulse — 2026-W48"
    assert "Top themes" in lines and "#" not in text and "**" not in text
    assert "• “Quote with an emoji 🙂 inside.” — ★2" in lines
    assert "Price *not* bold, 5_000 units" in lines
    kinds = {(k, v) for k, _, _, v in styles}
    assert ("paragraph", "HEADING_1") in kinds and ("paragraph", "HEADING_2") in kinds

    def piece(kind: str) -> str:
        start, end = next((s, e) for k, s, e, _ in styles if k == kind)
        units = text.encode("utf-16-le")
        return units[start * 2 : end * 2].decode("utf-16-le")

    assert piece("bold") == "Withdrawals"
    assert piece("italic") == "Withdrawals stall for days."


def test_utf16_offsets_after_an_emoji():
    text, styles = docs_service.markdown_to_doc("🙂 **bold**")
    (_, start, end, _) = styles[0]
    assert (start, end) == (3, 7)  # the emoji is 2 UTF-16 units, then a space
    assert text == "🙂 bold"


def test_markdown_links_become_doc_links_only_for_https():
    url = "https://docs.google.com/document/d/a_b-c_d/edit"
    text, styles = docs_service.markdown_to_doc(
        f"- [2026-W50]({url}) (7 Dec)\n\\[not\\](https://x.test)\n[no](http://x.test)"
    )
    assert text.split("\n") == [
        "• 2026-W50 (7 Dec)",
        "[not](https://x.test)",
        "[no](http://x.test)",
    ]
    assert styles == [("link", 2, 10, url)]
    requests = docs_service._content_requests(f"[2026-W50]({url})")
    assert requests[-1]["updateTextStyle"] == {
        "range": {"startIndex": 1, "endIndex": 9},
        "textStyle": {"link": {"url": url}},
        "fields": "link",
    }


# --- create_google_doc -----------------------------------------------------------------------


def test_create_doc_writes_formatted_content():
    docs = FakeDocs()
    result = docs_service.create_google_doc("Pulse W48", PULSE, service=docs)
    assert [c.name for c in docs.calls] == ["create", "batchUpdate"]
    assert docs.calls[0].kwargs["body"] == {"title": "Pulse W48"}
    requests = docs.calls[1].kwargs["body"]["requests"]
    assert requests[0]["insertText"]["location"] == {"index": 1}
    assert any("updateParagraphStyle" in r for r in requests[1:])
    assert result["document_id"] == FakeDocs.DOC_ID
    assert result["url"] == f"https://docs.google.com/document/d/{FakeDocs.DOC_ID}/edit"
    assert all(c.num_retries == 0 for c in docs.calls)


def test_create_doc_moves_it_into_a_folder():
    docs, drive = FakeDocs(), FakeDrive()
    result = docs_service.create_google_doc(
        "Pulse", "text", folder_id="folder_ABCDEFGHIJ", service=docs, drive=drive
    )
    assert drive.calls[0].kwargs["addParents"] == "folder_ABCDEFGHIJ"
    assert result["folder_id"] == "folder_ABCDEFGHIJ"


def test_create_doc_content_failure_names_the_created_doc():
    docs = FakeDocs(update_outcome=make_http_error(500, None, "backend"))
    with pytest.raises(ToolFailure) as info:
        docs_service.create_google_doc("Pulse", "text", service=docs)
    assert FakeDocs.DOC_ID in info.value.message
    assert "replace_google_doc_content" in info.value.message


@pytest.mark.parametrize("title", ["", "   ", "two\nlines", "x" * 251])
def test_create_doc_rejects_bad_titles_before_any_call(title):
    docs = FakeDocs()
    with pytest.raises(ToolFailure) as info:
        docs_service.create_google_doc(title, "text", service=docs)
    assert info.value.code == INVALID_INPUT and docs.calls == []


def test_create_doc_rejects_a_bad_folder_id():
    with pytest.raises(ToolFailure, match="folder_id"):
        docs_service.create_google_doc("Pulse", "text", folder_id="../x", service=FakeDocs())


# --- replace_google_doc_content --------------------------------------------------------------


def test_replace_deletes_the_body_then_inserts_in_one_update():
    docs = FakeDocs(end_index=40)
    result = docs_service.replace_google_doc_content(FakeDocs.DOC_ID, PULSE, service=docs)
    assert [c.name for c in docs.calls] == ["get", "batchUpdate"]
    requests = docs.writes()[0].kwargs["body"]["requests"]
    assert requests[0] == {"deleteContentRange": {"range": {"startIndex": 1, "endIndex": 39}}}
    assert "insertText" in requests[1]
    assert result["status"] == "replaced" and result["document_id"] == FakeDocs.DOC_ID


def test_replace_on_an_empty_doc_deletes_nothing():
    docs = FakeDocs(end_index=2)
    docs_service.replace_google_doc_content(FakeDocs.DOC_ID, "text", service=docs)
    assert "insertText" in docs.writes()[0].kwargs["body"]["requests"][0]


def test_replace_missing_doc_is_not_found_and_writes_nothing():
    docs = FakeDocs(get_outcome=make_http_error(404, "notFound", "Requested entity was not found."))
    with pytest.raises(ToolFailure) as info:
        docs_service.replace_google_doc_content(FakeDocs.DOC_ID, "text", service=docs)
    assert info.value.code == "NOT_FOUND" and "deleted" in info.value.message
    assert docs.writes() == []


def test_replace_without_confirmation_is_outcome_unknown():
    docs = FakeDocs(update_outcome={})
    with pytest.raises(ToolFailure) as info:
        docs_service.replace_google_doc_content(FakeDocs.DOC_ID, "text", service=docs)
    assert info.value.code == OUTCOME_UNKNOWN


# --- find_google_docs ------------------------------------------------------------------------


def test_find_queries_exact_title_and_returns_ids():
    drive = FakeDrive(files=[{"id": "abc123", "name": "Groww Review Pulse — 2026-W48"}])
    result = docs_service.find_google_docs("Groww Review Pulse — 2026-W48", drive=drive)
    q = drive.calls[0].kwargs["q"]
    assert "name = 'Groww Review Pulse — 2026-W48'" in q and "trashed = false" in q
    assert result["documents"] == [
        {
            "id": "abc123",
            "title": "Groww Review Pulse — 2026-W48",
            "url": "https://docs.google.com/document/d/abc123/edit",
        }
    ]


def test_find_escapes_quotes_in_the_title():
    drive = FakeDrive()
    docs_service.find_google_docs("Rahul's \\ notes", drive=drive)
    assert "name = 'Rahul\\'s \\\\ notes'" in drive.calls[0].kwargs["q"]


# --- create_gmail_draft ----------------------------------------------------------------------


def test_draft_has_text_and_html_parts_and_is_not_sent():
    gmail = FakeGmail()
    result = gmail_service.create_gmail_draft(
        "pulse@example.com", "Pulse W48", "Plain body", html_body="<p>HTML body</p>", service=gmail
    )
    assert [c.name for c in gmail.calls] == ["drafts.create"]
    message = decode(gmail.calls[0].kwargs["body"]["message"]["raw"])
    assert message["To"] == "pulse@example.com" and message["Subject"] == "Pulse W48"
    types = [part.get_content_type() for part in message.walk()]
    assert "text/plain" in types and "text/html" in types
    assert result["draft_id"] == "r-draft-1" and result["status"] == "drafted"
    assert "not sent" in result["summary"]


def test_draft_without_html_is_plain_text():
    gmail = FakeGmail()
    gmail_service.create_gmail_draft("a@example.com", "S", "Body", service=gmail)
    message = decode(gmail.calls[0].kwargs["body"]["message"]["raw"])
    assert message.get_content_type() == "text/plain"


def test_draft_validation_happens_before_any_call():
    gmail = FakeGmail()
    with pytest.raises(ToolFailure) as info:
        gmail_service.create_gmail_draft("not-an-email", "S", "Body", service=gmail)
    assert info.value.code == INVALID_INPUT and gmail.calls == []


def test_draft_without_id_is_outcome_unknown():
    gmail = FakeGmail()
    gmail.draft_outcome = {}
    with pytest.raises(ToolFailure) as info:
        gmail_service.create_gmail_draft("a@example.com", "S", "Body", service=gmail)
    assert info.value.code == OUTCOME_UNKNOWN


# --- through MCP -----------------------------------------------------------------------------


def test_tools_through_mcp(monkeypatch):
    gmail, docs, drive = FakeGmail(), FakeDocs(), FakeDrive()
    monkeypatch.setattr(gmail_service.google_auth, "build_gmail_client", lambda: gmail)
    monkeypatch.setattr(docs_service.google_auth, "build_docs_client", lambda: docs)
    monkeypatch.setattr(docs_service.google_auth, "build_drive_client", lambda: drive)

    async def calls():
        async with Client(server.mcp) as client:
            draft = await client.call_tool(
                "create_gmail_draft", {"to": "a@example.com", "subject": "S", "body": "B"}
            )
            created = await client.call_tool("create_google_doc", {"title": "T", "content": "C"})
            found = await client.call_tool("find_google_docs", {"title": "T"})
            return draft, created, found

    draft, created, found = asyncio.run(calls())
    assert not draft.is_error and not created.is_error and not found.is_error
    assert "r-draft-1" in draft.content[0].text
    assert FakeDocs.DOC_ID in created.content[0].text
    assert [c.name for c in gmail.calls] == ["drafts.create"]  # never messages.send


def test_tool_annotations():
    async def tools():
        async with Client(server.mcp) as client:
            return {t.name: t for t in (await client.list_tools()).tools}

    listed = asyncio.run(tools())
    assert listed["find_google_docs"].annotations.read_only_hint is True
    assert listed["replace_google_doc_content"].annotations.destructive_hint is True
    assert "overwritten" in listed["replace_google_doc_content"].description
    assert "NOT sent" in listed["create_gmail_draft"].description
