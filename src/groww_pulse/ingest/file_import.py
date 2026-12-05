"""Import a public Play Store export from data/imports/play/ (architecture §5.2).

Reads CSV, JSON and JSON Lines files, and provides the field parsers the pipeline uses:
ratings, dates, text normalization, language tagging and review keys. Comment lines at
the top of a CSV (starting with `#`) are skipped, which is how synthetic fixtures carry
their `# SYNTHETIC` marker.
"""

from __future__ import annotations

import codecs
import csv
import hashlib
import html
import io
import json
import logging
import re
import unicodedata
from collections.abc import Iterator
from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import Any, Literal

from groww_pulse.config import ColumnMapping
from groww_pulse.ingest.base import IngestError
from groww_pulse.store.models import Language, RawReview

log = logging.getLogger(__name__)

SUPPORTED_SUFFIXES = (".csv", ".json", ".jsonl")
MAX_TEXT_LENGTH = 5000  # edge case ING-14


class FileImportAdapter:
    """Reads every supported file in the imports folder, in name order."""

    store: Literal["play"] = "play"
    columns: ColumnMapping | None = None  # use [ingest.columns]

    def __init__(self, imports_dir: Path) -> None:
        self.imports_dir = imports_dir

    def files(self) -> list[Path]:
        if not self.imports_dir.is_dir():
            raise IngestError(
                f"Import folder {self.imports_dir} doesn't exist. Put this week's Play Store "
                "export there (CSV, JSON or JSONL)."
            )
        found = sorted(
            p for p in self.imports_dir.iterdir() if p.suffix.lower() in SUPPORTED_SUFFIXES
        )
        if not found:
            raise IngestError(
                f"No .csv, .json or .jsonl files in {self.imports_dir}. "
                "Put this week's Play Store export there."
            )
        return found

    def fetch(self, since: date, until: date) -> Iterator[RawReview]:
        for path in self.files():
            yield from read_file(path)


# --- reading files -------------------------------------------------------------------------


