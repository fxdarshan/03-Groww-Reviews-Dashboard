"""Gmail draft publisher. Draft only: there is no send code path. Phase 4, architecture §10.

The draft goes to the `[publish] draft_recipient` alias with the subject
`Groww Review Pulse — <week>`. The body is a short pointer to the Google Doc, which holds
the note: the week, the review counts and the full link, as plain text and HTML (PUB-16).
When the manifest already has a `draft_id` the draft is skipped unless `--force-new-draft`
is given (PUB-11).
"""

from __future__ import annotations

import html as html_lib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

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
SIGN_OFF = "— generated locally; published via MCP (no Google API client in app code)."


@dataclass
class DraftResult:
    draft_id: str | None
    skipped: bool


def email_intro(week: str, counts: Mapping[str, int]) -> list[str]:
    """The lines above the link. `counts` is the manifest's `counts` block."""
    year, number = week.split("-W")
    sunday = date.fromisocalendar(int(year), int(number), 7)
    lines = [f"Groww Weekly Pulse for week ending {sunday} is ready."]
    if "play" in counts and "analysis_corpus" in counts:
        lines.append(
            f"Review count: {counts['play']:,} "
            f"({counts['analysis_corpus']:,} detailed reviews analysed)."
        )
    return lines


def email_text(intro: list[str], doc_url: str) -> str:
    return "\n".join([*intro, "", "Open the Google Doc:", doc_url, "", SIGN_OFF]) + "\n"


def email_html(intro: list[str], doc_url: str) -> str:
    link = html_lib.escape(doc_url, quote=True)
    top = "<br>\n".join(html_lib.escape(line) for line in intro)
    return (
        f"<html><body>\n<p>{top}</p>\n"
        f'<p>Open the Google Doc:<br>\n<a href="{link}">{link}</a></p>\n'
        f"<p>{html_lib.escape(SIGN_OFF)}</p>\n</body></html>\n"
    )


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
