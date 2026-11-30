"""Regex redaction and PII lint (architecture §6, layers 2 and 6).

`scrub()` replaces every match with `[redacted]` before text is stored. `lint()` finds
matches without changing anything; later stages run it on every output. A `Hit` records
only the kind and position of a match, never the matched text, so hits are safe to log.

Rupee amounts are exempt from the digit-based patterns (edge case PII-07), and every
digit pattern refuses to match inside longer alphanumeric strings such as hashes.

The personal-name filter (G4) is added here in Phase 3.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

REDACTED = "[redacted]"

# Not alphanumeric on either side, so digit patterns never match inside hashes or ISINs.
_START = r"(?<![A-Za-z0-9])"
_END = r"(?![A-Za-z0-9])"


@dataclass(frozen=True)
class _Pattern:
    kind: str
    regex: re.Pattern[str]
    amount_exempt: bool = False


_PATTERNS: tuple[_Pattern, ...] = (
    _Pattern("url", re.compile(r"\bhttps?://\S+|\bwww\.\S+", re.IGNORECASE)),
    _Pattern("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")),
    _Pattern("upi_id", re.compile(r"\b[A-Za-z0-9._-]{2,}@[A-Za-z]{2,}\b")),
    _Pattern("handle", re.compile(r"(?<![\w.@])@[A-Za-z0-9_]{2,}")),
    _Pattern("pan", re.compile(rf"{_START}[A-Z]{{5}}[0-9]{{4}}[A-Z]{_END}")),
    _Pattern("demat_id", re.compile(rf"{_START}IN\d{{14}}{_END}")),
    _Pattern("masked_number", re.compile(rf"{_START}[Xx*•]{{2,}}[\s-]?\d{{3,6}}{_END}")),
    # Account, folio, order, ticket and similar ids: only the id itself is redacted.
    _Pattern(
        "reference_id",
        re.compile(
            r"\b(?:a/?c|acct|account|folio|client|demat|dp|order|ticket|ref|reference|txn"
            r"|transaction|utr)\s*(?:id|no\.?|number|#)?\s*[:#-]?\s*"
            r"(?P<id>[A-Za-z0-9/-]*\d[A-Za-z0-9/-]{4,})",
            re.IGNORECASE,
        ),
        amount_exempt=True,
    ),
    _Pattern("aadhaar_like", re.compile(rf"{_START}\d{{4}}[ -]\d{{4}}[ -]\d{{4}}{_END}"), True),
    _Pattern(
        "phone",
        re.compile(rf"{_START}(?:(?:\+|00)91[\s-]?|0)?[6-9](?:[\s-]?\d){{9}}{_END}"),
        True,
    ),
    _Pattern("long_digits", re.compile(rf"{_START}\d{{9,18}}{_END}"), True),
)

_AMOUNT = re.compile(
    r"(?:₹|\brs\.?|\binr)\s*\d[\d,]*(?:\.\d+)?"
    r"|\d[\d,]*(?:\.\d+)?\s*(?:rs\b|rupees\b|inr\b|/-)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Hit:
    """One PII match: its kind and position. Never holds the matched text."""

    kind: str
    start: int
    end: int


@dataclass(frozen=True)
class ScrubResult:
    text: str
    hits: tuple[Hit, ...]

    @property
    def redacted(self) -> bool:
        return bool(self.hits)


def lint(text: str | None) -> list[Hit]:
    """Find PII-shaped spans. Overlapping matches are merged into one hit."""
    if not text:
        return []
    amounts = [m.span() for m in _AMOUNT.finditer(text)]
    found: list[Hit] = []
    for pattern in _PATTERNS:
        for match in pattern.regex.finditer(text):
            start, end = match.span("id") if "id" in match.groupdict() else match.span()
            if pattern.amount_exempt and any(a < end and start < b for a, b in amounts):
                continue
            found.append(Hit(pattern.kind, start, end))
    return _merge(found)


def _merge(hits: list[Hit]) -> list[Hit]:
    merged: list[Hit] = []
    for hit in sorted(hits, key=lambda h: (h.start, -h.end)):
        if merged and hit.start < merged[-1].end:
            last = merged[-1]
            merged[-1] = Hit(last.kind, last.start, max(last.end, hit.end))
        else:
            merged.append(hit)
    return merged


def scrub(text: str | None) -> ScrubResult:
    """Replace every PII-shaped span with `[redacted]`."""
    if not text:
        return ScrubResult(text or "", ())
    hits = lint(text)
    if not hits:
        return ScrubResult(text, ())
    parts: list[str] = []
    cursor = 0
    for hit in hits:
        parts.append(text[cursor : hit.start])
        parts.append(REDACTED)
        cursor = hit.end
    parts.append(text[cursor:])
    return ScrubResult("".join(parts), tuple(hits))
