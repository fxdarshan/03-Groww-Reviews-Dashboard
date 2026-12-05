"""Themes, assignments and LLM jobs in SQLite (architecture §7, §8.1-§8.2).

Callers own the transaction: these helpers never commit.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

from groww_pulse.config import Theme
from groww_pulse.store.models import Assignment

JobStatus = Literal["submitted", "ended", "collected", "failed"]


@dataclass(frozen=True)
class ActiveTaxonomy:
    version: int
    themes: list[Theme]

    @property
    def ids(self) -> set[str]:
        return {t.id for t in self.themes}


@dataclass(frozen=True)
class Job:
    job_id: str
    kind: str
    taxonomy_ver: int
    status: JobStatus
    request_map: dict[str, list[str]]  # custom_id -> review_keys, in prompt order


# --- themes ----------------------------------------------------------------------------------


def active_taxonomy(conn: sqlite3.Connection) -> ActiveTaxonomy | None:
    """The approved taxonomy the pipeline uses (THM-05: the database, not the YAML file)."""
    row = conn.execute("SELECT MAX(taxonomy_ver) FROM themes WHERE active = 1").fetchone()
    if row[0] is None:
        return None
    version = row[0]
    themes = [
        Theme(id=tid, name=name, description=desc, inclusion_rules=json.loads(rules))
        for tid, name, desc, rules in conn.execute(
            "SELECT theme_id, name, description, inclusion_rules FROM themes "
            "WHERE taxonomy_ver = ? ORDER BY rowid",
            (version,),
        )
    ]
    return ActiveTaxonomy(version, themes)


def save_taxonomy(conn: sqlite3.Connection, themes: list[Theme]) -> int:
    """Store `themes` as a new active version and retire the older ones."""
    latest = conn.execute("SELECT COALESCE(MAX(taxonomy_ver), 0) FROM themes").fetchone()[0]
    version = latest + 1
    conn.execute("UPDATE themes SET active = 0")
    conn.executemany(
        "INSERT INTO themes (theme_id, name, description, taxonomy_ver, active, inclusion_rules) "
        "VALUES (?, ?, ?, ?, 1, ?)",
        [(t.id, t.name, t.description, version, json.dumps(t.inclusion_rules)) for t in themes],
    )
    return version


# --- assignments -----------------------------------------------------------------------------


def assigned_keys(conn: sqlite3.Connection, taxonomy_ver: int) -> set[str]:
    rows = conn.execute(
        "SELECT review_key FROM assignments WHERE taxonomy_ver = ?", (taxonomy_ver,)
    )
    return {key for (key,) in rows}


def save_assignments(conn: sqlite3.Connection, assignments: Iterable[Assignment]) -> int:
    rows = [
        (
            a.review_key,
            a.taxonomy_ver,
            a.theme_id,
            a.sentiment,
            a.confidence,
            a.model,
            a.prompt_ver,
        )
        for a in assignments
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO assignments "
        "(review_key, taxonomy_ver, theme_id, sentiment, confidence, model, prompt_ver) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    return len(rows)


def theme_counts(
    conn: sqlite3.Connection, taxonomy_ver: int, keys: Iterable[str] | None = None
) -> Counter[str | None]:
    """Assignments per theme_id (None = unassigned), optionally limited to `keys`."""
    rows = conn.execute(
        "SELECT review_key, theme_id FROM assignments WHERE taxonomy_ver = ?", (taxonomy_ver,)
    )
    wanted = None if keys is None else set(keys)
    return Counter(tid for key, tid in rows if wanted is None or key in wanted)


def keys_between(conn: sqlite3.Connection, since: date, until: date) -> set[str]:
    rows = conn.execute(
        "SELECT review_key FROM reviews WHERE review_date BETWEEN ? AND ?",
        (since.isoformat(), until.isoformat()),
    )
    return {key for (key,) in rows}


# --- jobs (G6: resumable Message Batches) ----------------------------------------------------


def add_job(
    conn: sqlite3.Connection,
    job_id: str,
    kind: str,
    taxonomy_ver: int,
    request_map: dict[str, list[str]],
) -> None:
    conn.execute(
        "INSERT INTO jobs (job_id, kind, taxonomy_ver, status, request_map, created_at) "
        "VALUES (?, ?, ?, 'submitted', ?, ?)",
        (job_id, kind, taxonomy_ver, json.dumps(request_map), datetime.now(UTC).isoformat()),
    )


def open_jobs(conn: sqlite3.Connection, kind: str) -> list[Job]:
    rows = conn.execute(
        "SELECT job_id, kind, taxonomy_ver, status, request_map FROM jobs "
        "WHERE kind = ? AND status IN ('submitted', 'ended') ORDER BY created_at",
        (kind,),
    )
    return [
        Job(job_id, job_kind, ver, status, json.loads(request_map))
        for job_id, job_kind, ver, status, request_map in rows
    ]


def set_job_status(conn: sqlite3.Connection, job_id: str, status: JobStatus) -> None:
    conn.execute("UPDATE jobs SET status = ? WHERE job_id = ?", (status, job_id))
