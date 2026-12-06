"""Weekly theme stats and the top 3 (architecture §8.3, edge cases RNK-01..13).

Stats come from the analysis corpus (§8.0) as classified under the active taxonomy.
Shares are a percentage of the week's classified corpus reviews, unassigned included
(RNK-10). The header also reports every review in the week, because the corpus skews
negative compared with all reviews (RNK-13).

When the week is quiet, ranking widens to 2 and then 4 weeks. It never pads the top 3
with empty or invented themes: too little data fails the run (RNK-03, RNK-04).
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from groww_pulse.analyze.corpus import is_eligible
from groww_pulse.analyze.weeks import IsoWeek
from groww_pulse.config import AnalysisSettings
from groww_pulse.store.analysis import ActiveTaxonomy

TOP_N = 3
WIDEN_STEPS = (1, 2, 4)  # weeks
STEADY_POINTS = 3.0  # a change under this many points shows as "=" (RNK-12)
SPIKE_FACTOR = 2.0  # share at least this times the 4-week average (RNK-11)
SPIKE_MIN_COUNT = 10  # and at least this many reviews this week


class RankError(Exception):
    """Ranking can't produce an honest top 3. Messages never include review text."""


@dataclass(frozen=True)
class Window:
    start: date
    end: date

    @property
    def weeks(self) -> int:
        return ((self.end - self.start).days + 1) // 7

    def previous(self) -> Window:
        days = (self.end - self.start).days + 1
        return Window(self.start - timedelta(days=days), self.start - timedelta(days=1))


@dataclass(frozen=True)
class Row:
    review_key: str
    rating: int
    review_date: date
    theme_id: str | None


@dataclass(frozen=True)
class ThemeStat:
    theme_id: str
    name: str
    count: int
    share: float  # 0..1 of classified corpus reviews in the window
    avg_rating: float | None
    negative_share: float | None  # 1-2 stars
    prev_share: float | None  # None: no data at all in the previous window
    prev_count: int
    trend: tuple[float | None, ...]  # shares in the 4 weeks before the reporting week
    spike: bool

    @property
    def delta_points(self) -> float | None:
        if self.prev_share is None or self.prev_count == 0:
            return None
        return (self.share - self.prev_share) * 100

    @property
    def change(self) -> str:
        """`new`, `—`, `=` or an arrow with whole points (RNK-01, RNK-02, RNK-12)."""
        if self.prev_share is None:
            return "—"
        if self.prev_count == 0:
            return "new"
        delta = self.delta_points
        assert delta is not None
        if abs(delta) < STEADY_POINTS:
            return "="
        return f"{'▲' if delta > 0 else '▼'}{abs(round(delta))} pts"


@dataclass(frozen=True)
class Ranking:
    week: IsoWeek
    window: Window
    taxonomy_ver: int
    stats: list[ThemeStat]  # every theme, in rank order
    classified: int  # corpus reviews in the window (all are classified)
    unassigned: int
    total_reviews: int  # every stored review in the reporting week
    total_avg: float | None
    corpus_reviews: int  # analysis-corpus reviews in the reporting week
    corpus_avg: float | None

    @property
    def top(self) -> list[ThemeStat]:
        return self.stats[:TOP_N]

    @property
    def widened(self) -> bool:
        return self.window.weeks > 1


def week_rows(
    conn: sqlite3.Connection,
    taxonomy_ver: int,
    window: Window,
    analysis: AnalysisSettings,
) -> tuple[list[Row], int]:
    """(classified corpus reviews in the window, corpus reviews not yet classified)."""
    rows = conn.execute(
        "SELECT r.review_key, r.rating, r.review_date, r.text, r.language, "
        "a.review_key IS NOT NULL AS classified, a.theme_id "
        "FROM reviews r LEFT JOIN assignments a "
        "ON a.review_key = r.review_key AND a.taxonomy_ver = ? "
        "WHERE r.review_date BETWEEN ? AND ? ORDER BY r.review_date, r.review_key",
        (taxonomy_ver, window.start.isoformat(), window.end.isoformat()),
    )
    out: list[Row] = []
    missing = 0
    for key, rating, day, text, language, classified, theme_id in rows:
        if not is_eligible(text, language, analysis):
            continue
        if not classified:
            missing += 1
            continue
        out.append(Row(key, rating, date.fromisoformat(day), theme_id))
    return out, missing


