"""The ingest pipeline: adapter -> allowlist -> parse -> scrub -> upsert (architecture §5-§7).

Nothing unscrubbed reaches the database, and logs carry counts, file names and row
numbers only, never review text.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from groww_pulse.config import ColumnMapping, Settings
from groww_pulse.ingest.base import IngestError, SourceAdapter
from groww_pulse.ingest.file_import import (
    MAX_TEXT_LENGTH,
    FileImportAdapter,
    detect_language,
    fingerprint_key,
    normalize_text,
    parse_date,
    parse_rating,
    review_key,
    text_hash,
)
from groww_pulse.privacy.allowlist import extract, missing_required_columns
from groww_pulse.privacy.scrub import scrub
from groww_pulse.store.db import get_meta, set_meta, upsert_review
from groww_pulse.store.models import RawReview, Review

log = logging.getLogger(__name__)

STORE = "play"
MIN_SALT_LENGTH = 16
SALT_META_KEY = "salt_fingerprint"


@dataclass
class IngestStats:
    since: date
    until: date
    files: list[str] = field(default_factory=list)
    read: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    redacted: int = 0
    skipped: Counter[str] = field(default_factory=Counter)

    @property
    def kept(self) -> int:
        return self.inserted + self.updated + self.unchanged


# --- salt guard (architecture §5.3, G3) ----------------------------------------------------


def salt_fingerprint(salt: str) -> str:
    return hashlib.sha256(f"groww-pulse-salt:{salt}".encode()).hexdigest()[:16]


def ensure_salt(conn: sqlite3.Connection, salt: str | None) -> None:
    """Refuse to run without a salt, or with a different salt than the database's (PII-14/15)."""
    if not salt:
        raise IngestError("PULSE_SALT isn't set. Add it to .env (see .env.example).")
    if len(salt) < MIN_SALT_LENGTH:
        raise IngestError(f"PULSE_SALT is too short; use at least {MIN_SALT_LENGTH} characters.")
    fingerprint = salt_fingerprint(salt)
    stored = get_meta(conn, SALT_META_KEY)
    if stored is None:
        with conn:
            set_meta(conn, SALT_META_KEY, fingerprint)
    elif stored != fingerprint:
        raise IngestError(
            "PULSE_SALT doesn't match the salt this database was built with. Restore the "
            "original salt: a new one would give every review a new key and duplicate them all."
        )


# --- pipeline ------------------------------------------------------------------------------

Source = Literal["file", "play_public"]


def make_adapter(settings: Settings, source: Source | None = None) -> SourceAdapter:
    """Build the adapter for `source`, defaulting to `[ingest] source` in settings.toml."""
    source = source or settings.ingest.source
    if source == "play_public":
        from groww_pulse.ingest.play_public import PlayPublicAdapter

        return PlayPublicAdapter(
            settings.app.play_package_id,
            lang=settings.app.locale.split("_")[0],
            country=settings.app.country,
            settings=settings.ingest.play_public,
            local_tz=ZoneInfo(settings.window.timezone),
        )
    return FileImportAdapter(settings.ingest.imports_dir)


def default_window(today: date, corpus_weeks: int) -> tuple[date, date]:
    """The rolling corpus: the `corpus_weeks * 7` days ending today, inclusive."""
    return today - timedelta(days=corpus_weeks * 7 - 1), today


