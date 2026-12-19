"""Fail-closed validators for the composed note (architecture §8.6, edge cases QTE, CMP).

`check_draft` turns the model's reply into a renderable `Note` or a list of specific
errors to send back to the model. `check_rendered` checks the page itself: the word
limit and the PII lint. Error messages name fields, ids and counts, never review text,
so they are safe to store in the manifest.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date

from pydantic import BaseModel, Field

from groww_pulse.analyze.corpus import latin_share, word_count
from groww_pulse.analyze.rank import Ranking
from groww_pulse.compose.quotes import ACCUSATION, CandidateSet, hinglish_words, shingles, similar
from groww_pulse.compose.render import ActionLine, Note, QuoteLine, body_word_count
from groww_pulse.privacy.scrub import REDACTED, lint, name_hits

MAX_WORDS = 250
EXCERPT_WORDS = (6, 25)
SUMMARY_WORDS = 15
ACTION_WORDS = 18
MAX_ACCUSATIONS = 1
MIN_SUPPORT = 2  # different sample reviews behind each point; the prompt asks for 3

# Straight and typographic quotes and apostrophes match each other (QTE-05).
_QUOTE_MAP = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "‚": "'",
        "‛": "'",
        "′": "'",
        "`": "'",
        "“": '"',
        "”": '"',
        "„": '"',
        "‟": '"',
        "″": '"',
    }
)
_DIGIT_OR_PERCENT = re.compile(r"[\d%٪]")
_LIST_NUMBER = re.compile(r"\d{1,2}[.)]\s+")
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)|(?=\n)")
_TRIM = " \t\n\"'“”‘’…."


# --- the structured reply --------------------------------------------------------------------


class DraftPoint(BaseModel):
    """One thing a summary says, with the sample reviews that say it (CMP-11)."""

    point: str
    sample_ids: list[int]


class DraftTheme(BaseModel):
    theme_id: str
    points: list[DraftPoint] = Field(default_factory=list)  # before summary, so it leads
    summary: str


class DraftQuote(BaseModel):
    id: str
    excerpt: str


class DraftAction(BaseModel):
    solves: str = ""  # the point it addresses, copied from that theme's points
    title: str
    rationale: str
    theme_id: str


class NoteDraft(BaseModel):
    themes: list[DraftTheme] = Field(min_length=3, max_length=3)
    quotes: list[DraftQuote] = Field(min_length=3, max_length=3)
    actions: list[DraftAction] = Field(min_length=3, max_length=3)


# --- verbatim matching -----------------------------------------------------------------------


def _normalize(text: str) -> tuple[str, list[int]]:
    """Normalized text plus, for each of its characters, the index in `text`."""
    out: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text):
        ch = ch.translate(_QUOTE_MAP)
        if ch.isspace():
            if not out or out[-1] == " ":
                continue
            ch = " "
        out.append(ch)
        index.append(i)
    return "".join(out), index


def find_span(text: str, excerpt: str) -> tuple[int, int] | None:
    """Where `excerpt` sits in `text` (both NFC), on word boundaries, or None (QTE-03..05).

    Only whitespace, quote-character and surrounding quote-mark or ellipsis differences
    are forgiven. Spelling, case, punctuation inside and word order must match exactly.
    """
    text = unicodedata.normalize("NFC", text)
    excerpt = unicodedata.normalize("NFC", excerpt)
    norm_text, index = _normalize(text)
    for candidate in dict.fromkeys((excerpt.strip(), excerpt.strip(_TRIM))):
        needle, _ = _normalize(candidate)
        needle = needle.strip()
        if not needle:
            continue
        start = norm_text.find(needle)
        while start != -1:
            begin, end = index[start], index[start + len(needle) - 1] + 1
            before_ok = begin == 0 or not text[begin - 1].isalnum() or not text[begin].isalnum()
            after_ok = end == len(text) or not text[end].isalnum() or not text[end - 1].isalnum()
            if before_ok and after_ok:
                return begin, end
            start = norm_text.find(needle, start + 1)
    return None


# --- model-text checks -----------------------------------------------------------------------


def finish_sentence(text: str, start: int, end: int) -> tuple[int, int]:
    """Drop a leading list number and run on to the sentence's end if it fits (QTE-17).

    Only the ends of the span move, so the quote is still an exact copy of the review.
    """
    if number := _LIST_NUMBER.match(text, start, end):
        start = number.end()
    if _SENTENCE_END.search(text[end - 1 : end + 1]):
        return start, end
    stop = _SENTENCE_END.search(text, end)
    longer = text[start : stop.end() if stop else len(text)].rstrip()
    if word_count(longer) > EXCERPT_WORDS[1] or REDACTED in longer:
        return start, end
    return start, start + len(longer)


def model_text_errors(field: str, text: str) -> list[str]:
    errors = []
    if not text.strip():
        return [f"{field} is empty."]
    if _DIGIT_OR_PERCENT.search(text):
        errors.append(
            f"{field} contains a digit or %. Write numbers as words like 'most' or 'many'; "
            "the page prints every figure from data (CMP-03)."
        )
    if latin_share(text) < 0.9 or hinglish_words(text) >= 2:
        errors.append(f"{field} must be in plain English (CMP-07).")
    if name_hits(text):
        errors.append(f"{field} seems to contain a person's name; remove it (PII-19).")
    kinds = sorted({h.kind for h in lint(text)})
    if kinds:
        errors.append(f"{field} contains {', '.join(kinds)}; remove it.")
    return errors


# --- the whole draft -------------------------------------------------------------------------


@dataclass(frozen=True)
class DraftCheck:
    errors: list[str]
    note: Note | None


def _unsupported(draft: NoteDraft, cset: CandidateSet) -> list[str]:
    """Every point behind a summary needs several reviews, not one odd case (CMP-11)."""
    errors = []
    for theme in draft.themes:
        size = len(cset.samples.get(theme.theme_id, []))
        need = min(MIN_SUPPORT, size)
        if not need:
            continue
        if not theme.points:
            errors.append(f"theme {theme.theme_id}: list the points behind the summary (CMP-11).")
        for i, point in enumerate(theme.points, 1):
            cited = {n for n in point.sample_ids if 1 <= n <= size}
            if len(cited) < need:
                errors.append(
                    f"theme {theme.theme_id}, point {i}: only {len(cited)} sample review(s) "
                    f"support it and {need} are needed. Drop it from the points, the summary "
                    "and the actions, and use something more common (CMP-11)."
                )
    return errors


def _ungrounded_actions(draft: NoteDraft, cset: CandidateSet) -> list[str]:
    """Each action must answer a point its theme lists, so it can't chase an odd case."""
    points = {t.theme_id: {p.point.strip().lower() for p in t.points} for t in draft.themes}
    return [
        f"action {i}: 'solves' must be copied exactly from one of the points of theme "
        f"{action.theme_id}, and the title and rationale must be about that point (CMP-11)."
        for i, action in enumerate(draft.actions, 1)
        if cset.samples.get(action.theme_id)
        and action.solves.strip().lower() not in points.get(action.theme_id, set())
    ]


