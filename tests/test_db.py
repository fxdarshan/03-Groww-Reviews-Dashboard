"""Database schema, migrations, upserts and the salt guard."""

from datetime import UTC, date, datetime

import pytest

from groww_pulse.ingest.base import IngestError
from groww_pulse.ingest.pipeline import SALT_META_KEY, ensure_salt
from groww_pulse.store import db as dbmod
from groww_pulse.store.models import Review
from tests.conftest import SALT


def _review(**overrides) -> Review:
    values = {
        "review_key": "a" * 64,
        "rating": 4,
        "text": "Quick withdrawals",
        "text_hash": "b" * 64,
        "review_date": date(2026, 11, 20),
        "language": "en",
        "ingested_at": datetime(2026, 11, 30, tzinfo=UTC),
    }
    values.update(overrides)
    return Review(**values)


def test_new_database_is_at_latest_schema(db):
    assert db.execute("PRAGMA user_version").fetchone()[0] == dbmod.schema_version()
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"reviews", "themes", "assignments", "runs", "meta", "jobs"} <= tables


def test_reviews_table_has_no_identity_columns(db):
    columns = {r["name"] for r in db.execute("PRAGMA table_info(reviews)")}
    assert not columns & {"author", "user_name", "username", "review_id", "device"}


def test_OPS_05_backup_before_migration(tmp_path, monkeypatch):
    path = tmp_path / "data" / "pulse.db"
    dbmod.connect(path).close()
    current = dbmod.schema_version()
    monkeypatch.setitem(dbmod.MIGRATIONS, current + 1, "CREATE TABLE extra (x INTEGER);")
    conn = dbmod.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == current + 1
    finally:
        conn.close()
    backups = list((tmp_path / "data" / "backups").glob(f"pulse-v{current}-*.db"))
    assert len(backups) == 1


def test_newer_schema_than_code_fails(tmp_path):
    path = tmp_path / "pulse.db"
    conn = dbmod.connect(path)
    conn.execute(f"PRAGMA user_version = {dbmod.schema_version() + 1}")
    conn.close()
    with pytest.raises(dbmod.DatabaseError, match="newer than this code"):
        dbmod.connect(path)


def test_upsert_insert_unchanged_update(db):
    assert dbmod.upsert_review(db, _review()) == "inserted"
    assert dbmod.upsert_review(db, _review()) == "unchanged"
    assert dbmod.upsert_review(db, _review(rating=2)) == "updated"
    assert db.execute("SELECT rating FROM reviews").fetchone()[0] == 2


def _assign(db, key):
    db.execute(
        "INSERT INTO assignments (review_key, taxonomy_ver, theme_id, model, prompt_ver) "
        "VALUES (?, 1, 'money', 'm', 'p')",
        (key,),
    )


def test_ING_17_text_change_invalidates_assignment(db):
    dbmod.upsert_review(db, _review())
    _assign(db, "a" * 64)
    dbmod.upsert_review(db, _review(text="Edited text", text_hash="c" * 64))
    assert db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0] == 0


def test_rating_only_change_keeps_assignment(db):
    dbmod.upsert_review(db, _review())
    _assign(db, "a" * 64)
    dbmod.upsert_review(db, _review(rating=1))
    assert db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0] == 1


def test_PII_14_missing_salt_fails(db):
    with pytest.raises(IngestError, match="PULSE_SALT isn't set"):
        ensure_salt(db, None)
    with pytest.raises(IngestError, match="too short"):
        ensure_salt(db, "short")


def test_PII_15_changed_salt_fails(db):
    ensure_salt(db, SALT)
    assert dbmod.get_meta(db, SALT_META_KEY)
    ensure_salt(db, SALT)  # same salt is fine
    with pytest.raises(IngestError, match="doesn't match"):
        ensure_salt(db, SALT + "-changed")
