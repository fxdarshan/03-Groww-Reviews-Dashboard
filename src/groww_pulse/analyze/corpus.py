"""The analysis corpus: which stored reviews themes and classification look at (§8.0).

Ingest keeps every public review in the window. Analysis looks only at reviews that
carry enough text to have a topic: by default English reviews with more than 8 words.
Short reviews ("Good app"), emoji-only reviews and Hindi or Hinglish reviews stay in
the database but are left out of discovery, classification and (from Phase 3) ranking.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date

from groww_pulse.config import AnalysisSettings

_HAS_WORD_CHAR = re.compile(r"\w")


@dataclass(frozen=True)
class CorpusReview:
    review_key: str
    rating: int
    text: str
    review_date: date


def word_count(text: str) -> int:
    """Whitespace-separated tokens with at least one letter or digit (emoji don't count)."""
    return sum(1 for token in text.split() if _HAS_WORD_CHAR.search(token))


def latin_share(text: str) -> float:
    """Share of letters that are ASCII Latin. Catches other scripts tagged "en"."""
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    return sum(ch.isascii() for ch in letters) / len(letters)


def is_eligible(text: str, language: str | None, settings: AnalysisSettings) -> bool:
    if language not in settings.languages:
        return False
    if word_count(text) < settings.min_words:
        return False
    return not (language == "en" and latin_share(text) < settings.min_latin_share)


def load_corpus(
    conn: sqlite3.Connection, since: date, until: date, settings: AnalysisSettings
) -> list[CorpusReview]:
    """Eligible reviews dated `since`..`until`, oldest first, in a stable order."""
    rows = conn.execute(
        "SELECT review_key, rating, text, review_date, language FROM reviews "
        "WHERE review_date BETWEEN ? AND ? ORDER BY review_date, review_key",
        (since.isoformat(), until.isoformat()),
    )
    return [
        CorpusReview(key, rating, text, date.fromisoformat(day))
        for key, rating, text, day, language in rows
        if is_eligible(text, language, settings)
    ]


def corpus_counts(
    conn: sqlite3.Connection, since: date, until: date, settings: AnalysisSettings
) -> tuple[int, int]:
    """(reviews in the window, eligible reviews in the window)."""
    total = conn.execute(
        "SELECT COUNT(*) FROM reviews WHERE review_date BETWEEN ? AND ?",
        (since.isoformat(), until.isoformat()),
    ).fetchone()[0]
    return total, len(load_corpus(conn, since, until, settings))
