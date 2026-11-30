"""Pydantic models for stored data (architecture §7).

`RawReview` is the only model that holds unscrubbed data. It lives in memory only:
it is never written to disk, and its fields are hidden from repr so they can't leak
into logs or tracebacks (edge case PII-16).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Store = Literal["play"]
Language = Literal["en", "hi", "hinglish", "unknown"]
Sentiment = Literal["negative", "neutral", "positive"]
RunStatus = Literal["composed", "validated", "published", "failed"]


class RawReview(BaseModel):
    """One row exactly as read from an export file. In memory only."""

    model_config = ConfigDict(frozen=True)

    source_file: str
    row: int = Field(ge=1)
    fields: dict[str, Any] = Field(repr=False)


class Review(BaseModel):
    """A scrubbed review, ready to store. Title and text are hidden from repr."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    review_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    store: Store = "play"
    rating: int = Field(ge=1, le=5)
    title: str | None = Field(default=None, repr=False)
    text: str = Field(min_length=1, repr=False)
    text_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    review_date: date
    app_version: str | None = None
    language: Language
    was_redacted: bool = False
    ingested_at: datetime


class Theme(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    theme_id: str
    name: str
    description: str
    taxonomy_ver: int = Field(ge=1)
    active: bool = True


class Assignment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    review_key: str
    taxonomy_ver: int = Field(ge=1)
    theme_id: str | None
    sentiment: Sentiment | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    model: str
    prompt_ver: str


class Run(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    iso_week: str = Field(pattern=r"^\d{4}-W\d{2}$")
    status: RunStatus
    doc_id: str | None = None
    doc_url: str | None = None
    draft_id: str | None = None
    manifest: dict[str, Any] = {}
    created_at: datetime