def decode(data: bytes, name: str) -> str:
    """Decode export bytes: BOM-marked UTF-16/UTF-8, then UTF-8, then Windows-1252."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16")
    if data.startswith(codecs.BOM_UTF8):
        data = data[len(codecs.BOM_UTF8) :]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        text = data.decode("cp1252")
    except UnicodeDecodeError as exc:
        line = data[: exc.start].count(b"\n") + 1
        raise IngestError(
            f"{name}: can't decode the file at line {line} (tried UTF-8 and Windows-1252)"
        ) from None
    log.warning("%s isn't valid UTF-8; decoded it as Windows-1252", name)
    return text


def read_file(path: Path) -> Iterator[RawReview]:
    text = decode(path.read_bytes(), path.name)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        yield from _read_csv(text, path.name)
    elif suffix == ".jsonl":
        yield from _read_jsonl(text, path.name)
    else:
        yield from _read_json(text, path.name)


def _read_csv(text: str, name: str) -> Iterator[RawReview]:
    skipped_lines = 0
    while text.startswith("#"):
        newline = text.find("\n")
        text = "" if newline == -1 else text[newline + 1 :]
        skipped_lines += 1
    reader = csv.DictReader(io.StringIO(text, newline=""))
    try:
        for record in reader:
            record.pop(None, None)  # values beyond the header row
            # line_num counts physical lines read so far, header included, so this is
            # the record's last line number in the file.
            yield RawReview(source_file=name, row=reader.line_num + skipped_lines, fields=record)
    except csv.Error as exc:
        raise IngestError(f"{name}: malformed CSV near line {reader.line_num}: {exc}") from None


def _read_json(text: str, name: str) -> Iterator[RawReview]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IngestError(f"{name}: invalid JSON at line {exc.lineno}") from None
    if isinstance(data, dict) and isinstance(data.get("reviews"), list):
        data = data["reviews"]
    if not isinstance(data, list):
        raise IngestError(f"{name}: expected a list of reviews or {{'reviews': [...]}}")
    for index, item in enumerate(data, start=1):
        yield _record(item, name, index)


def _read_jsonl(text: str, name: str) -> Iterator[RawReview]:
    for index, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            raise IngestError(f"{name}: invalid JSON on line {index}") from None
        yield _record(item, name, index)


def _record(item: Any, name: str, row: int) -> RawReview:
    if not isinstance(item, dict):
        raise IngestError(f"{name}: record {row} isn't an object")
    return RawReview(source_file=name, row=row, fields=item)


# --- field parsers -------------------------------------------------------------------------

_RATING = re.compile(r"^\s*([1-5])(?:\.0+)?\s*(?:stars?|★)?\s*$", re.IGNORECASE)
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_DIRECTIVES = ("%H", "%I", "%M", "%S", "%p", "%z", "%X", "%c")
_INVISIBLE = dict.fromkeys(map(ord, "​⁠﻿"))  # ZWSP, word joiner, BOM
_SPACES = re.compile(r"[   ]")  # non-breaking spaces


def parse_rating(value: str | None) -> int | None:
    """Whole stars 1-5. Accepts "5", "5.0" and "5 stars"; anything else is None (ING-07)."""
    if value is None:
        return None
    match = _RATING.match(value)
    return int(match.group(1)) if match else None


def parse_date(
    value: str | None, date_format: str | None, source_tz: tzinfo, local_tz: tzinfo
) -> date | None:
    """Parse a review date into a calendar date in the local (IST) time zone.

    Without a configured format only ISO 8601 is accepted, so ambiguous dates like
    03/04/2026 are rejected rather than guessed (ING-08). Timestamps are converted to the
    local zone before the date is taken; ones without an offset are read in `source_tz`
    (ING-09). Date-only values are used as they are.
    """
    if value is None or not value.strip():
        return None
    value = value.strip()
    try:
        if date_format:
            parsed = datetime.strptime(value, date_format)
            if not any(d in date_format for d in _TIME_DIRECTIVES):
                return parsed.date()
        elif _ISO_DATE.match(value):
            return date.fromisoformat(value)
        else:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=source_tz)
    return parsed.astimezone(local_tz).date()


def normalize_text(value: str | None) -> str:
    """Unescape HTML entities once, normalize to NFC, drop invisible characters (ING-19/20)."""
    if not value:
        return ""
    text = html.unescape(value)
    text = unicodedata.normalize("NFC", text)
    text = text.translate(_INVISIBLE)
    text = _SPACES.sub(" ", text)
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


# fmt: off
_HINGLISH_MARKERS = frozenset((
    "hai", "hain", "nahi", "nhi", "nahin", "kya", "kyu", "kyun", "kyon", "bahut", "bohot",
    "accha", "acha", "achha", "paisa", "paise", "mera", "meri", "mere", "raha", "rahi", "rahe",
    "karo", "kar", "kuch", "yaar", "bhai", "hota", "hoti", "tha", "thi", "aur", "lekin", "abhi",
    "kab", "kaise",
))
# fmt: on
_WORDS = re.compile(r"[a-z]+")


def detect_language(text: str) -> Language:
    """A light heuristic: Devanagari -> hi, Hindi words in Latin script -> hinglish."""
    devanagari = sum(1 for ch in text if "ऀ" <= ch <= "ॿ")
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    if devanagari == 0 and latin == 0:
        return "unknown"  # emoji-only or symbols (ING-13)
    if devanagari > latin:
        return "hi"
    words = _WORDS.findall(text.casefold())
    markers = sum(1 for w in words if w in _HINGLISH_MARKERS)
    if markers >= 2 or (markers == 1 and len(words) <= 4):
        return "hinglish"
    return "en"


def _sha256(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def review_key(store: str, source_id: str, salt: str) -> str:
    """Salted hash of the store's review id. The raw id is never stored."""
    return _sha256(store, "id", source_id, salt)


def fingerprint_key(store: str, review_date: date, rating: int, text: str, salt: str) -> str:
    """Key for exports without review ids: date, rating and normalized text (ING-16)."""
    normalized = " ".join(text.casefold().split())
    return _sha256(store, "fp", review_date.isoformat(), str(rating), normalized, salt)


def text_hash(title: str | None, text: str) -> str:
    """Hash of the stored (scrubbed) title and text; a change means reclassify (G1)."""
    return _sha256(title or "", text)
