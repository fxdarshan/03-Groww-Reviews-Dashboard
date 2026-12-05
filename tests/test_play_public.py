"""The public Play Store listing reader (edge cases ING-26 to ING-30, SEC-04).

Never touches the network: a fake client stands in for Play, and every review here is
synthetic.
"""

from __future__ import annotations

import json
import ssl
from datetime import UTC, date, datetime
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from groww_pulse.cli import app
from groww_pulse.config import ConfigError, PlayPublicSettings, Settings, load_settings
from groww_pulse.ingest import play_public
from groww_pulse.ingest.base import IngestError
from groww_pulse.ingest.file_import import FileImportAdapter
from groww_pulse.ingest.pipeline import make_adapter, run_ingest
from groww_pulse.ingest.play_public import (
    PlayPublicAdapter,
    PlayResponseError,
    PlayWebClient,
    parse_page,
    pick_fields,
)
from tests.conftest import SALT, TODAY, make_settings, reviews

IST = ZoneInfo("Asia/Kolkata")
FAKE_NAME = "Synthetic Reviewer Name"
FAKE_AVATAR = "https://example.invalid/avatar.png"
FAKE_REPLY = "Synthetic developer reply"


def epoch(year: int, month: int, day: int, hour: int = 12) -> int:
    return int(datetime(year, month, day, hour, tzinfo=UTC).timestamp())


def item(n: int, stamp: int, *, rating: int = 4, text: str | None = None) -> list:
    """A synthetic review array shaped like the listing response (17 slots)."""
    entry: list = [None] * 17
    entry[0] = f"synthetic-review-{n}"
    entry[1] = [FAKE_NAME, [None, 2, None, [None, None, FAKE_AVATAR]]]
    entry[2] = rating
    entry[4] = f"Synthetic review number {n} about withdrawals" if text is None else text
    entry[5] = [stamp, 0]
    entry[6] = 3
    entry[7] = [None, FAKE_REPLY, [stamp + 60, 0]]
    entry[10] = "5.12.3"
    return entry


def body(items: list, token: str | None) -> str:
    payload = [items, [None, token], None]
    return ")]}'\n\n" + json.dumps([["wrb.fr", "oCPfdb", json.dumps(payload), None]])


def page_of(items: list, token: str | None):
    return parse_page(body(items, token))


class FakeClient:
    """Returns queued pages; an Exception in the queue is raised instead."""

    def __init__(self, *pages):
        self.pages = list(pages)
        self.tokens: list[str | None] = []

    def page(self, token):
        self.tokens.append(token)
        result = self.pages.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def adapter(client, **settings) -> tuple[PlayPublicAdapter, list[float]]:
    sleeps: list[float] = []
    built = PlayPublicAdapter(
        "com.nextbillion.groww",
        "en",
        "in",
        PlayPublicSettings(**settings),
        IST,
        client=client,
        sleep=sleeps.append,
    )
    return built, sleeps


def ingest(tmp_path, db, client, **settings):
    play, sleeps = adapter(client, **settings)
    stats = run_ingest(db, make_settings(tmp_path), SALT, today=TODAY, adapter=play)
    return stats, play, sleeps


# --- parsing and the allowlist -------------------------------------------------------------


def test_ING_30_identity_fields_are_never_read():
    fields = pick_fields(item(1, epoch(2026, 11, 20)))
    assert set(fields) == {"review_id", "rating", "text", "date", "app_version"}
    flat = json.dumps(fields)
    for value in (FAKE_NAME, FAKE_AVATAR, FAKE_REPLY):
        assert value not in flat


def test_dates_are_utc_iso_and_stored_as_ist_dates(tmp_path, db):
    # 20:00 UTC on 29 Nov is 01:30 IST on 30 Nov.
    pages = page_of([item(1, epoch(2026, 11, 29, 20)), item(2, epoch(2026, 8, 1))], None)
    assert pages[0][0]["date"] == "2026-11-29T20:00:00+00:00"
    ingest(tmp_path, db, FakeClient(pages))
    stored = reviews(db)
    assert [r["review_date"] for r in stored] == ["2026-11-30"]
    assert stored[0]["title"] is None


def test_parse_page_reads_the_token_and_an_empty_listing():
    items, token = page_of([item(1, epoch(2026, 11, 20))], "next-page")
    assert len(items) == 1 and token == "next-page"
    assert page_of([], None) == ([], None)
    empty = ")]}'\n\n" + json.dumps([["wrb.fr", "oCPfdb", None, None]])
    assert parse_page(empty) == ([], None)


@pytest.mark.parametrize(
    "text",
    [
        "<html>not the listing</html>",
        ")]}'\n\nnot json",
        ")]}'\n\n" + json.dumps([["wrb.fr", "oCPfdb", json.dumps({"a": 1}), None]]),
        body([["too", "short"]], None),
        body([[None] * 17], None),  # no timestamp
    ],
)
def test_ING_27_unexpected_response_shape(text):
    with pytest.raises(PlayResponseError):
        parse_page(text)


# --- paging ----------------------------------------------------------------------------------


