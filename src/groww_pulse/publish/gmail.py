"""Gmail draft publisher. Draft only: there is no send code path. Phase 4, architecture §10.

The draft goes to the `[publish] draft_recipient` alias with the subject
`Groww Review Pulse — <week>`. The body is the full note as plain text and as HTML
(PUB-16), each ending with the doc link. When the manifest already has a `draft_id` the
draft is skipped unless `--force-new-draft` is given (PUB-11).
"""

from __future__ import annotations

import html as html_lib
from dataclasses import dataclass

from groww_pulse.publish.docs import build_args, pick
from groww_pulse.publish.mcp_client import McpTools, PublishError

DEFAULT_ARGS = {
    "gmail.create_draft": {
        "to": "$to",
        "subject": "$title",
        "body": "$text",
        "html_body": "$html",
    }
}
DRAFT_KEYS = ("draftId", "draft_id", "id")
LINK_LABEL = "Read the pulse in Google Docs"


@dataclass
class DraftResult:
    draft_id: str | None
    skipped: bool


def email_text(markdown: str, doc_url: str) -> str:
    return f"{markdown.rstrip()}\n\n{LINK_LABEL}: {doc_url}\n"


def email_html(html: str, doc_url: str) -> str:
    link = html_lib.escape(doc_url, quote=True)
    para = f'<p><a href="{link}">{LINK_LABEL}</a></p>'
    if "</body>" in html:
        return html.replace("</body>", f"{para}\n</body>", 1)
    return f"{html.rstrip()}\n{para}\n"


async def create_draft(
    tools: McpTools,
    *,
    to: str,
    subject: str,
    text: str,
    html: str,
    existing_draft_id: str | None,
    force_new: bool,
) -> DraftResult:
    if existing_draft_id and not force_new:
        return DraftResult(existing_draft_id, skipped=True)
    values: dict[str, str | None] = {"to": to, "title": subject, "text": text, "html": html}
    args = build_args(tools, "gmail.create_draft", values, DEFAULT_ARGS)
    result = await tools.call("gmail.create_draft", args)
    binding = tools.binding("gmail.create_draft")
    draft_id = pick(result, binding.result.get("draft_id"), DRAFT_KEYS)
    if draft_id:
        return DraftResult(draft_id, skipped=False)
    if isinstance(result, str) and result.strip():
        # Some servers only answer "Draft created". Record that a draft exists, so a
        # re-run doesn't make a second one.
        return DraftResult("created-without-id", skipped=False)
    raise PublishError("gmail.create_draft returned nothing; check the Drafts folder.")
