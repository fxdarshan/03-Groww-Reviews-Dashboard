from __future__ import annotations

import pytest

import docs_service
from conftest import FakeDocs, make_http_error
from errors import (
    API_DISABLED,
    GOOGLE_API_ERROR,
    INVALID_INPUT,
    NETWORK_ERROR,
    NOT_FOUND,
    OUTCOME_UNKNOWN,
    PERMISSION_DENIED,
    ToolFailure,
)

DOC_ID = FakeDocs.DOC_ID


def append(docs, content="Prototype review completed on 30 November 2026.", document_id=DOC_ID):
    return docs_service.append_to_google_doc(document_id, content, service=docs)


def inserted(docs) -> dict:
    [write] = docs.writes()
    [request] = write.kwargs["body"]["requests"]
    return request


# --- Success and request shape ------------------------------------------------------------


def test_text_is_appended_at_end_of_document():
    docs = FakeDocs()
    result = append(docs)
    assert result["status"] == "appended"
    assert result["document_id"] == DOC_ID
    assert result["document_title"] == "Test doc"
    assert result["started_new_paragraph"] is True
    assert DOC_ID in result["summary"]
    request = inserted(docs)
    assert list(request) == ["insertText"]  # only an insert; never a delete or replace
    assert request["insertText"]["endOfSegmentLocation"] == {}
    assert "location" not in request["insertText"]  # no hard-coded index
    assert request["insertText"]["text"] == "\nPrototype review completed on 30 November 2026."


def test_each_call_is_made_once_without_retries():
    docs = FakeDocs()
    append(docs)
    assert [call.name for call in docs.calls] == ["get", "batchUpdate"]
    assert all(call.num_retries == 0 for call in docs.calls)


def test_get_reads_only_title_and_end_indexes():
    docs = FakeDocs()
    append(docs)
    get = docs.calls[0]
    assert get.kwargs["documentId"] == DOC_ID
    assert "title" in get.kwargs["fields"] and "endIndex" in get.kwargs["fields"]


def test_empty_document_gets_no_leading_blank_line():
    docs = FakeDocs(end_index=2)
    result = append(docs, content="First line")
    assert inserted(docs)["insertText"]["text"] == "First line"
    assert result["started_new_paragraph"] is False


def test_trailing_newlines_are_dropped_inner_text_kept_exactly():
    docs = FakeDocs()
    append(docs, content="  Line one\r\n\tLine two  \n\n\n")
    assert inserted(docs)["insertText"]["text"] == "\n  Line one\n\tLine two  "


def test_full_docs_url_is_accepted():
    docs = FakeDocs()
    result = append(docs, document_id=f"https://docs.google.com/document/d/{DOC_ID}/edit?tab=t.0")
    assert result["document_id"] == DOC_ID
    assert docs.writes()[0].kwargs["documentId"] == DOC_ID


def test_unicode_text_is_inserted_unchanged():
    docs = FakeDocs()
    append(docs, content="Résumé ✓ 👋 नमस्ते")
    assert inserted(docs)["insertText"]["text"] == "\nRésumé ✓ 👋 नमस्ते"


def test_result_does_not_echo_content():
    result = append(FakeDocs(), content="private note")
    assert "private note" not in str(result)


# --- Validation ----------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["", "   ", None])
def test_missing_document_id_is_rejected(value):
    docs = FakeDocs()
    with pytest.raises(ToolFailure) as info:
        append(docs, document_id=value)
    assert info.value.code == INVALID_INPUT
    assert docs.calls == []


@pytest.mark.parametrize("value", ["", "  \n ", None])
def test_empty_content_is_rejected(value):
    docs = FakeDocs()
    with pytest.raises(ToolFailure) as info:
        append(docs, content=value)
    assert info.value.code == INVALID_INPUT
    assert docs.calls == []


@pytest.mark.parametrize(
    "value",
    [
        "short",
        "has spaces in the id 1234567890",
        "abc/def/ghi/jkl/mno/pqr/stu",
        "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123/view",
        "https://example.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123/edit",
    ],
)
def test_invalid_document_id_is_rejected(value):
    docs = FakeDocs()
    with pytest.raises(ToolFailure) as info:
        append(docs, document_id=value)
    assert info.value.code == INVALID_INPUT
    assert docs.calls == []


@pytest.mark.parametrize("bad", ["\x00", "\x07", "\x0b", "\x1b", ""])
def test_characters_docs_would_drop_are_rejected(bad):
    docs = FakeDocs()
    with pytest.raises(ToolFailure, match="silently drop"):
        append(docs, content=f"note {bad} here")
    assert docs.calls == []


def test_overlong_content_is_rejected():
    with pytest.raises(ToolFailure, match="too long"):
        append(FakeDocs(), content="x" * (docs_service.MAX_CONTENT_CHARS + 1))


# --- Failures on the read: nothing is written -----------------------------------------------


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (make_http_error(404, "notFound", "Requested entity was not found."), NOT_FOUND),
        (make_http_error(403, None, "The caller does not have permission"), PERMISSION_DENIED),
        (
            make_http_error(403, None, "Docs API disabled", api_status="SERVICE_DISABLED"),
            API_DISABLED,
        ),
        (make_http_error(400, "badRequest", "Invalid requests"), GOOGLE_API_ERROR),
        (make_http_error(503, None, "unavailable"), GOOGLE_API_ERROR),  # read-only: not ambiguous
        (TimeoutError(), NETWORK_ERROR),
    ],
)
def test_failed_read_never_writes(error, code):
    docs = FakeDocs(get_outcome=error)
    with pytest.raises(ToolFailure) as info:
        append(docs)
    assert info.value.code == code
    assert "Nothing was changed" in info.value.message
    assert docs.writes() == []


def test_not_found_message_is_understandable():
    docs = FakeDocs(get_outcome=make_http_error(404, "notFound"))
    with pytest.raises(ToolFailure, match="No Google Doc with this ID"):
        append(docs)


# --- Failures on the write ------------------------------------------------------------------


def test_view_only_document_reports_permission_denied():
    docs = FakeDocs(
        update_outcome=make_http_error(403, None, "The caller does not have permission")
    )
    with pytest.raises(ToolFailure) as info:
        append(docs)
    assert info.value.code == PERMISSION_DENIED
    assert "edit access" in info.value.message


@pytest.mark.parametrize(
    "error", [TimeoutError(), ConnectionResetError(), make_http_error(500, "backendError")]
)
def test_ambiguous_write_reports_outcome_unknown_and_is_not_retried(error):
    docs = FakeDocs(update_outcome=error)
    with pytest.raises(ToolFailure) as info:
        append(docs)
    assert info.value.code == OUTCOME_UNKNOWN
    assert "look at the end" in info.value.message
    assert len(docs.writes()) == 1


@pytest.mark.parametrize("response", [{}, {"documentId": "someOtherDocumentId1234567"}])
def test_write_without_confirmation_is_not_reported_as_success(response):
    docs = FakeDocs(update_outcome=response)
    with pytest.raises(ToolFailure) as info:
        append(docs)
    assert info.value.code == OUTCOME_UNKNOWN


def test_document_is_empty_handles_unknown_shapes():
    assert docs_service.document_is_empty({}) is False
    assert docs_service.document_is_empty({"body": {"content": []}}) is False
    assert docs_service.document_is_empty({"body": {"content": [{"endIndex": 1}, {"endIndex": 2}]}})
