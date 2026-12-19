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


# --- Whole-document tools: create, replace, find (used by the Groww pulse publisher) -------

MAX_TITLE_CHARS = 250
DOC_URL = "https://docs.google.com/document/d/{}/edit"
DOC_MIME = "application/vnd.google-apps.document"

_HEADING = re.compile(r"^(#{1,3})\s+(.*)$")
_BULLET = re.compile(r"^[-*]\s+(.*)$")
_INLINE = re.compile(
    r"\*\*(.+?)\*\*|(?<![\w\\])_(.+?)_(?!\w)"
    r"|(?<!\\)\[((?:\\.|[^\[\]\\])+)\]\((https://[^\s()]+)\)"
)
_ESCAPED = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~])")
_HEADING_STYLES = {1: "HEADING_1", 2: "HEADING_2", 3: "HEADING_3"}

CREATE_NOTHING = "No document was created."
REPLACE_NOTHING = "The document was not changed."
REPLACE_UNKNOWN = (
    "The document may or may not have been replaced: the connection to Google Docs was "
    "interrupted before it confirmed the change. Open the document to check, then retry."
)


def _units(text: str) -> int:
    """Length in UTF-16 code units, which is how the Docs API counts indexes."""
    return len(text.encode("utf-16-le")) // 2


def markdown_to_doc(markdown: str) -> tuple[str, list[tuple[str, int, int, str]]]:
    """Turn simple Markdown into plain text plus style ranges (UTF-16 offsets from 0).

    Handles what the pulse uses: `#`/`##`/`###` headings, `-` bullets (shown as "•"),
    `**bold**`, `_italic_`, `[text](https://...)` links and backslash escapes. Anything else is kept as written.
    Ranges are ("paragraph", start, end, HEADING_n) ("bold"|"italic", start, end, "")
    or ("link", start, end, url).
    """
    out: list[str] = []
    styles: list[tuple[str, int, int, str]] = []
    pos = 0
    for raw_line in markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line, heading = raw_line, 0
        match = _HEADING.match(line)
        if match:
            heading, line = len(match.group(1)), match.group(2)
        else:
            bullet = _BULLET.match(line)
            if bullet:
                line = "• " + bullet.group(1)
        start = pos
        cursor = 0
        for token in _INLINE.finditer(line):
            plain = _ESCAPED.sub(r"\1", line[cursor : token.start()])
            out.append(plain)
            pos += _units(plain)
            inner = _ESCAPED.sub(r"\1", token.group(1) or token.group(2) or token.group(3))
            url = token.group(4) or ""
            kind = "link" if url else "bold" if token.group(1) is not None else "italic"
            styles.append((kind, pos, pos + _units(inner), url))
            out.append(inner)
            pos += _units(inner)
            cursor = token.end()
        rest = _ESCAPED.sub(r"\1", line[cursor:])
        out.append(rest)
        pos += _units(rest)
        if heading:
            styles.append(("paragraph", start, pos, _HEADING_STYLES[heading]))
        out.append("\n")
        pos += 1
    text = "".join(out).rstrip("\n")
    end = _units(text)
    return text, [(k, s, min(e, end), v) for k, s, e, v in styles if s < end]


def _content_requests(markdown: str) -> list[dict]:
    """Insert the text at index 1 (start of an empty body) and apply its styles."""
    text, styles = markdown_to_doc(markdown)
    if not text:
        return []
    end = 1 + _units(text)
    requests: list[dict] = [
        {"insertText": {"location": {"index": 1}, "text": text}},
        # Reset whatever style the cleared body kept, then apply ours.
        {
            "updateParagraphStyle": {
                "range": {"startIndex": 1, "endIndex": end},
                "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                "fields": "namedStyleType",
            }
        },
        {
            "updateTextStyle": {
                "range": {"startIndex": 1, "endIndex": end},
                "textStyle": {"bold": False, "italic": False},
                "fields": "bold,italic,link",
            }
        },
    ]
    for kind, start, stop, value in styles:
        rng = {"startIndex": 1 + start, "endIndex": 1 + stop}
        if stop <= start:
            continue
        if kind == "paragraph":
            requests.append(
                {
                    "updateParagraphStyle": {
                        "range": rng,
                        "paragraphStyle": {"namedStyleType": value},
                        "fields": "namedStyleType",
                    }
                }
            )
        else:
            style = {"link": {"url": value}} if kind == "link" else {kind: True}
            requests.append(
                {"updateTextStyle": {"range": rng, "textStyle": style, "fields": kind}}
            )
    return requests


def validate_title(title: str | None, nothing: str) -> str:
    if title is None or not title.strip():
        raise ToolFailure(INVALID_INPUT, f"'title' is required. {nothing}")
    value = title.strip()
    if "\n" in value or "\r" in value or len(value) > MAX_TITLE_CHARS:
        raise ToolFailure(
            INVALID_INPUT,
            f"'title' must be one line of at most {MAX_TITLE_CHARS} characters. {nothing}",
        )
    return value


def _body_end(document: dict) -> int:
    content = (document.get("body") or {}).get("content")
    ends = [item.get("endIndex") or 0 for item in content or [] if isinstance(item, dict)]
    return max(ends) if ends else 1


