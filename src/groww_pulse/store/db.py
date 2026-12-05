"""SQLite schema, migrations and upserts (architecture §7).

Migrations are numbered SQL scripts tracked with `PRAGMA user_version`. An existing
database is copied to the backups folder before any migration runs (edge case OPS-05).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from groww_pulse.store.models import Review

log = logging.getLogger(__name__)

BUSY_TIMEOUT_SECONDS = 30  # edge case OPS-04

MIGRATIONS: dict[int, str] = {
    1: """
CREATE TABLE reviews (
  review_key   TEXT PRIMARY KEY,
  store        TEXT NOT NULL CHECK (store IN ('play')),
  rating       INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
  title        TEXT,
  text         TEXT NOT NULL,
  text_hash    TEXT NOT NULL,
  review_date  DATE NOT NULL,
  app_version  TEXT,
  language     TEXT,
  was_redacted INTEGER NOT NULL DEFAULT 0,
  ingested_at  TIMESTAMP NOT NULL
);
CREATE INDEX idx_reviews_date ON reviews (review_date);

CREATE TABLE themes (
  theme_id     TEXT NOT NULL,
  name         TEXT NOT NULL,
  description  TEXT NOT NULL,
  taxonomy_ver INTEGER NOT NULL,
  active       INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (theme_id, taxonomy_ver)
);

CREATE TABLE assignments (
  review_key   TEXT NOT NULL REFERENCES reviews (review_key) ON DELETE CASCADE,
  taxonomy_ver INTEGER NOT NULL,
  theme_id     TEXT,
  sentiment    TEXT CHECK (sentiment IN ('negative', 'neutral', 'positive')),
  confidence   REAL,
  model        TEXT NOT NULL,
  prompt_ver   TEXT NOT NULL,
  PRIMARY KEY (review_key, taxonomy_ver)
);

CREATE TABLE runs (
  run_id       TEXT PRIMARY KEY,
  iso_week     TEXT NOT NULL,
  status       TEXT NOT NULL,
  doc_id       TEXT,
  doc_url      TEXT,
  draft_id     TEXT,
  manifest     TEXT NOT NULL,
  created_at   TIMESTAMP NOT NULL
);

CREATE TABLE meta (
  key          TEXT PRIMARY KEY,
  value        TEXT NOT NULL
);

CREATE TABLE jobs (
  job_id       TEXT PRIMARY KEY,
  kind         TEXT NOT NULL,
  taxonomy_ver INTEGER NOT NULL,
  status       TEXT NOT NULL,
  request_map  TEXT NOT NULL,
  created_at   TIMESTAMP NOT NULL
);
""",
    2: """
ALTER TABLE themes ADD COLUMN inclusion_rules TEXT NOT NULL DEFAULT '[]';
CREATE INDEX idx_assignments_ver ON assignments (taxonomy_ver, theme_id);
""",
}

UpsertResult = Literal["inserted", "updated", "unchanged"]


class DatabaseError(Exception):
    """The database can't be opened or migrated."""


def schema_version() -> int:
    return max(MIGRATIONS)


def connect(db_path: Path, backup_dir: Path | None = None) -> sqlite3.Connection:
    """Open (creating if needed) and migrate the database."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        migrate(conn, backup_dir or db_path.parent / "backups")
    except Exception:
        conn.close()
        raise
    return conn


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Open an existing database without creating or migrating it."""
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def migrate(conn: sqlite3.Connection, backup_dir: Path) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    target = schema_version()
    if current > target:
        raise DatabaseError(
            f"database schema v{current} is newer than this code (v{target}); update the code"
        )
    if current == target:
        return
    if current > 0:
        _backup(conn, backup_dir, current)
    for version in range(current + 1, target + 1):
        try:
            conn.executescript(
                f"BEGIN;\n{MIGRATIONS[version]}\nPRAGMA user_version = {version};\nCOMMIT;"
            )
        except sqlite3.Error as exc:
            conn.rollback()
            raise DatabaseError(f"migration to schema v{version} failed: {exc}") from exc
        log.info("database migrated to schema v%d", version)


def _backup(conn: sqlite3.Connection, backup_dir: Path, version: int) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dest_path = backup_dir / f"pulse-v{version}-{stamp}.db"
    dest = sqlite3.connect(dest_path)
    try:
        conn.backup(dest)
    finally:
        dest.close()
    log.info("backed up schema v%d database to %s", version, dest_path.name)
    return dest_path


# --- meta ----------------------------------------------------------------------------------


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


# --- reviews -------------------------------------------------------------------------------

_COMPARED = ("rating", "text_hash", "review_date", "app_version", "language", "was_redacted")


def _row_values(review: Review) -> dict[str, object]:
    return {
        "review_key": review.review_key,
        "store": review.store,
        "rating": review.rating,
        "title": review.title,
        "text": review.text,
        "text_hash": review.text_hash,
        "review_date": review.review_date.isoformat(),
        "app_version": review.app_version,
        "language": review.language,
        "was_redacted": int(review.was_redacted),
        "ingested_at": review.ingested_at.isoformat(),
    }


def upsert_review(conn: sqlite3.Connection, review: Review) -> UpsertResult:
    """Insert or update one review by `review_key`.

    When the text changes (a new `text_hash`), the review's theme assignments are
    deleted so it gets classified again (architecture §5.3, G1).
    """
    values = _row_values(review)
    existing = conn.execute(
        f"SELECT {', '.join(_COMPARED)} FROM reviews WHERE review_key = ?",
        (review.review_key,),
    ).fetchone()
    if existing is None:
        columns = ", ".join(values)
        placeholders = ", ".join(f":{c}" for c in values)
        conn.execute(f"INSERT INTO reviews ({columns}) VALUES ({placeholders})", values)
        return "inserted"
    if all(existing[c] == values[c] for c in _COMPARED):
        return "unchanged"
    if existing["text_hash"] != values["text_hash"]:
        conn.execute("DELETE FROM assignments WHERE review_key = ?", (review.review_key,))
    updates = ", ".join(f"{c} = :{c}" for c in values if c != "review_key")
    conn.execute(f"UPDATE reviews SET {updates} WHERE review_key = :review_key", values)
    return "updated"


def iter_review_texts(conn: sqlite3.Connection) -> Iterator[tuple[str, str | None, str]]:
    """Yield (review_key, title, text) for every stored review."""
    for row in conn.execute("SELECT review_key, title, text FROM reviews ORDER BY review_key"):
        yield row["review_key"], row["title"], row["text"]


def count_reviews(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