def test_stops_paging_once_the_window_is_covered(tmp_path, db):
    client = FakeClient(
        page_of([item(1, epoch(2026, 11, 28)), item(2, epoch(2026, 11, 20))], "t1"),
        page_of([item(3, epoch(2026, 10, 1)), item(4, epoch(2026, 8, 1))], "t2"),
        AssertionError("fetched a page past the window start"),
    )
    stats, play, sleeps = ingest(tmp_path, db, client, request_delay_seconds=2.0)
    assert client.tokens == [None, "t1"]
    assert sleeps == [2.0]  # one pause, between the two pages
    assert stats.read == 4 and stats.kept == 3 and stats.skipped["outside_window"] == 1
    assert play.report.pages == 2 and play.report.oldest == date(2026, 8, 1)
    assert not play.report.hit_cap and not play.report.reached_end


def test_ING_29_listing_ends_before_the_window_start(tmp_path, db):
    client = FakeClient(page_of([item(1, epoch(2026, 11, 28))], None))
    stats, play, _ = ingest(tmp_path, db, client)
    assert stats.kept == 1 and play.report.reached_end


def test_ING_28_cap_stops_and_reports_the_oldest_date(tmp_path, db, caplog):
    client = FakeClient(
        page_of([item(1, epoch(2026, 11, 28)), item(2, epoch(2026, 11, 27))], "t1"),
        page_of([item(3, epoch(2026, 11, 26)), item(4, epoch(2026, 11, 25))], "t2"),
    )
    stats, play, _ = ingest(tmp_path, db, client, max_reviews=3)
    assert play.report.hit_cap and play.report.oldest == date(2026, 11, 25)
    assert stats.kept == 4  # the page in hand is kept
    assert "max_reviews=3" in caplog.text


def test_ING_26_transient_error_is_retried(tmp_path, db):
    client = FakeClient(
        URLError("connection reset"),
        page_of([item(1, epoch(2026, 11, 28))], None),
    )
    stats, _, sleeps = ingest(tmp_path, db, client)
    assert stats.kept == 1
    assert sleeps == [play_public.RETRY_DELAY_SECONDS]


def test_ING_26_failed_page_stops_the_run_and_stores_nothing(tmp_path, db):
    failure = HTTPError("https://example.invalid", 503, "unavailable", None, None)
    client = FakeClient(
        page_of([item(1, epoch(2026, 11, 28))], "t1"),
        failure,
        failure,
        failure,
    )
    with pytest.raises(IngestError, match=r"page 2 failed after 3 attempts \(HTTP 503\)"):
        ingest(tmp_path, db, client)
    assert reviews(db) == []


def test_ING_27_persistent_bad_response_stops_the_run(tmp_path, db):
    bad = PlayResponseError("review payload isn't a list")
    with pytest.raises(IngestError, match="isn't a list"):
        ingest(tmp_path, db, FakeClient(bad, bad, bad))
    assert reviews(db) == []


def test_ING_27_rate_limit_response_is_an_error(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"... com.google.play.gateway.proto.PlayGatewayError ..."

    monkeypatch.setattr(play_public.urllib.request, "urlopen", lambda *a, **k: Response())
    client = PlayWebClient("com.nextbillion.groww", "en", "in", 200)
    with pytest.raises(PlayResponseError, match="rate-limited"):
        client.page(None)


# --- privacy and security --------------------------------------------------------------------


def test_ING_30_no_identity_data_reaches_the_database(tmp_path, db):
    ingest(tmp_path, db, FakeClient(page_of([item(1, epoch(2026, 11, 28))], None)))
    dump = json.dumps(reviews(db))
    for value in (FAKE_NAME, FAKE_AVATAR, FAKE_REPLY, "synthetic-review-1"):
        assert value not in dump


def test_SEC_04_importing_the_scraper_keeps_tls_verification():
    assert ssl._create_default_https_context is ssl.create_default_context
    client = PlayWebClient("com.nextbillion.groww", "en", "in", 200)
    assert client.tls.verify_mode == ssl.CERT_REQUIRED and client.tls.check_hostname


# --- settings and CLI ------------------------------------------------------------------------


def test_source_defaults_to_file_and_play_public_is_opt_in(tmp_path):
    assert isinstance(make_adapter(Settings()), FileImportAdapter)
    built = make_adapter(Settings(), "play_public")
    assert isinstance(built, PlayPublicAdapter)
    assert isinstance(make_adapter(make_settings(tmp_path, source="play_public")), type(built))


def test_unknown_source_and_tiny_delay_are_rejected(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text('[ingest]\nsource = "scraper"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="source"):
        load_settings(path)
    path.write_text("[ingest.play_public]\nrequest_delay_seconds = 0.1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="request_delay_seconds"):
        load_settings(path)


def test_cli_ingest_with_play_public_source(tmp_path, monkeypatch):
    now = int(datetime.now(UTC).timestamp())
    pages = [page_of([item(1, now - 86_400), item(2, now - 2 * 86_400)], None)]

    class Client(FakeClient):
        def __init__(self, *args):
            super().__init__(*pages)

    monkeypatch.setattr(play_public, "PlayWebClient", Client)
    monkeypatch.setenv("PULSE_SALT", SALT)
    config = tmp_path / "config"
    config.mkdir()
    data = (tmp_path / "data").as_posix()
    (config / "settings.toml").write_text(
        f'[paths]\ndata_dir = "{data}"\ndb_path = "{data}/pulse.db"\n', encoding="utf-8"
    )
    result = CliRunner().invoke(
        app, ["--config-dir", str(config), "ingest", "--source", "play_public"]
    )
    assert result.exit_code == 0, result.output
    assert "Fetched 2 reviews in 1 page(s) from the public Play Store listing" in result.output
    assert "kept 2" in result.output
    assert "Synthetic review" not in result.output  # counts only, never text
