"""Write the weekly note with Claude, validate it, and retry with specific errors (§8.5-§8.6).

One `compose-v2` call at effort `high` returns summaries, quote excerpts and actions as
structured output. Code checks the reply and renders the page. A failed check goes back
to the model with the exact errors, up to `MAX_RETRIES` times; after that the run is
`failed` and nothing can be published (CMP-01, CMP-08, CMP-09).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date

from groww_pulse.analyze.rank import Ranking
from groww_pulse.compose.quotes import CandidateSet
from groww_pulse.compose.render import Note, render_html, render_markdown
from groww_pulse.compose.validate import NoteDraft, check_draft, check_rendered
from groww_pulse.llm.client import InvalidReply, LLMClient, Refused, Truncated
from groww_pulse.llm.prompts import COMPOSE

MAX_RETRIES = 2
MAX_TOKENS = 16_000


@dataclass
class ComposeOutcome:
    status: str  # "validated" or "failed"
    attempts: int
    errors: list[str] = field(default_factory=list)  # from the last attempt
    history: list[list[str]] = field(default_factory=list)  # errors per attempt
    draft: NoteDraft | None = None
    note: Note | None = None
    markdown: str | None = None
    html: str | None = None
    words: int | None = None


def _pct(value: float) -> str:
    return f"{round(value * 100)}%"


def compose_user(ranking: Ranking, cset: CandidateSet) -> str:
    """The data block: stats for the top themes, then the candidates as JSON lines."""
    r = ranking
    lines = [
        f"Week {r.week.label}. Detailed reviews analysed: {r.classified}"
        + (f" over {r.window.weeks} weeks" if r.widened else "")
        + f"; all Play Store reviews this week: {r.total_reviews}.",
        "",
        "Top themes (in rank order):",
    ]
    for stat in r.top:
        lines.append(
            json.dumps(
                {
                    "theme_id": stat.theme_id,
                    "name": stat.name,
                    "reviews": stat.count,
                    "share": _pct(stat.share),
                    "change": stat.change,
                    "avg_rating": round(stat.avg_rating, 1) if stat.avg_rating else None,
                    "negative_share": _pct(stat.negative_share)
                    if stat.negative_share is not None
                    else None,
                    "spike": stat.spike,
                },
                ensure_ascii=False,
            )
        )
    if cset.samples:
        lines += ["", "What a spread of reviews in each theme says (context only, never quote):"]
        lines += [
            json.dumps(
                {"theme_id": tid, "sample": {i: t for i, t in enumerate(texts, 1)}},
                ensure_ascii=False,
            )
            for tid, texts in cset.samples.items()
        ]
    lines += ["", "Quote candidates:"]
    for c in cset.candidates:
        lines.append(
            json.dumps(
                {"id": c.short_id, "theme_id": c.theme_id, "rating": c.rating, "text": c.text},
                ensure_ascii=False,
            )
        )
    return "\n".join(lines)


def _retry_message(draft: NoteDraft | None, errors: list[str]) -> str:
    parts = ["", "Your previous reply failed these checks. Fix every one and reply again in full:"]
    parts += [f"- {e}" for e in errors]
    if draft is not None:
        parts += ["", "Your previous reply:", draft.model_dump_json()]
    return "\n".join(parts)


def compose_note(
    llm: LLMClient,
    ranking: Ranking,
    cset: CandidateSet,
    *,
    generated: date,
    max_retries: int = MAX_RETRIES,
) -> ComposeOutcome:
    base = compose_user(ranking, cset)
    outcome = ComposeOutcome(status="failed", attempts=0)
    user = base
    for _ in range(max_retries + 1):
        outcome.attempts += 1
        try:
            draft = llm.call(
                system=COMPOSE.system,
                user=user,
                schema=NoteDraft,
                effort="high",
                max_tokens=MAX_TOKENS,
            )
        except Truncated:
            errors, draft = ["The reply was cut off. Keep every field short."], None
        except Refused:
            errors, draft = ["The reply was refused. Quote only product feedback."], None
        except InvalidReply:
            errors, draft = ["The reply didn't match the required JSON structure."], None
        else:
            outcome.draft = draft
            check = check_draft(draft, ranking, cset, generated)
            errors = check.errors
            if check.note is not None:
                markdown, html = render_markdown(check.note), render_html(check.note)
                errors, words = check_rendered(markdown, html)
                outcome.note, outcome.markdown, outcome.html = check.note, markdown, html
                outcome.words = words
                if not errors:
                    outcome.status = "validated"
                    outcome.errors = []
                    outcome.history.append([])
                    return outcome
        outcome.history.append(errors)
        outcome.errors = errors
        user = base + "\n" + _retry_message(draft, errors)
    return outcome
