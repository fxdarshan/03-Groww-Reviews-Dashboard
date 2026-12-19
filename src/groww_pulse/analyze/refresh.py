"""Compare a fresh theme proposal with the approved themes (`pulse themes refresh`, Phase 6).

Theme ids can't be compared by name, because the model names themes anew each time. So the
comparison follows the reviews: where do the reviews in each proposed theme sit today?
Counts only. Nothing changes until a person approves the proposal.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass

from groww_pulse.analyze.discover import Proposal
from groww_pulse.store.analysis import ActiveTaxonomy

MATCH_SHARE = 0.5  # at least half of a proposed theme's reviews sit in one current theme
MIN_COMPARED = 3  # fewer classified reviews than this can't show where a theme came from


@dataclass(frozen=True)
class ThemeDiff:
    theme_id: str
    name: str
    sampled: int  # sample reviews in this proposed theme
    compared: int  # of those, already classified under the current taxonomy
    current_id: str | None  # the current theme it matches
    overlap: int  # compared reviews in that theme
    unassigned: int  # compared reviews that fit no current theme

    @property
    def status(self) -> str:
        if self.compared < MIN_COMPARED:
            return "too few classified reviews to compare"
        if self.current_id is None:
            return "NEW: no current theme holds most of these reviews"
        return f"matches {self.current_id}"


@dataclass(frozen=True)
class TaxonomyDiff:
    version: int
    themes: list[ThemeDiff]
    missing: list[str]  # current themes no proposed theme matches
    merged: dict[str, list[str]]  # current theme -> the proposed themes splitting it

    @property
    def changed(self) -> bool:
        return bool(self.missing or self.merged or any(t.current_id is None for t in self.themes))


def compare(conn: sqlite3.Connection, current: ActiveTaxonomy, proposal: Proposal) -> TaxonomyDiff:
    assigned: dict[str, str | None] = dict(
        conn.execute(
            "SELECT review_key, theme_id FROM assignments WHERE taxonomy_ver = ?",
            (current.version,),
        ).fetchall()
    )
    diffs = []
    for theme in proposal.themes:
        keys = proposal.groups.get(theme.id, [])
        now = Counter(assigned[k] for k in keys if k in assigned)
        compared = sum(now.values())
        unassigned = now.pop(None, 0)
        best, overlap = min(now.items(), key=lambda kv: (-kv[1], kv[0])) if now else (None, 0)
        match = compared >= MIN_COMPARED and overlap / compared >= MATCH_SHARE
        diffs.append(
            ThemeDiff(
                theme.id,
                theme.name,
                len(keys),
                compared,
                best if match else None,
                overlap if match else 0,
                unassigned,
            )
        )
    matched: dict[str, list[str]] = {}
    for d in diffs:
        if d.current_id:
            matched.setdefault(d.current_id, []).append(d.theme_id)
    return TaxonomyDiff(
        current.version,
        diffs,
        [t.id for t in current.themes if t.id not in matched],
        {tid: ids for tid, ids in matched.items() if len(ids) > 1},
    )


def describe(diff: TaxonomyDiff) -> list[str]:
    """Plain lines for the console and the proposal file's header."""
    lines = [f"Compared with approved taxonomy v{diff.version}, by where the reviews sit today:"]
    for t in diff.themes:
        detail = f", {t.overlap} of {t.compared} reviews" if t.current_id else ""
        stray = f", {t.unassigned} unassigned today" if t.unassigned else ""
        lines.append(f"  {t.theme_id} ({t.sampled} in the sample): {t.status}{detail}{stray}")
    for tid in diff.missing:
        lines.append(f"  {tid}: in use today, but nothing in this proposal matches it")
    for tid, ids in diff.merged.items():
        lines.append(f"  {tid}: split across {', '.join(ids)}")
    lines.append(
        "The proposal differs from the approved themes."
        if diff.changed
        else "The approved themes still fit; there is no need to change them."
    )
    return lines
