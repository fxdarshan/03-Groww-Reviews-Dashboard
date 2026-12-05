"""Read the public, logged-out Play Store review listing (architecture §5.2).

Opt-in: used only when `[ingest] source = "play_public"` or `pulse ingest --source
play_public`. It pages through the newest reviews of one package at a low request rate
and stops once it has covered the window.

Page requests and response parsing use `google-play-scraper`'s page-level helpers, not
its `reviews()` function. That function turns any network error into "no more reviews",
which would quietly shorten a week; here a failed page stops the run (ING-26). The
library also switches off TLS certificate checks for the whole process when imported;
we undo that and send every request with a verifying context (SEC-04).

Only allowlisted fields are picked out of each review (ING-30). Author names, avatars,
thumbs-up counts and developer replies are never read, so they never exist in memory as
part of a `RawReview`.
"""

from __future__ import annotations

import json
import logging
import ssl
import time
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, tzinfo
from typing import Any, Literal, Protocol
from urllib.error import HTTPError, URLError

from groww_pulse.config import ColumnMapping, PlayPublicSettings
from groww_pulse.ingest.base import IngestError
from groww_pulse.store.models import RawReview

_saved_https_context = ssl._create_default_https_context
try:
    from google_play_scraper.constants.google_play import Sort
    from google_play_scraper.constants.regex import Regex
    from google_play_scraper.constants.request import Formats
finally:
    ssl._create_default_https_context = _saved_https_context  # SEC-04

log = logging.getLogger(__name__)

SOURCE_NAME = "play-public"
MAX_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 5.0
REQUEST_TIMEOUT_SECONDS = 30.0

# The adapter's own field names, so [ingest.columns] (meant for export files) doesn't apply.
PLAY_COLUMNS = ColumnMapping(
    rating="rating",
    text="text",
    date="date",
    title=None,  # Play reviews have no title
    app_version="app_version",
    review_id="review_id",
    app_id=None,
)

# Positions inside one review array of the listing response. Only these are ever read.
_REVIEW_ID = 0
_RATING = 2
_TEXT = 4
_TIMESTAMP = 5  # [seconds since epoch, nanos]
_APP_VERSION = 10


class PlayResponseError(Exception):
    """The listing response didn't have the shape we expect (ING-27)."""


Page = tuple[list[dict[str, Any]], str | None]


class PlayClient(Protocol):
    def page(self, token: str | None) -> Page:
        """Return one page of allowlisted review fields and the next-page token."""
        ...


def pick_fields(item: Any) -> dict[str, Any]:
    """Pick the allowlisted fields out of one raw review array (ING-30).

    Dates come back as ISO 8601 in UTC with an explicit offset, so the pipeline's
    `source_timezone` setting doesn't affect them.
    """
    if not isinstance(item, list) or len(item) <= _APP_VERSION:
        raise PlayResponseError("review entry has an unexpected shape")
    stamp = item[_TIMESTAMP]
    if not isinstance(stamp, list) or not stamp or not isinstance(stamp[0], int | float):
        raise PlayResponseError("review entry has no timestamp")
    return {
        "review_id": item[_REVIEW_ID],
        "rating": item[_RATING],
        "text": item[_TEXT],
        "date": datetime.fromtimestamp(stamp[0], UTC).isoformat(),
        "app_version": item[_APP_VERSION],
    }


def parse_page(body: str) -> Page:
    """Parse one listing response into allowlisted review fields and the next token."""
    found = Regex.REVIEWS.findall(body)
    if not found:
        raise PlayResponseError("no review payload in the response")
    try:
        envelope = json.loads(found[0])
        inner = envelope[0][2]
        if inner is None:  # the listing has no (more) reviews
            return [], None
        payload = json.loads(inner)
    except (ValueError, IndexError, TypeError, KeyError) as exc:
        raise PlayResponseError("review payload isn't the expected JSON") from exc
    if not isinstance(payload, list) or not payload:
        raise PlayResponseError("review payload isn't a list")

    items = payload[0] or []
    if not isinstance(items, list):
        raise PlayResponseError("review list has an unexpected shape")
    try:
        token = payload[-2][-1]
    except (IndexError, TypeError, KeyError):
        token = None
    if not isinstance(token, str) or not token:
        token = None
    return [pick_fields(item) for item in items], token


