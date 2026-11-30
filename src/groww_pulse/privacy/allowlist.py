"""Field allowlist applied at the adapter boundary (architecture §6, layer 1).

Only the mapped columns below are read from a raw row. Everything else in the export,
such as author names, profile images, device details and developer replies, is never
read at all (edge cases PII-01, ING-22).

`review_id` and `app_id` pass through only transiently: the id is hashed into
`review_key` and the app id is checked against the configured package. Neither is stored.
"""

from __future__ import annotations

from groww_pulse.config import ColumnMapping
from groww_pulse.store.models import RawReview

ALLOWED_FIELDS = ("review_id", "rating", "title", "text", "date", "app_version", "app_id")
REQUIRED_FIELDS = ("rating", "text", "date")


def extract(raw: RawReview, columns: ColumnMapping) -> dict[str, str | None]:
    """Return only the allowlisted fields of a raw row, keyed by our field names."""
    allowed: dict[str, str | None] = {}
    for field in ALLOWED_FIELDS:
        column = getattr(columns, field)
        value = raw.fields.get(column) if column else None
        allowed[field] = None if value is None else str(value)
    return allowed


def missing_required_columns(raw: RawReview, columns: ColumnMapping) -> list[tuple[str, str]]:
    """Return (field, column) pairs for required columns absent from a row (edge case ING-03)."""
    return [
        (field, getattr(columns, field))
        for field in REQUIRED_FIELDS
        if getattr(columns, field) not in raw.fields
    ]
