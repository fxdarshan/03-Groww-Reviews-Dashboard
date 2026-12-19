"""`pulse compose`: rank, pick candidates, write and validate the note, save the run.

Outputs go to `out/<week>/`: `pulse.md`, `pulse.html` and `manifest.json` for a validated
run. A failed run keeps what it has for inspection (`pulse.failed.md`, `draft.json`) and
removes any stale `pulse.md`, so a failed week can never be published by mistake (CMP-09).
The manifest records ids, counts and settings, never review text.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from groww_pulse.analyze.rank import Ranking, rank
from groww_pulse.analyze.weeks import IsoWeek, last_complete_week, week_of
from groww_pulse.compose.note import ComposeOutcome, compose_note
from groww_pulse.compose.quotes import CandidateSet, select_candidates
from groww_pulse.config import Settings
from groww_pulse.llm.client import LLMClient
from groww_pulse.llm.prompts import COMPOSE
from groww_pulse.store.analysis import active_taxonomy

_WEEK = re.compile(r"^(\d{4})-W(\d{2})$")


NO_TAXONOMY = (
    "No approved taxonomy yet. Run `pulse themes approve --file config/themes.reference.yaml`."
)


class ComposeError(Exception):
    """Compose can't run for this week. Messages never include review text."""


def parse_week(value: str | None, today: date) -> IsoWeek:
    """`2026-W48` -> that ISO week; None -> the last complete week. Refuses future weeks."""
    if value is None:
        return last_complete_week(today)
    match = _WEEK.match(value.strip())
    if not match:
        raise ComposeError(f"--week must look like 2026-W48, not '{value}'.")
    try:
        start = date.fromisocalendar(int(match[1]), int(match[2]), 1)
    except ValueError:
        raise ComposeError(f"{value} isn't a valid ISO week.") from None
    week = week_of(start)
    if week.end >= today:
        raise ComposeError(f"{week.label} isn't complete yet (it ends {week.end}).")
    return week


@dataclass
class ComposeReport:
    run_id: str
    week: IsoWeek
    ranking: Ranking
    candidates: CandidateSet
    outcome: ComposeOutcome
    out_dir: Path
    manifest: dict[str, Any]


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".partial")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_together(files: dict[Path, str]) -> None:
    """Write every file or none: all content reaches the disk before any file is replaced.

    A full disk fails while writing the `.partial` files, so the previous note, HTML and
    manifest stay a matching set (OPS-06).
    """
    partial = {path: path.with_name(path.name + ".partial") for path in files}
    try:
        for path, tmp in partial.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(files[path], encoding="utf-8")
    except OSError:
        for tmp in partial.values():
            tmp.unlink(missing_ok=True)
        raise
    for path, tmp in partial.items():
        os.replace(tmp, path)


def require_ingested(conn: sqlite3.Connection, week: IsoWeek) -> None:
    """Refuse a week whose reviews aren't all stored yet."""
    newest = conn.execute("SELECT MAX(review_date) FROM reviews").fetchone()[0]
    if newest is None or date.fromisoformat(newest) < week.end - timedelta(days=1):
        raise ComposeError(
            f"The newest stored review is from {newest or 'never'}, so {week.label} isn't fully "
            "ingested. Run `pulse ingest` first."
        )


