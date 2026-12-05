"""SourceAdapter protocol and ingest errors (architecture §5)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Literal, Protocol

from groww_pulse.config import ColumnMapping
from groww_pulse.store.models import RawReview


class IngestError(Exception):
    """Stops the whole ingest run. Messages never include review text."""


class SourceAdapter(Protocol):
    store: Literal["play"]
    # The adapter's own field names, with ISO 8601 dates. None means the rows come from
    # an export file: use [ingest.columns] and [ingest].date_format from settings.toml.
    columns: ColumnMapping | None

    def fetch(self, since: date, until: date) -> Iterator[RawReview]:
        """Yield raw rows. Adapters may use the window to fetch less; the pipeline
        filters by date again after parsing, so they don't have to."""
        ...