def run_ingest(
    conn: sqlite3.Connection,
    settings: Settings,
    salt: str | None,
    *,
    since: date | None = None,
    until: date | None = None,
    today: date | None = None,
    adapter: SourceAdapter | None = None,
) -> IngestStats:
    ensure_salt(conn, salt)
    assert salt is not None
    local_tz = ZoneInfo(settings.window.timezone)
    source_tz = ZoneInfo(settings.ingest.source_timezone)
    today = today or datetime.now(local_tz).date()
    default_since, default_until = default_window(today, settings.window.corpus_weeks)
    since, until = since or default_since, until or default_until
    if since > until:
        raise IngestError(f"--since {since} is after --until {until}")

    adapter = adapter or make_adapter(settings)
    stats = IngestStats(since=since, until=until)
    ingested_at = datetime.now(UTC)
    # Adapters with their own field names emit ISO 8601 dates; export files use settings.
    columns = adapter.columns or settings.ingest.columns
    date_format = None if adapter.columns else settings.ingest.date_format

    with conn:  # one transaction: a failed run stores nothing
        for raw in adapter.fetch(since, until):
            if raw.source_file not in stats.files:
                missing = missing_required_columns(raw, columns)
                if missing:
                    field_name, column = missing[0]
                    raise IngestError(
                        f"{raw.source_file}: missing required column '{column}' (our "
                        f"'{field_name}'). Map it under [ingest.columns] in settings.toml."
                    )
                stats.files.append(raw.source_file)
            stats.read += 1
            outcome = _build_review(
                raw,
                settings,
                columns,
                date_format,
                salt,
                (since, until, today),
                (source_tz, local_tz),
                ingested_at,
            )
            if isinstance(outcome, str):
                stats.skipped[outcome] += 1
                log.debug("skipped %s row %d: %s", raw.source_file, raw.row, outcome)
                continue
            result = upsert_review(conn, outcome)
            setattr(stats, result, getattr(stats, result) + 1)
            stats.redacted += outcome.was_redacted

        if stats.kept == 0:
            raise IngestError(
                f"0 reviews in the window {since} to {until} "
                f"(read {stats.read}, skipped {sum(stats.skipped.values())})."
            )

    log.info(
        "ingest %s..%s: files=%d read=%d inserted=%d updated=%d unchanged=%d redacted=%d "
        "skipped=%s",
        since,
        until,
        len(stats.files),
        stats.read,
        stats.inserted,
        stats.updated,
        stats.unchanged,
        stats.redacted,
        dict(stats.skipped),
    )
    return stats


def _build_review(
    raw: RawReview,
    settings: Settings,
    columns: ColumnMapping,
    date_format: str | None,
    salt: str,
    window: tuple[date, date, date],
    zones: tuple[tzinfo, tzinfo],
    ingested_at: datetime,
) -> Review | str:
    """Turn one raw row into a scrubbed Review, or return the reason it was skipped."""
    since, until, today = window
    source_tz, local_tz = zones
    fields = extract(raw, columns)

    app_id = (fields["app_id"] or "").strip()
    if app_id and app_id != settings.app.play_package_id:
        raise IngestError(
            f"{raw.source_file} row {raw.row}: app id '{app_id}' isn't "
            f"{settings.app.play_package_id}. Is this the right export?"
        )

    rating = parse_rating(fields["rating"])
    if rating is None:
        return "bad_rating"
    review_date = parse_date(fields["date"], date_format, source_tz, local_tz)
    if review_date is None:
        return "bad_date"
    if review_date > today:
        return "future_date"
    if not since <= review_date <= until:
        return "outside_window"

    text = normalize_text(fields["text"])
    if not text:
        return "empty_text"
    if len(text) > MAX_TEXT_LENGTH:
        return "too_long"
    title = normalize_text(fields["title"]) or None

    source_id = (fields["review_id"] or "").strip()
    key = (
        review_key(STORE, source_id, salt)
        if source_id
        else fingerprint_key(STORE, review_date, rating, text, salt)
    )

    scrubbed_text = scrub(text)
    scrubbed_title = scrub(title)
    final_title = scrubbed_title.text or None
    try:
        return Review(
            review_key=key,
            store=STORE,
            rating=rating,
            title=final_title,
            text=scrubbed_text.text,
            text_hash=text_hash(final_title, scrubbed_text.text),
            review_date=review_date,
            app_version=(fields["app_version"] or "").strip() or None,
            language=detect_language(scrubbed_text.text),
            was_redacted=scrubbed_text.redacted or scrubbed_title.redacted,
            ingested_at=ingested_at,
        )
    except ValidationError as exc:
        # Report field names only: pydantic errors would otherwise echo values (PII-16).
        fields_in_error = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]})
        raise IngestError(
            f"{raw.source_file} row {raw.row}: invalid review ({', '.join(fields_in_error)})"
        ) from None
