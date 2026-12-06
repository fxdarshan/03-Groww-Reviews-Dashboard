"""Regex redaction and PII lint (architecture §6, layers 2 and 6).

`scrub()` replaces every match with `[redacted]` before text is stored. `lint()` finds
matches without changing anything; later stages run it on every output. A `Hit` records
only the kind and position of a match, never the matched text, so hits are safe to log.

Rupee amounts are exempt from the digit-based patterns (edge case PII-07), and every
digit pattern refuses to match inside longer alphanumeric strings such as hashes.

`name_hits()` is the personal-name heuristic (G4, PII-05). Regex can't recognise names
reliably, so it errs on the side of flagging: a flagged review is never a quote candidate,
and flagged model-written text fails validation. It isn't used to redact stored text.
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


# --- personal names (G4, PII-05) -------------------------------------------------------------


def _wordset(words: str) -> frozenset[str]:
    return frozenset(words.split())


# Common English, product and finance words. A pair of capitalised words is a likely name
# only when neither word is on this list, so "Mutual Fund", "Customer Support" and "Very
# Good" pass while "Ranjana Priya" doesn't. Measured on real reviews (2026-12-06): without
# the list about 8% of quote candidates would be dropped wrongly.
COMMON_WORDS = _wordset(
    """
    a about above account accounts accurate action actually add added adding after again
    against agent ago all allow almost also always amazing amc amount an and android annual
    another any anyone anything app apps are as ask at auto available average avoid awesome
    back bad balance bank banking basic be beautiful because been before beginner beginners
    being best better big bill bonds bonus book both bought broker brokerage bug bugs but buy
    buying by call can cancel cannot capital card care case cash change changed charge
    charges chart charts chat check clean clear close closed code come comment commission
    company complaint concerns contact control cool correct could credit crash crashes
    customer customers daily data date day days dear debit delay delayed delivery demat
    deposit deposits design detail details developer developers did different direct do
    does doing done dont down drop easy edit education else email equity error even ever
    every everything exactly excellent exchange execution exit experience expiry extra
    facility fail failed fake fantastic fast features fee fees few file filter finally
    financial find fine first fix fixed fo for found free friendly from fund funds future
    futures get getting give given glitch go gold good great groww grow gst guide had hang
    happy has have help helpful helps hidden high highly history hold holding holdings home
    hope how however i ideal if im important improve improvement in increase indian info
    information instant interface international into intraday invest investing investment
    investments investor investors ipo ipos is issue issues it its job just keep kind kindly
    know last late latest learn less let level like limit list little live load loading
    login long lose loss lot love loving low made main make making manage many market
    markets may me mf minimum mobile money month months more most much must mutual my
    need needed never new news next nice no not nothing notification now number of off
    offer ok okay old on once one only open opening option options or order orders other
    our out overall page paid parties password pay payment payments people per perfect
    performance personal platform please plus pnl point policy poor portfolio positions
    pretty price prices pro problem problems process product profit provide provided
    quality quick quickly quite rate rating really reason recent recommend redeem refund
    rejected related reliable report request resolve resolved response return returns
    review right risk safe same save screen screener section secure security see sell
    selling server service services settings share shares should show shows sign simple
    since sip sips slow smooth so software solve some something soon speed star start
    started statement statements still stock stocks stop stuck super support suspected
    switch system take target tax team terrible than thank thanks that the their them then
    there these they thing things third this those though through time times to today too
    top total track trade trader traders trades trading transaction transactions transfer
    try trying two ui update updated updates upi us usd use used useful user users using
    ux value verification very view want was watch watchlist way we web website week weeks
    well were what when where which while why will with withdraw withdrawal withdrawals
    within without wonderful work working works worst worth would wow wrong year years yes
    yet you your zero zerodha upstox angel dhan kite paytm indmoney coin nse bse sebi rbi
    nifty sensex banknifty mcx kyc pan aadhaar aadhar otp google pixel playstore play
    kotak mahindra neo icici hdfc sbi axis escalation desk mode heavy already invested
    natural gas major discount broking trend line feature rich alert alerts moving averages
    average index govt government banks dashboard pathetic misleading electronic enable
    successfully confirmed scheme slider adjusting linking external expecting import
    disadvantage advantage scalper scalping misguiding deleted renting exploration
    alphabetically india
    """
)

_NAME = r"[A-Z][a-z]{2,}"
_HONORIFIC = re.compile(rf"\b(?i:mr|mrs|ms|miss|sir|madam|shri|smt|dr)\.?\s+(?P<name>{_NAME})")
_CUE = re.compile(
    rf"\b(?i:named|name is|called|agent|executive|advisor|manager|rm)\s+(?P<name>{_NAME})"
)
_FROM_TEAM = re.compile(
    rf"\b(?P<name>{_NAME})\s+(?i:from|of|at)\s+(?i:support|customer care|customer support|"
    r"groww|the support team|helpdesk)\b"
)
_SIGN_OFF = re.compile(rf"[-–—~]\s*(?P<name>{_NAME})\s*[.!]?\s*$")
_PAIR = re.compile(rf"\b(?P<a>{_NAME})\s+(?P<b>{_NAME})\b")


def _common(word: str) -> bool:
    return word.lower() in COMMON_WORDS


def name_hits(text: str | None) -> list[Hit]:
    """Spans that look like a person's name. A hit holds only the kind and position."""
    if not text:
        return []
    found: list[Hit] = []
    for regex in (_HONORIFIC, _CUE, _FROM_TEAM, _SIGN_OFF):
        for match in regex.finditer(text):
            if not _common(match.group("name")):
                found.append(Hit("name", *match.span("name")))
    for match in _PAIR.finditer(text):
        if not (_common(match.group("a")) or _common(match.group("b"))):
            found.append(Hit("name", *match.span()))
    return _merge(found)
