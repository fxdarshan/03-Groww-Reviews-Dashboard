"""Append plain text to the end of an existing Google Doc.

One read (documents.get) checks the document exists and is reachable, gets its title, and
tells us whether it is empty. Then one write (documents.batchUpdate) inserts the text with
``endOfSegmentLocation``, so no index is ever calculated. Existing content is never touched.

Newline rule (see README): the appended text always starts a new paragraph at the end of
the document. Trailing line breaks in the text are dropped; everything else is kept exactly.
"""

from __future__ import annotations

import logging
import re

import google_auth
from errors import INVALID_INPUT, OUTCOME_UNKNOWN, ToolFailure, execute_google_request

log = logging.getLogger("gws_mcp.docs")

MAX_CONTENT_CHARS = 100_000

_DOC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_DOC_URL_RE = re.compile(
    r"^https?://docs\.google\.com/document/(?:u/\d+/)?d/([A-Za-z0-9_-]+)(?:[/?#].*)?$"
)
# Characters the Docs API would silently strip (C0 controls except tab and newline, DEL,
# and the Private Use Area). Rejected so the text shown to the user is the text inserted.
_DROPPED_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-]")

NOTHING_CHANGED = "Nothing was changed in the document."
OUTCOME_UNKNOWN_MESSAGE = (
    "The text may or may not have been appended: the connection to Google Docs was "
    "interrupted before it confirmed the change. Open the document and look at the end. "
    "Retry only if the text is not there, to avoid adding it twice."
)


def normalize_document_id(value: str | None) -> str:
    """Accept a bare document ID or a docs.google.com/document/d/<ID>/... URL."""
    if value is None or not value.strip():
        raise ToolFailure(INVALID_INPUT, f"'document_id' is required. {NOTHING_CHANGED}")
    candidate = value.strip()
    if "://" in candidate or candidate.lower().startswith(("docs.google.com", "www.")):
        if not candidate.lower().startswith(("http://", "https://")):
            candidate = "https://" + candidate
        match = _DOC_URL_RE.match(candidate)
        if not match:
            raise ToolFailure(
                INVALID_INPUT,
                "That is not a Google Docs URL. Use the document ID (the part between /d/ "
                f"and /edit in the document's address) or the full Docs URL. {NOTHING_CHANGED}",
            )
        candidate = match.group(1)
    if not _DOC_ID_RE.match(candidate):
        raise ToolFailure(
            INVALID_INPUT,
            "That does not look like a Google Doc ID. Copy the part between /d/ and /edit "
            f"from the document's address. {NOTHING_CHANGED}",
        )
    return candidate


def validate_content(content: str | None) -> str:
    """Return the text to append: line endings normalised, trailing line breaks removed."""
    if content is None or not content.strip():
        raise ToolFailure(INVALID_INPUT, f"'content' is required. {NOTHING_CHANGED}")
    text = content.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > MAX_CONTENT_CHARS:
        raise ToolFailure(
            INVALID_INPUT,
            f"'content' is too long (max {MAX_CONTENT_CHARS:,} characters). {NOTHING_CHANGED}",
        )
    if _DROPPED_CHARS_RE.search(text):
        raise ToolFailure(
            INVALID_INPUT,
            "The text contains control or private-use characters that Google Docs would "
            f"silently drop. Remove them and try again. {NOTHING_CHANGED}",
        )
    return text.rstrip("\n")


def document_is_empty(document: dict) -> bool:
    """An empty Doc body has a section break and one empty paragraph: end index 2."""
    content = (document.get("body") or {}).get("content")
    ends = [item.get("endIndex") or 0 for item in content or [] if isinstance(item, dict)]
    if not ends:
        return False  # Unknown shape: start a new paragraph to be safe.
    return max(ends) <= 2


def text_to_insert(text: str, *, empty_document: bool) -> str:
    """Prefix one newline unless the document is empty, so the text is its own paragraph."""
    return text if empty_document else "\n" + text


def append_to_google_doc(document_id: str, content: str, *, service=None) -> dict:
    """Validate, read the doc once, then append exactly once. ``service`` is injectable."""
    doc_id = normalize_document_id(document_id)
    text = validate_content(content)
    docs = service if service is not None else google_auth.build_docs_client()

    read_errors = {
        "api_name": "Google Docs",
        "nothing_changed": NOTHING_CHANGED,
        "outcome_unknown": OUTCOME_UNKNOWN_MESSAGE,
        "forbidden": "Your Google account cannot open this document. Ask the owner to share "
        "it with you with edit access.",
        "not_found": "No Google Doc with this ID was found, or it is not shared with your "
        "account. Check the ID in the document's address.",
    }
    document = execute_google_request(
        docs.documents().get(documentId=doc_id, fields="documentId,title,body(content(endIndex))"),
        during_write=False,
        **read_errors,
    )
    title = (document or {}).get("title") or "(untitled)"
    empty = document_is_empty(document or {})

    write_errors = dict(
        read_errors,
        forbidden="Your Google account can view this document but not edit it. Ask the owner "
        "for edit access.",
    )
    response = execute_google_request(
        docs.documents().batchUpdate(
            documentId=doc_id,
            body={
                "requests": [
                    {
                        "insertText": {
                            "endOfSegmentLocation": {},
                            "text": text_to_insert(text, empty_document=empty),
                        }
                    }
                ]
            },
        ),
        during_write=True,
        **write_errors,
    )

    if not isinstance(response, dict) or response.get("documentId") != doc_id:
        log.warning("Docs batchUpdate returned success without the expected documentId")
        raise ToolFailure(OUTCOME_UNKNOWN, OUTCOME_UNKNOWN_MESSAGE)

    return {
        "status": "appended",
        "document_id": doc_id,
        "document_title": title,
        "characters_appended": len(text),
        "started_new_paragraph": not empty,
        "summary": f"Text appended to the end of '{title}' ({doc_id}).",
    }
