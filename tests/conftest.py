"""Shared helpers for the ingest tests. All data here is synthetic."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from groww_pulse.config import Settings
from groww_pulse.store.db import connect

SALT = "test-salt-0123456789abcdef"
TODAY = date(2026, 11, 30)
FIXTURE = Path(__file__).parent / "fixtures" / "play_reviews_synthetic.csv"

# Column names used by the synthetic fixture (a Play-Store-style export).
FIXTURE_COLUMNS = {
    "rating": "score",
    "text": "content",
    "date": "at",
    "title": "title",
    "app_version": "appVersion",
    "review_id": "reviewId",
}


def make_settings(tmp_path: Path, columns: dict[str, Any] | None = None, **ingest: Any) -> Settings:
    return Settings.model_validate(
        {
            "ingest": {"imports_dir": tmp_path / "imports", "columns": columns or {}, **ingest},
            "paths": {
                "data_dir": tmp_path / "data",
                "out_dir": tmp_path / "out",
                "db_path": tmp_path / "data" / "pulse.db",
            },
        }
    )


def write_csv(
    path: Path,
    rows: list[dict[str, Any]],
    *,
    header: list[str] | None = None,
    encoding: str = "utf-8",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = header or list(rows[0])
    with path.open("w", encoding=encoding, newline="") as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)
    return path


def row(**fields: Any) -> dict[str, Any]:
    """A valid review row with the default column names; override any field."""
    base = {
        "review_id": "r1",
        "rating": "4",
        "title": "",
        "text": "Withdrawals are quick and simple",
        "date": "2026-11-20",
        "app_version": "5.12.3",
    }
    base.update(fields)
    return base


@pytest.fixture(autouse=True)
def no_real_env_file(monkeypatch):
    """Tests never read the developer's .env, so they behave the same locally and in CI."""
    monkeypatch.setattr("groww_pulse.cli.load_dotenv", lambda *_args, **_kwargs: False)


@pytest.fixture
def db(tmp_path: Path):
    conn = connect(tmp_path / "data" / "pulse.db")
    yield conn
    conn.close()


def reviews(conn) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM reviews ORDER BY review_date, rating")]
