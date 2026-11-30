"""Ingestion edge cases (Docs/edge-cases.md §1-§2). All rows are synthetic."""

import json
import logging
from datetime import date
from zoneinfo import ZoneInfo

import pytest

from groww_pulse.ingest.base import IngestError
from groww_pulse.ingest.file_import import detect_language, parse_date, parse_rating
from groww_pulse.ingest.pipeline import run_ingest
from groww_pulse.privacy.scrub import REDACTED, lint
from tests.conftest import (
    FIXTURE,
    FIXTURE_COLUMNS,
    SALT,
    TODAY,
    make_settings,
    reviews,
    row,
    write_csv,
)

UTC = ZoneInfo("UTC")
IST = ZoneInfo("Asia/Kolkata")


def ingest(tmp_path, db, rows, *, name="export.csv", columns=None, **ingest_settings):
    write_csv(tmp_path / "imports" / name, rows)
    settings = make_settings(tmp_path, columns, **ingest_settings)
    return run_ingest(db, settings, SALT, today=TODAY)


# --- files and columns ---------------------------------------------------------------------


def test_ING_01_missing_import_folder(tmp_path, db):
    with pytest.raises(IngestError, match="doesn't exist"):
        run_ingest(db, make_settings(tmp_path), SALT, today=TODAY)


def test_ING_01_empty_import_folder(tmp_path, db):
    (tmp_path / "imports").mkdir()
    with pytest.raises(IngestError, match="No .csv"):
        run_ingest(db, make_settings(tmp_path), SALT, today=TODAY)


def test_ING_02_no_rows_in_window(tmp_path, db):
    with pytest.raises(IngestError, match="0 reviews in the window"):
        ingest(tmp_path, db, [row(date="2025-01-01")])
    assert reviews(db) == []


def test_ING_03_missing_required_column(tmp_path, db):
    rows = [{k: v for k, v in row().items() if k != "rating"}]
    with pytest.raises(IngestError, match="missing required column 'rating'"):
        ingest(tmp_path, db, rows)


def test_ING_04_optional_columns_missing(tmp_path, db):
    rows = [{"rating": "4", "text": "Works well", "date": "2026-11-20"}]
    ingest(tmp_path, db, rows)
    (stored,) = reviews(db)
    assert stored["title"] is None and stored["app_version"] is None


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "cp1252"])
def test_ING_05_encodings(tmp_path, db, encoding):
    text = "Café-style simple app, très bien"
    write_csv(tmp_path / "imports" / "export.csv", [row(text=text)], encoding=encoding)
    run_ingest(db, make_settings(tmp_path), SALT, today=TODAY)
    assert reviews(db)[0]["text"] == text


def test_ING_05_undecodable_file_names_the_line(tmp_path, db):
    path = tmp_path / "imports" / "export.csv"
    path.parent.mkdir()
    path.write_bytes(b"rating,text,date\n4,ok,2026-11-20\n4,bad \x81\x8d byte,2026-11-20\n")
    with pytest.raises(IngestError, match="line 3"):
        run_ingest(db, make_settings(tmp_path), SALT, today=TODAY)


def test_ING_06_commas_quotes_and_newlines_in_text(tmp_path, db):
    text = 'Charges, fees and "hidden" costs\nare confusing'
    ingest(tmp_path, db, [row(text=text)])
    assert reviews(db)[0]["text"] == text


def test_json_and_jsonl_imports(tmp_path, db):
    imports = tmp_path / "imports"
    imports.mkdir()
    (imports / "a.json").write_text(json.dumps({"reviews": [row(review_id="j1")]}), "utf-8")
    (imports / "b.jsonl").write_text(json.dumps(row(review_id="j2")) + "\n", "utf-8")
    stats = run_ingest(db, make_settings(tmp_path), SALT, today=TODAY)
    assert stats.inserted == 2


def test_ING_21_wrong_app_id_fails(tmp_path, db):
    rows = [row(app_id="com.other.app")]
    with pytest.raises(IngestError, match="isn't com.nextbillion.groww"):
        ingest(tmp_path, db, rows, columns={"app_id": "app_id"})