def compose_week(
    conn: sqlite3.Connection,
    llm: LLMClient,
    settings: Settings,
    *,
    week: IsoWeek,
    today: date,
    earlier_llm: list[dict[str, Any]] | None = None,
) -> ComposeReport:
    """`earlier_llm`: usage of the stages before this one, recorded in the manifest."""
    taxonomy = active_taxonomy(conn)
    if taxonomy is None:
        raise ComposeError(NO_TAXONOMY)
    require_ingested(conn, week)

    ranking = rank(
        conn,
        taxonomy,
        week,
        settings.analysis,
        min_weekly_reviews=settings.window.min_weekly_reviews,
    )
    cset = select_candidates(
        conn, ranking, settings.analysis, per_theme=settings.llm.quote_candidates
    )
    outcome = compose_note(llm, ranking, cset, generated=today)

    created = datetime.now(UTC)
    run_id = f"{week.label}-{created:%Y%m%dT%H%M%S%fZ}"
    out_dir = settings.paths.out_dir / week.label
    manifest = _manifest(run_id, ranking, cset, outcome, llm, settings, created)
    manifest["llm"] = [*(earlier_llm or []), *manifest["llm"]]

    # Keep the week's doc and draft ids across re-composes, so a re-run updates the same
    # doc and doesn't make a second draft (PUB-13).
    previous = out_dir / "manifest.json"
    if previous.exists():
        try:
            kept = json.loads(previous.read_text(encoding="utf-8")).get("publish") or {}
        except ValueError:
            kept = {}
        manifest["publish"].update(
            {k: v for k, v in kept.items() if k in ("doc_id", "doc_url", "draft_id") and v}
        )

    files: dict[Path, str] = {}
    if outcome.status == "validated":
        assert outcome.markdown is not None and outcome.html is not None
        files[out_dir / "pulse.md"] = outcome.markdown
        files[out_dir / "pulse.html"] = outcome.html
        leftovers = ("pulse.failed.md", "draft.json")
    else:
        # Removed first: a failed week must not stay publishable, whatever fails next.
        for name in ("pulse.md", "pulse.html"):
            (out_dir / name).unlink(missing_ok=True)
        if outcome.markdown:
            files[out_dir / "pulse.failed.md"] = outcome.markdown
        if outcome.draft is not None:
            files[out_dir / "draft.json"] = outcome.draft.model_dump_json(indent=2)
        leftovers = ()
    files[out_dir / "manifest.json"] = json.dumps(manifest, indent=2, ensure_ascii=False)
    write_together(files)
    for name in leftovers:
        (out_dir / name).unlink(missing_ok=True)

    with conn:
        conn.execute(
            "INSERT INTO runs (run_id, iso_week, status, manifest, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (run_id, week.label, outcome.status, json.dumps(manifest), created.isoformat()),
        )
    return ComposeReport(run_id, week, ranking, cset, outcome, out_dir, manifest)


def _manifest(
    run_id: str,
    ranking: Ranking,
    cset: CandidateSet,
    outcome: ComposeOutcome,
    llm: LLMClient,
    settings: Settings,
    created: datetime,
) -> dict[str, Any]:
    r = ranking
    quotes = outcome.note.quotes if outcome.note and outcome.status == "validated" else []
    return {
        "run_id": run_id,
        "iso_week": r.week.label,
        "window": {
            "from": r.window.start.isoformat(),
            "to": r.window.end.isoformat(),
            "weeks": r.window.weeks,
            "widened": r.widened,
        },
        "timezone": settings.window.timezone,
        "counts": {
            "play": r.total_reviews,
            "analysis_corpus": r.corpus_reviews,
            "classified": r.classified,
            "unassigned": r.unassigned,
        },
        "analysis_filter": settings.analysis.model_dump(),
        "taxonomy_ver": r.taxonomy_ver,
        "themes": [
            {
                "theme_id": s.theme_id,
                "count": s.count,
                "share": round(s.share, 4),
                "change": s.change,
                "avg_rating": round(s.avg_rating, 2) if s.avg_rating is not None else None,
                "spike": s.spike,
            }
            for s in r.stats
        ],
        "top_themes": [s.theme_id for s in r.top],
        "candidates": {
            "review_keys": [c.review_key for c in cset.candidates],
            "relaxed": cset.relaxed,
        },
        "quote_review_keys": [q.review_key for q in quotes],
        "action_themes": [a.theme_id for a in (outcome.note.actions if quotes else [])],
        "word_count": outcome.words,
        "attempts": outcome.attempts,
        "errors": outcome.history,
        "llm": [
            {
                "stage": "compose",
                "model": llm.model,
                "prompt_ver": COMPOSE.version,
                **llm.usage.as_dict(),
            }
        ],
        "publish": {"doc_id": None, "doc_url": None, "draft_id": None},
        "status": outcome.status,
        "created_at": created.isoformat(),
    }
