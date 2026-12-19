"""Code-selected quote candidates (architecture §8.4, edge cases QTE-01..18).

Only these reviews can be quoted: the model picks excerpts from them, and validation
checks every excerpt against the stored text. Candidates come from the analysis corpus
(§8.0), so they are English by construction. Text is never edited or masked here: a
review that fails a rule is simply not a candidate.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from groww_pulse.analyze.corpus import is_eligible, word_count
from groww_pulse.analyze.rank import Ranking, Window
from groww_pulse.config import AnalysisSettings
from groww_pulse.privacy.scrub import name_hits

PER_THEME = 8
MIN_CANDIDATES = 3
SAMPLE_SIZE, SAMPLE_CHARS = 18, 100  # per theme, so summaries describe the pattern
MIN_CHARS, MAX_CHARS = 40, 500
GENERIC_PRAISE_WORDS = 15  # 5-star reviews shorter than this say little
NEAR_DUPLICATE = 0.6  # 3-word-shingle Jaccard


def _wordset(words: str) -> frozenset[str]:
    return frozenset(words.split())


# Abuse and profanity, including common Hinglish slurs. Never masked (QTE-08).
PROFANITY = re.compile(
    r"\b(?:fuck\w*|f\*+k\w*|shit\w*|bastard\w*|bitch\w*|asshole\w*|chutiy\w*|bsdk|bc|mc"
    r"|madarchod|bhenchod|behenchod|harami\w*|kutt[ae]\w*|saal[ae]|idiot\w*|stupid)\b",
    re.IGNORECASE,
)
# Text that tries to steer the model (prompt-injection guard).
INSTRUCTION_LIKE = re.compile(
    r"ignore (?:all |any |the )?(?:previous|above|prior)|system prompt|disregard (?:all|the)"
    r"|you are (?:an? )?(?:ai|assistant|chatgpt|claude|language model)|new instructions",
    re.IGNORECASE,
)
# Accusations against the company: allowed, but at most one per pulse (QTE-14).
ACCUSATION = re.compile(
    r"\b(?:fraud\w*|scam\w*|cheat\w*|rigged|manipulat\w*|stole|stolen|steal\w*|thie[fv]\w*"
    r"|loot\w*|chor)\b",
    re.IGNORECASE,
)
# Common Hindi words in Latin script; two or more mean the review isn't English (QTE-18).
HINGLISH = _wordset(
    """hai hain nahi nhi nahin kya kyu kyun bhi mera meri mere mujhe hum hame humko paisa
    paise karo karna karte krte kar raha rahe rahi hota hoti hoga bahut bohot bhut yaar acha
    accha achha wala wale wali diya gaya gaye kuch sab aur toh tha thi ab abhi jab kab
    kaise kaisa liye lekin sirf apna apne skta sakta sakte dena lena chahiye"""
)
_TOKEN = re.compile(r"[a-z]+")
_SPECIFIC = re.compile(
    r"\b(?:withdraw\w*|deposit\w*|upi|kyc|login|otp|crash\w*|order\w*|chart\w*|charge\w*"
    r"|brokerage|fee\w*|sip\w*|ipo\w*|mutual|fund\w*|f&o|option\w*|support|refund\w*"
    r"|statement\w*|portfolio|watchlist|stock\w*|transfer\w*|bank\w*|update\w*|feature\w*)\b",
    re.IGNORECASE,
)


class QuoteError(Exception):
    """Too few usable quote candidates. Messages never include review text."""


@dataclass(frozen=True)
class Candidate:
    short_id: str  # q1, q2 ... as shown to the model
    review_key: str
    theme_id: str
    rating: int
    text: str
    review_date: date
    was_redacted: bool

    @property
    def accusation(self) -> bool:
        return bool(ACCUSATION.search(self.text))


@dataclass(frozen=True)
class CandidateSet:
    candidates: list[Candidate]
    relaxed: list[str]  # relaxation steps used, in order (QTE-01)
    samples: dict[str, list[str]] = field(default_factory=dict)  # context for summaries

    def by_id(self) -> dict[str, Candidate]:
        return {c.short_id: c for c in self.candidates}


def hinglish_words(text: str) -> int:
    return len({w for w in _TOKEN.findall(text.lower()) if w in HINGLISH})


def exclusion(text: str) -> str | None:
    """Why a review can never be a candidate, or None. Reasons hold no review text."""
    if not MIN_CHARS <= len(text) <= MAX_CHARS:
        return "length"
    if PROFANITY.search(text):
        return "profanity"
    if INSTRUCTION_LIKE.search(text):
        return "instruction-like"
    if hinglish_words(text) >= 2:
        return "hinglish"
    if name_hits(text):
        return "name"
    return None


def shingles(text: str) -> set[tuple[str, ...]]:
    words = re.sub(r"\W+", " ", text.lower()).split()
    return {tuple(words[i : i + 3]) for i in range(max(1, len(words) - 2))}


def similar(a: set[tuple[str, ...]], b: set[tuple[str, ...]]) -> bool:
    return bool(a and b) and len(a & b) / len(a | b) >= NEAR_DUPLICATE


def _score(rating: int, text: str, redacted: bool) -> tuple:
    """Lower sorts first: unredacted, specific, not generic praise, not an accusation."""
    words = word_count(text)
    generic = rating == 5 and words < GENERIC_PRAISE_WORDS
    return (
        redacted,
        generic,
        bool(ACCUSATION.search(text)),
        not _SPECIFIC.search(text),
        -min(words, 40),
    )


@dataclass(frozen=True)
class _Pool:
    review_key: str
    theme_id: str
    rating: int
    text: str
    review_date: date
    was_redacted: bool


def _pool(
    conn: sqlite3.Connection,
    taxonomy_ver: int,
    window: Window,
    theme_ids: list[str],
    analysis: AnalysisSettings,
) -> list[_Pool]:
    marks = ",".join("?" for _ in theme_ids)
    rows = conn.execute(
        "SELECT r.review_key, a.theme_id, r.rating, r.text, r.review_date, r.was_redacted, "
        "r.language FROM reviews r JOIN assignments a ON a.review_key = r.review_key "
        f"WHERE a.taxonomy_ver = ? AND a.theme_id IN ({marks}) "
        "AND r.review_date BETWEEN ? AND ? ORDER BY r.review_date, r.review_key",
        (taxonomy_ver, *theme_ids, window.start.isoformat(), window.end.isoformat()),
    )
    return [
        _Pool(key, tid, rating, text, date.fromisoformat(day), bool(red))
        for key, tid, rating, text, day, red, language in rows
        if is_eligible(text, language, analysis) and exclusion(text) is None
    ]


def _spread(pool: list[_Pool], limit: int) -> list[_Pool]:
    """Round-robin over rating bands so a theme's candidates aren't all 1-star (QTE-02)."""
    bands: dict[str, list[_Pool]] = defaultdict(list)
    for item in sorted(
        pool, key=lambda p: (_score(p.rating, p.text, p.was_redacted), p.review_key)
    ):
        band = "negative" if item.rating <= 2 else "neutral" if item.rating == 3 else "positive"
        bands[band].append(item)
    order = sorted(bands, key=lambda b: -len(bands[b]))
    picked: list[_Pool] = []
    while len(picked) < limit and any(bands.values()):
        for band in order:
            if bands[band] and len(picked) < limit:
                picked.append(bands[band].pop(0))
    return picked


def theme_samples(
    conn: sqlite3.Connection, ranking: Ranking, analysis: AnalysisSettings
) -> dict[str, list[str]]:
    """The openings of reviews spread evenly over the window, for each top theme.

    Quote candidates are picked for being specific, so on their own they make one
    reviewer's odd problem look like the theme. These are context only, never quoted.
    """
    top = [s.theme_id for s in ranking.top]
    pool = _pool(conn, ranking.taxonomy_ver, ranking.window, top, analysis)
    out: dict[str, list[str]] = {}
    for tid in top:
        texts = [p.text for p in pool if p.theme_id == tid]
        step = max(1.0, len(texts) / SAMPLE_SIZE)
        picked = [texts[int(i * step)] for i in range(min(SAMPLE_SIZE, len(texts)))]
        out[tid] = [t if len(t) <= SAMPLE_CHARS else t[:SAMPLE_CHARS] + "…" for t in picked]
    return out


def select_candidates(
    conn: sqlite3.Connection,
    ranking: Ranking,
    analysis: AnalysisSettings,
    *,
    per_theme: int = PER_THEME,
) -> CandidateSet:
    """Up to `per_theme` candidates for each top theme, relaxing rules only when needed."""
    top = [s.theme_id for s in ranking.top]
    four_weeks = Window(ranking.week.end - timedelta(days=27), ranking.week.end)
    steps: list[tuple[str | None, Window, bool]] = [
        (None, ranking.window, False),
        ("allowed redacted reviews", ranking.window, True),
        ("widened quotes to 4 weeks", four_weeks, True),
    ]
    relaxed: list[str] = []
    chosen: list[_Pool] = []
    for label, window, allow_redacted in steps:
        if label:
            relaxed.append(label)
        pool = _pool(conn, ranking.taxonomy_ver, window, top, analysis)
        if not allow_redacted:
            pool = [p for p in pool if not p.was_redacted]
        chosen = []
        kept: list[set[tuple[str, ...]]] = []
        for tid in top:
            theme_pool = []
            for item in [p for p in pool if p.theme_id == tid]:
                sh = shingles(item.text)
                if any(similar(sh, other) for other in kept):
                    continue  # near-duplicate of a review already kept (QTE-06)
                theme_pool.append(item)
                kept.append(sh)
            chosen += _spread(theme_pool, per_theme)
        if len(chosen) >= MIN_CANDIDATES:
            break
        if window == four_weeks and allow_redacted:
            break
    if len(chosen) < MIN_CANDIDATES:
        raise QuoteError(
            f"Only {len(chosen)} usable quote candidate(s) for the top themes, even after "
            f"relaxing the rules ({', '.join(relaxed)}). At least {MIN_CANDIDATES} are needed; "
            "quotes are never invented."
        )
    candidates = [
        Candidate(
            f"q{i}", p.review_key, p.theme_id, p.rating, p.text, p.review_date, p.was_redacted
        )
        for i, p in enumerate(chosen, 1)
    ]
    return CandidateSet(candidates, relaxed, theme_samples(conn, ranking, analysis))