# --- field parsing -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("5", 5),
        ("5.0", 5),
        ("5 stars", 5),
        ("1 Star", 1),
        ("0", None),
        ("6", None),
        ("4.5", None),
        ("", None),
        (None, None),
        ("five", None),
    ],
)
def test_ING_07_ratings(value, expected):
    assert parse_rating(value) == expected


def test_ING_07_bad_ratings_are_skipped_and_counted(tmp_path, db):
    stats = ingest(tmp_path, db, [row(), row(review_id="r2", rating="4.5")])
    assert stats.skipped["bad_rating"] == 1 and stats.inserted == 1


def test_ING_08_ambiguous_date_needs_a_format():
    assert parse_date("03/04/2026", None, UTC, IST) is None
    assert parse_date("03/04/2026", "%d/%m/%Y", UTC, IST) == date(2026, 4, 3)


def test_ING_09_utc_timestamp_converted_to_ist():
    # Sunday 20:00 UTC is Monday 01:30 IST.
    assert parse_date("2026-11-29T20:00:00Z", None, UTC, IST) == date(2026, 11, 30)
    assert parse_date("2026-11-29 20:00:00", None, UTC, IST) == date(2026, 11, 30)
    assert parse_date("2026-11-29", None, UTC, IST) == date(2026, 11, 29)


def test_ING_10_future_dates_are_skipped(tmp_path, db):
    stats = ingest(tmp_path, db, [row(), row(review_id="r2", date="2026-12-05")])
    assert stats.skipped["future_date"] == 1


def test_ING_11_old_reviews_are_ignored(tmp_path, db):
    stats = ingest(tmp_path, db, [row(), row(review_id="r2", date="2026-08-01")])
    assert stats.skipped["outside_window"] == 1
    assert len(reviews(db)) == 1


def test_ING_12_empty_text_is_skipped(tmp_path, db):
    stats = ingest(tmp_path, db, [row(), row(review_id="r2", text="   ")])
    assert stats.skipped["empty_text"] == 1


def test_ING_13_emoji_only_is_stored_as_unknown_language(tmp_path, db):
    ingest(tmp_path, db, [row(text="👍👍👍")])
    assert reviews(db)[0]["language"] == "unknown"


def test_ING_14_very_long_text_is_skipped_not_truncated(tmp_path, db):
    stats = ingest(tmp_path, db, [row(), row(review_id="r2", text="a" * 5001)])
    assert stats.skipped["too_long"] == 1


def test_ING_19_html_entities_unescaped_once(tmp_path, db):
    ingest(tmp_path, db, [row(text="Fast &amp; simple, &amp;amp; done")])
    assert reviews(db)[0]["text"] == "Fast & simple, &amp; done"


def test_ING_20_unicode_normalized(tmp_path, db):
    ingest(tmp_path, db, [row(text="Café​ app rocks")])
    assert reviews(db)[0]["text"] == "Café app rocks"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Great app for SIPs", "en"),
        ("Paisa withdraw nahi ho raha hai", "hinglish"),
        ("ऐप बहुत अच्छा है", "hi"),
        ("👍👍", "unknown"),
    ],
)
def test_language_tagging(text, expected):
    assert detect_language(text) == expected


# --- keys, duplicates and edits ------------------------------------------------------------


def test_ING_15_duplicate_across_files_stored_once(tmp_path, db):
    write_csv(tmp_path / "imports" / "a.csv", [row()])
    write_csv(tmp_path / "imports" / "b.csv", [row()])
    stats = run_ingest(db, make_settings(tmp_path), SALT, today=TODAY)
    assert stats.inserted == 1 and stats.unchanged == 1
    assert len(reviews(db)) == 1


def test_ING_16_missing_review_id_uses_fingerprint(tmp_path, db):
    ingest(tmp_path, db, [row(review_id=""), row(review_id="", text="Another review")])
    assert len({r["review_key"] for r in reviews(db)}) == 2


def test_review_key_is_salted_hash_not_store_id(tmp_path, db):
    ingest(tmp_path, db, [row(review_id="gp:AOqpTOE-example")])
    key = reviews(db)[0]["review_key"]
    assert len(key) == 64 and "AOqpTOE" not in key