def check_draft(
    draft: NoteDraft, ranking: Ranking, cset: CandidateSet, generated: date
) -> DraftCheck:
    errors: list[str] = []
    top_ids = [s.theme_id for s in ranking.top]
    top_set = set(top_ids)

    # Themes: exactly the top 3, once each (CMP-04).
    ids = [t.theme_id for t in draft.themes]
    if sorted(ids) != sorted(top_ids):
        errors.append(
            f"themes must be exactly the top themes {', '.join(top_ids)}, once each; "
            f"got {', '.join(ids)}."
        )
    summaries = {t.theme_id: t.summary for t in draft.themes}
    errors += _unsupported(draft, cset) + _ungrounded_actions(draft, cset)
    for i, theme in enumerate(draft.themes, 1):
        field = f"themes[{i}] ({theme.theme_id}) summary"
        errors += model_text_errors(field, theme.summary)
        n = word_count(theme.summary)
        if n > SUMMARY_WORDS:
            errors.append(f"{field} has {n} words; the limit is {SUMMARY_WORDS} (CMP-10).")

    # Actions: tied to a top theme, distinct titles, within budget (CMP-04, CMP-05, CMP-10).
    actions: list[ActionLine] = []
    titles: set[str] = set()
    for i, action in enumerate(draft.actions, 1):
        field = f"actions[{i}]"
        if action.theme_id not in top_set:
            errors.append(f"{field} theme_id '{action.theme_id}' isn't one of the top themes.")
        key = " ".join(action.title.casefold().split())
        if key in titles:
            errors.append(f"{field} repeats another action's title (CMP-05).")
        titles.add(key)
        errors += model_text_errors(f"{field} title", action.title)
        errors += model_text_errors(f"{field} rationale", action.rationale)
        n = word_count(action.title) + word_count(action.rationale)
        if n > ACTION_WORDS:
            errors.append(
                f"{field} title and rationale have {n} words together; the limit is "
                f"{ACTION_WORDS} (CMP-10)."
            )
        actions.append(ActionLine(action.title, action.rationale, action.theme_id))

    # Quotes: known, distinct, verbatim, sized, no placeholder (QTE-03..07, QTE-14, QTE-16).
    by_id = cset.by_id()
    quotes: list[QuoteLine] = []
    seen: set[str] = set()
    for i, quote in enumerate(draft.quotes, 1):
        field = f"quotes[{i}] ({quote.id})"
        candidate = by_id.get(quote.id)
        if candidate is None:
            errors.append(f"{field}: '{quote.id}' isn't a candidate id (QTE-07).")
            continue
        if candidate.review_key in seen:
            errors.append(f"{field} quotes the same review as another quote (QTE-06).")
            continue
        seen.add(candidate.review_key)
        text = unicodedata.normalize("NFC", candidate.text)
        span = find_span(text, quote.excerpt)
        if span is None:
            errors.append(
                f"{field}: the excerpt isn't an exact copy of consecutive whole words from "
                f"candidate {quote.id}. Copy them character for character, keeping spelling "
                "and punctuation (QTE-03, QTE-04)."
            )
            continue
        span = finish_sentence(text, *span)
        line = QuoteLine(
            candidate.review_key,
            candidate.theme_id,
            candidate.rating,
            candidate.review_date,
            text,
            *span,
        )
        n = word_count(line.span)
        if not EXCERPT_WORDS[0] <= n <= EXCERPT_WORDS[1]:
            errors.append(
                f"{field}: the excerpt has {n} words; use {EXCERPT_WORDS[0]} to "
                f"{EXCERPT_WORDS[1]} (QTE-15)."
            )
        if REDACTED in line.span:
            errors.append(f"{field}: the excerpt includes {REDACTED}; pick other words (QTE-16).")
        quotes.append(line)

    for a in range(len(quotes)):
        for b in range(a + 1, len(quotes)):
            if similar(shingles(quotes[a].span), shingles(quotes[b].span)):
                errors.append("Two quotes are near-duplicates; pick a different review (QTE-06).")
    accusations = sum(1 for q in quotes if ACCUSATION.search(q.span))
    if accusations > MAX_ACCUSATIONS:
        errors.append(
            f"{accusations} quotes accuse the company of fraud, scams or theft; at most "
            f"{MAX_ACCUSATIONS} is allowed (QTE-14)."
        )

    if errors or len(quotes) != 3:
        return DraftCheck(errors or ["Exactly 3 valid quotes are needed."], None)
    return DraftCheck([], Note(ranking, summaries, quotes, actions, generated))


def check_rendered(markdown: str, html: str) -> tuple[list[str], int]:
    """(errors, word count) for the rendered page: length (CMP-01) and PII lint."""
    errors = []
    words = body_word_count(markdown)
    if words > MAX_WORDS:
        errors.append(
            f"The note is {words} words; the limit is {MAX_WORDS}. Cut at least "
            f"{words - MAX_WORDS} words: shorten summaries and rationales or pick shorter "
            "excerpts (CMP-01)."
        )
    for label, text in (("note", markdown), ("HTML page", html)):
        kinds = sorted({h.kind for h in lint(text)})
        if kinds:
            errors.append(f"The rendered {label} contains {', '.join(kinds)}.")
    return errors, words
