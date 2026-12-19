"""Numbers behind the dashboard: weekly volume, ratings, theme shares and app versions.

Counts and averages only, never review text. A week that isn't fully classified has no
theme shares (shown as a gap), so a half-finished week never looks like a real change.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta

from groww_pulse.analyze.corpus import is_eligible
from groww_pulse.analyze.rank import Window, week_rows
from groww_pulse.analyze.weeks import IsoWeek, last_complete_week, week_of
from groww_pulse.config import Settings
from groww_pulse.store.analysis import ActiveTaxonomy

MIN_VERSION_REVIEWS = 30  # a version with fewer says little
MAX_VERSIONS = 10


class TrendError(Exception):
    """There is nothing to show yet."""


@dataclass(frozen=True)
class WeekPoint:
    week: IsoWeek
    reviews: int
    avg_rating: float | None
    low_share: float | None  # 1-2 stars, of all reviews
    detailed: int  # analysis-corpus reviews
    detailed_avg: float | None
    themes: dict[str, tuple[int, float]] | None  # id -> (count, share); None: unclassified


@dataclass(frozen=True)
class VersionPoint:
    version: str
    reviews: int
    avg_rating: float
    low_share: float


@dataclass(frozen=True)
class Pulse:
    week: str
    doc_url: str


@dataclass(frozen=True)
class Trends:
    weeks: list[WeekPoint]
    theme_names: dict[str, str]
    versions: list[VersionPoint]  # newest first
    no_version: int  # reviews in the window with no app version
    pulses: list[Pulse]  # newest first

    @property
    def unclassified_weeks(self) -> list[str]:
        return [w.week.label for w in self.weeks if w.themes is None and w.detailed]


def _mean(values: list[int]) -> float | None:
    return sum(values) / len(values) if values else None


def _low(values: list[int]) -> float | None:
    return sum(1 for v in values if v <= 2) / len(values) if values else None


def _week(
    conn: sqlite3.Connection, week: IsoWeek, taxonomy: ActiveTaxonomy | None, settings: Settings
) -> WeekPoint:
    rows = conn.execute(
        "SELECT rating, text, language FROM reviews WHERE review_date BETWEEN ? AND ?",
        (week.start.isoformat(), week.end.isoformat()),
    ).fetchall()
    ratings = [r[0] for r in rows]
    detailed = [r[0] for r in rows if is_eligible(r[1], r[2], settings.analysis)]
    themes = None
    if taxonomy is not None and detailed:
        window = Window(week.start, week.end)
        classified, missing = week_rows(conn, taxonomy.version, window, settings.analysis)
        if not missing:
            counts = Counter(r.theme_id for r in classified)
            themes = {t.id: (counts[t.id], counts[t.id] / len(classified)) for t in taxonomy.themes}
    return WeekPoint(
        week, len(ratings), _mean(ratings), _low(ratings), len(detailed), _mean(detailed), themes
    )


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) if part.isdigit() else -1 for part in version.split("."))


def _versions(conn: sqlite3.Connection, since: date, until: date) -> tuple[list[VersionPoint], int]:
    groups: dict[str, list[int]] = {}
    unknown = 0
    for version, rating in conn.execute(
        "SELECT app_version, rating FROM reviews WHERE review_date BETWEEN ? AND ?",
        (since.isoformat(), until.isoformat()),
    ):
        if version:
            groups.setdefault(version, []).append(rating)
        else:
            unknown += 1
    points = [
        VersionPoint(v, len(r), sum(r) / len(r), sum(1 for x in r if x <= 2) / len(r))
        for v, r in groups.items()
        if len(r) >= MIN_VERSION_REVIEWS
    ]
    points.sort(key=lambda p: version_key(p.version), reverse=True)
    return points[:MAX_VERSIONS], unknown


def published_pulses(conn: sqlite3.Connection) -> list[Pulse]:
    """The latest published doc of every week, newest week first."""
    found: dict[str, str] = {}
    for week, url in conn.execute(
        "SELECT iso_week, doc_url FROM runs WHERE status = 'published' "
        "AND doc_url IS NOT NULL ORDER BY created_at"
    ):
        if url.startswith("https://"):
            found[week] = url
    return [Pulse(week, found[week]) for week in sorted(found, reverse=True)]


def load_trends(
    conn: sqlite3.Connection, taxonomy: ActiveTaxonomy | None, settings: Settings, today: date
) -> Trends:
    """The last complete weeks of the window, leaving out weeks before the first ingest."""
    last = last_complete_week(today)
    weeks = [
        week_of(last.start - timedelta(weeks=back))
        for back in range(settings.window.corpus_weeks - 1, -1, -1)
    ]
    first = conn.execute("SELECT MIN(review_date) FROM reviews").fetchone()[0]
    weeks = [w for w in weeks if first and w.end.isoformat() >= first]
    points = [_week(conn, w, taxonomy, settings) for w in weeks]
    if not any(p.reviews for p in points):
        raise TrendError("No stored reviews in the last weeks. Run `pulse ingest` first.")
    versions, unknown = _versions(conn, weeks[0].start, weeks[-1].end)
    names = {t.id: t.name for t in taxonomy.themes} if taxonomy else {}
    return Trends(points, names, versions, unknown, published_pulses(conn))