def create_google_doc(
    title: str,
    content: str,
    folder_id: str | None = None,
    *,
    service=None,
    drive=None,
) -> dict:
    """Create a Google Doc with this title and content (Markdown is formatted)."""
    name = validate_title(title, CREATE_NOTHING)
    text = validate_content(content)
    folder = folder_id.strip() if folder_id and folder_id.strip() else None
    if folder and not re.fullmatch(r"[A-Za-z0-9_-]{10,128}", folder):
        raise ToolFailure(INVALID_INPUT, f"'folder_id' is not a Drive folder ID. {CREATE_NOTHING}")
    docs = service if service is not None else google_auth.build_docs_client()

    created = execute_google_request(
        docs.documents().create(body={"title": name}),
        api_name="Google Docs",
        during_write=True,
        nothing_changed=CREATE_NOTHING,
        outcome_unknown="The document may or may not have been created: the connection to "
        "Google Docs was interrupted. Search Drive for the title before retrying.",
        forbidden="Your Google account isn't allowed to create documents.",
        not_found="Google Docs could not create the document.",
    )
    doc_id = created.get("documentId") if isinstance(created, dict) else None
    if not doc_id:
        raise ToolFailure(OUTCOME_UNKNOWN, "Google Docs did not return the new document's ID.")

    partial = (
        f"The document '{name}' was created ({doc_id}) but its content was not written. "
        "Call replace_google_doc_content with this ID to fill it."
    )
    execute_google_request(
        docs.documents().batchUpdate(documentId=doc_id, body={"requests": _content_requests(text)}),
        api_name="Google Docs",
        during_write=True,
        nothing_changed=partial,
        outcome_unknown=partial,
        forbidden=partial,
        not_found=partial,
    )

    moved = None
    if folder:
        files = drive if drive is not None else google_auth.build_drive_client()
        not_moved = (
            f"The document was created ({doc_id}) but not moved to the folder. This server "
            "only has drive.file access, so it can use a folder only if it created it or the "
            "folder was opened with it; leave folder_id empty or move the doc by hand."
        )
        execute_google_request(
            files.files().update(
                fileId=doc_id, addParents=folder, removeParents="root", fields="id,parents"
            ),
            api_name="Google Drive",
            during_write=True,
            nothing_changed=not_moved,
            outcome_unknown=not_moved,
            forbidden=not_moved,
            not_found=not_moved,
        )
        moved = folder

    return {
        "status": "created",
        "document_id": doc_id,
        "url": DOC_URL.format(doc_id),
        "title": name,
        "folder_id": moved,
        "summary": f"Created '{name}' ({doc_id}).",
    }


def replace_google_doc_content(document_id: str, content: str, *, service=None) -> dict:
    """Replace the whole body of an existing doc with this content, in one atomic update."""
    doc_id = normalize_document_id(document_id)
    text = validate_content(content)
    docs = service if service is not None else google_auth.build_docs_client()
    errors = {
        "api_name": "Google Docs",
        "nothing_changed": REPLACE_NOTHING,
        "outcome_unknown": REPLACE_UNKNOWN,
        "forbidden": "Your Google account cannot edit this document.",
        "not_found": "No Google Doc with this ID was found (it may have been deleted).",
    }
    document = execute_google_request(
        docs.documents().get(documentId=doc_id, fields="documentId,title,body(content(endIndex))"),
        during_write=False,
        **errors,
    )
    end = _body_end(document or {})
    requests: list[dict] = []
    if end > 2:  # an empty body ends at index 2; the final newline can't be deleted
        requests.append({"deleteContentRange": {"range": {"startIndex": 1, "endIndex": end - 1}}})
    requests += _content_requests(text)
    response = execute_google_request(
        docs.documents().batchUpdate(documentId=doc_id, body={"requests": requests}),
        during_write=True,
        **errors,
    )
    if not isinstance(response, dict) or response.get("documentId") != doc_id:
        raise ToolFailure(OUTCOME_UNKNOWN, REPLACE_UNKNOWN)
    title = (document or {}).get("title") or "(untitled)"
    return {
        "status": "replaced",
        "document_id": doc_id,
        "url": DOC_URL.format(doc_id),
        "title": title,
        "summary": f"Replaced the content of '{title}' ({doc_id}).",
    }


def find_google_docs(title: str, *, drive=None) -> dict:
    """Docs this app created whose name is exactly `title` (drive.file scope), newest first."""
    name = validate_title(title, "")
    files = drive if drive is not None else google_auth.build_drive_client()
    quoted = name.replace("\\", "\\\\").replace("'", "\\'")
    result = execute_google_request(
        files.files().list(
            q=f"name = '{quoted}' and mimeType = '{DOC_MIME}' and trashed = false",
            fields="files(id,name,modifiedTime)",
            orderBy="modifiedTime desc",
            pageSize=10,
            spaces="drive",
        ),
        api_name="Google Drive",
        during_write=False,
        nothing_changed="",
        outcome_unknown="",
        forbidden="Your Google account cannot search Drive.",
        not_found="Drive search failed.",
    )
    documents = [
        {"id": f["id"], "title": f.get("name", ""), "url": DOC_URL.format(f["id"])}
        for f in (result or {}).get("files", [])
        if f.get("id")
    ]
    return {
        "documents": documents,
        "count": len(documents),
        "summary": f"{len(documents)} document(s) named '{name}'.",
    }