def _mean(values: list[int]) -> float | None:
    return sum(values) / len(values) if values else None


def _shares(rows: list[Row]) -> tuple[dict[str, int], int]:
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        if row.theme_id is not None:
            counts[row.theme_id] += 1
    return counts, len(rows)


def rank(
    conn: sqlite3.Connection,
    taxonomy: ActiveTaxonomy,
    week: IsoWeek,
    analysis: AnalysisSettings,
    *,
    min_weekly_reviews: int = 30,
) -> Ranking:
    names = {t.id: t.name for t in taxonomy.themes}

    def load(window: Window) -> list[Row]:
        rows, missing = week_rows(conn, taxonomy.version, window, analysis)
        if missing:
            raise RankError(
                f"{missing} analysis-corpus review(s) dated {window.start}..{window.end} "
                f"aren't classified under taxonomy v{taxonomy.version}. Run `pulse classify`."
            )
        return rows

    def load_context(window: Window) -> tuple[dict[str, int], int]:
        """Counts for a comparison window. Partly classified windows count as no data."""
        rows, missing = week_rows(conn, taxonomy.version, window, analysis)
        return _shares(rows) if not missing else ({}, 0)

    window = rows = None
    for step in WIDEN_STEPS:
        candidate = Window(week.end - timedelta(days=7 * step - 1), week.end)
        candidate_rows = load(candidate)
        counts, total = _shares(candidate_rows)
        themes_with_reviews = sum(1 for tid in names if counts.get(tid))
        enough_reviews = step > 1 or total >= min_weekly_reviews
        if enough_reviews and themes_with_reviews >= TOP_N:
            window, rows = candidate, candidate_rows
            break
    if window is None or rows is None:
        raise RankError(
            f"insufficient data: fewer than {TOP_N} themes have reviews in the "
            f"{WIDEN_STEPS[-1]} weeks ending {week.end}. Nothing is padded or invented."
        )

    counts, total = _shares(rows)
    prev_counts, prev_total = load_context(window.previous())

    # The 4 single weeks before the reporting week, for the trend and spike flag.
    trend_windows = [
        Window(week.start - timedelta(days=7 * i), week.end - timedelta(days=7 * i))
        for i in (4, 3, 2, 1)
    ]
    trend_data = [load_context(w) for w in trend_windows]

    by_theme: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        if row.theme_id is not None:
            by_theme[row.theme_id].append(row)

    stats = []
    for tid, name in names.items():
        members = by_theme.get(tid, [])
        ratings = [r.rating for r in members]
        share = counts.get(tid, 0) / total if total else 0.0
        trend = tuple(c.get(tid, 0) / n if n else None for c, n in trend_data)
        known = [s for s in trend if s is not None]
        average = sum(known) / len(known) if known else None
        spike = (
            average is not None
            and average > 0
            and len(members) >= SPIKE_MIN_COUNT
            and share >= SPIKE_FACTOR * average
        )
        stats.append(
            ThemeStat(
                theme_id=tid,
                name=name,
                count=len(members),
                share=share,
                avg_rating=_mean(ratings),
                negative_share=(sum(1 for r in ratings if r <= 2) / len(ratings))
                if ratings
                else None,
                prev_share=(prev_counts.get(tid, 0) / prev_total) if prev_total else None,
                prev_count=prev_counts.get(tid, 0),
                trend=trend,
                spike=spike,
            )
        )
    # Count, then lower average rating, then theme_id (RNK-05).
    stats.sort(
        key=lambda s: (-s.count, s.avg_rating if s.avg_rating is not None else 6, s.theme_id)
    )

    all_ratings = [
        rating
        for (rating,) in conn.execute(
            "SELECT rating FROM reviews WHERE review_date BETWEEN ? AND ?",
            (week.start.isoformat(), week.end.isoformat()),
        )
    ]
    corpus_week = [r.rating for r in rows if r.review_date in week]
    return Ranking(
        week=week,
        window=window,
        taxonomy_ver=taxonomy.version,
        stats=stats,
        classified=total,
        unassigned=total - sum(counts.values()),
        total_reviews=len(all_ratings),
        total_avg=_mean(all_ratings),
        corpus_reviews=len(corpus_week),
        corpus_avg=_mean(corpus_week),
    )