class PlayWebClient:
    """Fetches listing pages over HTTPS with certificate checks on."""

    def __init__(self, package_id: str, lang: str, country: str, page_size: int) -> None:
        self.package_id = package_id
        self.page_size = page_size
        self.url = Formats.Reviews.build(lang=lang, country=country)
        self.tls = ssl.create_default_context()

    def page(self, token: str | None) -> Page:
        body = Formats.Reviews.build_body(
            self.package_id, Sort.NEWEST.value, self.page_size, "null", "null", token
        )
        request = urllib.request.Request(
            self.url,
            data=body,
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(
            request, context=self.tls, timeout=REQUEST_TIMEOUT_SECONDS
        ) as response:
            text = response.read().decode("utf-8")
        if "PlayGatewayError" in text:
            raise PlayResponseError("Play Store rate-limited the request")
        return parse_page(text)


@dataclass
class FetchReport:
    pages: int = 0
    reviews: int = 0
    oldest: date | None = None
    hit_cap: bool = False  # stopped at max_reviews before reaching the window start
    reached_end: bool = False  # the listing ran out before the window start


class PlayPublicAdapter:
    """SourceAdapter over the public review listing, newest first."""

    store: Literal["play"] = "play"
    columns: ColumnMapping | None = PLAY_COLUMNS

    def __init__(
        self,
        package_id: str,
        lang: str,
        country: str,
        settings: PlayPublicSettings,
        local_tz: tzinfo,
        *,
        client: PlayClient | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self.local_tz = local_tz
        self.client = client or PlayWebClient(package_id, lang, country, settings.page_size)
        self.sleep = sleep
        self.report = FetchReport()

    def fetch(self, since: date, until: date) -> Iterator[RawReview]:
        self.report = report = FetchReport()
        token: str | None = None
        while True:
            if report.pages:
                self.sleep(self.settings.request_delay_seconds)
            items, token = self._page(token, report.pages + 1)
            report.pages += 1
            for item in items:
                report.reviews += 1
                yield RawReview(source_file=SOURCE_NAME, row=report.reviews, fields=item)
            if items:
                oldest = self._local_date(items[-1]["date"])
                report.oldest = oldest if report.oldest is None else min(report.oldest, oldest)
            if report.oldest is not None and report.oldest < since:
                break  # newest first, so the window is covered
            if not items or token is None:
                report.reached_end = True  # ING-29
                break
            if report.reviews >= self.settings.max_reviews:
                report.hit_cap = True  # ING-28
                log.warning(
                    "stopped at max_reviews=%d; the oldest review fetched is from %s, "
                    "after the window start %s",
                    self.settings.max_reviews,
                    report.oldest,
                    since,
                )
                break
        log.info(
            "play_public: %d pages, %d reviews, oldest %s",
            report.pages,
            report.reviews,
            report.oldest,
        )

    def _local_date(self, iso: str) -> date:
        return datetime.fromisoformat(iso).astimezone(self.local_tz).date()

    def _page(self, token: str | None, number: int) -> Page:
        """Fetch one page, retrying network errors and rate limits (ING-26, ING-27)."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                return self.client.page(token)
            except (HTTPError, URLError, TimeoutError, ConnectionError, PlayResponseError) as exc:
                reason = _describe(exc)
                if attempt == MAX_ATTEMPTS:
                    raise IngestError(
                        f"Play Store page {number} failed after {MAX_ATTEMPTS} attempts "
                        f"({reason}). Nothing was stored; try again later."
                    ) from None
                log.warning("page %d attempt %d failed (%s); retrying", number, attempt, reason)
                self.sleep(RETRY_DELAY_SECONDS * attempt)
        raise AssertionError("unreachable")


def _describe(exc: Exception) -> str:
    """A short, text-free reason for an error: never echo response bodies."""
    if isinstance(exc, HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, PlayResponseError):
        return str(exc)
    return type(exc).__name__
