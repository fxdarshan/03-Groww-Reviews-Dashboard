"""Google Docs publisher (create or update the week's doc). Phase 4, architecture §10.

One doc per week, titled `Groww Review Pulse — <week>`:
- the manifest has a `doc_id`: update that doc; if it was deleted by hand, create a new one
  and warn (PUB-08)
- no `doc_id` and the server has a search tool: look for the exact title first, so a lost
  response can't leave a duplicate (PUB-07, G13)
- otherwise create it
A doc id with no URL gets the standard Docs URL; no id at all is an error (PUB-10).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from groww_pulse.publish.mcp_client import McpTools, PublishError, ToolCallError

DOC_URL = "https://docs.google.com/document/d/{}/edit"
DEFAULT_ARGS: dict[str, dict[str, str]] = {
    "docs.create": {"title": "$title", "content": "$markdown", "folder_id": "$folder_id"},
    "docs.update": {"document_id": "$doc_id", "content": "$markdown"},
    "docs.search": {"query": "$title"},
}
ID_KEYS = ("documentId", "document_id", "docId", "doc_id", "fileId", "file_id", "id")
URL_KEYS = ("url", "documentUrl", "document_url", "docUrl", "doc_url", "webViewLink", "link")
_URL_ID = re.compile(r"docs\.google\.com/document/d/([A-Za-z0-9_-]{10,})")
_NOT_FOUND = re.compile(r"not.?found|\b404\b|no such|does not exist|deleted|trashed", re.I)


@dataclass
class DocResult:
    doc_id: str
    doc_url: str
    action: str  # created | updated | found-and-updated | recreated
    warnings: list[str] = field(default_factory=list)


def build_args(
    tools: McpTools,
    operation: str,
    values: dict[str, str | None],
    defaults: dict[str, dict[str, str]] = DEFAULT_ARGS,
) -> dict[str, Any]:
    """Fill a binding's argument template. Placeholders with no value are left out."""
    template = tools.binding(operation).args or defaults.get(operation, {})
    args: dict[str, Any] = {}
    for name, spec in template.items():
        if spec.startswith("$"):
            value = values.get(spec[1:])
            if value is None:
                continue
            args[name] = value
        else:
            args[name] = spec
    return args


def pick(result: Any, path: str | None, keys: tuple[str, ...]) -> str | None:
    """A string field from a tool result: a configured dotted path, else common names."""
    if path:
        node: Any = result
        for part in path.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
                node = node[int(part)]
            else:
                return None
        return str(node) if isinstance(node, str | int) and str(node) else None
    for node in _dicts(result):
        for key in keys:
            value = node.get(key)
            if isinstance(value, str | int) and str(value):
                return str(value)
    return None


def _dicts(node: Any, depth: int = 0) -> list[dict]:
    """Dicts in a result, outermost first (a result often wraps the doc in `document`)."""
    if depth > 3:
        return []
    found: list[dict] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            found += _dicts(value, depth + 1)
    elif isinstance(node, list):
        for value in node:
            found += _dicts(value, depth + 1)
    return found


def _ids(tools: McpTools, operation: str, result: Any) -> tuple[str | None, str | None]:
    paths = tools.binding(operation).result
    doc_id = pick(result, paths.get("doc_id"), ID_KEYS)
    doc_url = pick(result, paths.get("doc_url"), URL_KEYS)
    if isinstance(result, str):
        match = _URL_ID.search(result)
        if match:
            doc_id = doc_id or match.group(1)
    if doc_url and not doc_id:
        match = _URL_ID.search(doc_url)
        doc_id = match.group(1) if match else None
    return doc_id, doc_url


def _search(tools: McpTools, result: Any, title: str) -> str | None:
    """The id of a search hit whose title is exactly `title`, if any."""
    for node in _dicts(result):
        name = node.get("title", node.get("name"))
        if name == title:
            found = pick(node, None, ID_KEYS)
            if found:
                return found
    return None


async def publish_doc(
    tools: McpTools,
    *,
    title: str,
    markdown: str,
    doc_id: str | None,
    folder_id: str | None,
) -> DocResult:
    values: dict[str, str | None] = {
        "title": title,
        "markdown": markdown,
        "folder_id": folder_id,
        "doc_id": doc_id,
    }
    warnings: list[str] = []
    action = "updated"

    if doc_id is None and tools.has("docs.search"):
        hits = await tools.call("docs.search", build_args(tools, "docs.search", values))
        doc_id = _search(tools, hits, title)
        action = "found-and-updated"

    if doc_id is not None:
        values["doc_id"] = doc_id
        try:
            result = await tools.call("docs.update", build_args(tools, "docs.update", values))
        except ToolCallError as exc:
            if not _NOT_FOUND.search(str(exc)):
                raise
            warnings.append(
                f"The doc {doc_id} from the manifest wasn't found (deleted by hand?); "
                "created a new one."
            )
            doc_id = None
            action = "recreated"
        else:
            _, url = _ids(tools, "docs.update", result)
            return DocResult(doc_id, url or DOC_URL.format(doc_id), action, warnings)

    result = await tools.call("docs.create", build_args(tools, "docs.create", values))
    new_id, url = _ids(tools, "docs.create", result)
    if not new_id:
        raise PublishError(
            "docs.create returned no document id, so the draft would have no link. Set "
            '[tools."docs.create"] result = { doc_id = "<path>" } in config/mcp.toml.'
        )
    action = "recreated" if action == "recreated" else "created"
    return DocResult(new_id, url or DOC_URL.format(new_id), action, warnings)