def test_ING_17_edit_updates_in_place_and_invalidates_assignment(tmp_path, db):
    ingest(tmp_path, db, [row()])
    key = reviews(db)[0]["review_key"]
    db.execute(
        "INSERT INTO assignments (review_key, taxonomy_ver, theme_id, model, prompt_ver) "
        "VALUES (?, 1, 'money', 'm', 'p')",
        (key,),
    )
    db.commit()
    stats = ingest(tmp_path, db, [row(text="Withdrawals got slow this month", rating="2")])
    assert stats.updated == 1
    assert reviews(db)[0]["review_key"] == key
    assert db.execute("SELECT COUNT(*) FROM assignments").fetchone()[0] == 0


# --- privacy -------------------------------------------------------------------------------


def test_PII_01_identity_columns_never_stored(tmp_path, db):
    rows = [
        row(
            userName="Synthetic Person",
            userImage="https://example.com/a.png",
            replyContent="Developer reply text",
        )
    ]
    ingest(tmp_path, db, rows)
    dump = "\n".join(db.iterdump())
    for value in ("Synthetic Person", "example.com/a.png", "Developer reply text", "r1"):
        assert value not in dump


def test_PII_02_title_is_scrubbed(tmp_path, db):
    ingest(tmp_path, db, [row(title="Call 98765 43210")])
    stored = reviews(db)[0]
    assert stored["title"] == f"Call {REDACTED}" and stored["was_redacted"] == 1


def test_text_is_scrubbed_before_storage(tmp_path, db):
    ingest(tmp_path, db, [row(text="Email me at test.user@example.com please")])
    stored = reviews(db)[0]
    assert stored["text"] == f"Email me at {REDACTED} please"


def test_PII_16_logs_never_contain_review_text(tmp_path, db, caplog):
    caplog.set_level(logging.DEBUG)
    secret = "Unique synthetic sentence about withdrawals"
    ingest(tmp_path, db, [row(text=secret), row(review_id="r2", rating="9", text=secret + " 2")])
    assert caplog.records
    assert "synthetic sentence" not in caplog.text


# --- the synthetic fixture end to end ------------------------------------------------------


def _ingest_fixture(tmp_path, db):
    imports = tmp_path / "imports"
    imports.mkdir(exist_ok=True)
    (imports / FIXTURE.name).write_bytes(FIXTURE.read_bytes())
    settings = make_settings(tmp_path, FIXTURE_COLUMNS)
    return run_ingest(db, settings, SALT, today=TODAY)


def test_fixture_ingests_with_expected_skips(tmp_path, db):
    stats = _ingest_fixture(tmp_path, db)
    assert stats.read == 204
    assert stats.skipped["bad_rating"] == 2
    assert stats.skipped["empty_text"] == 1
    assert stats.kept + sum(stats.skipped.values()) == stats.read
    assert stats.redacted == 11  # ten planted PII texts plus one title (PII-02)


def test_fixture_leaves_no_pii_in_database(tmp_path, db):
    _ingest_fixture(tmp_path, db)
    for stored in reviews(db):
        assert lint(stored["title"]) == [] and lint(stored["text"]) == []
    dump = "\n".join(db.iterdump())
    for planted in ("9876543210", "test.user@example.com", "ABCDE1234F", "Synthetic User"):
        assert planted not in dump


def test_fixture_keeps_safe_numbers(tmp_path, db):
    _ingest_fixture(tmp_path, db)
    texts = {r["text"] for r in reviews(db)}
    assert "Version 5.12.3 broke the charts but orders still work" in texts
    assert "Good for SIPs, I invest Rs 10,000 every month" in texts


def test_ingest_is_idempotent(tmp_path, db):
    first = _ingest_fixture(tmp_path, db)
    keys = [r["review_key"] for r in reviews(db)]
    second = _ingest_fixture(tmp_path, db)
    assert second.inserted == 0 and second.updated == 0
    assert second.unchanged == first.kept
    assert [r["review_key"] for r in reviews(db)] == keys
