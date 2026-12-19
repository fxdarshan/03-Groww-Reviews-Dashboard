"""Assign analysis-corpus reviews to the approved themes (architecture §8.2).

Only reviews with no assignment for the active `taxonomy_ver` are sent, so re-running
costs nothing once everything is classified. Newest reviews go first, and each request is
saved as it finishes, so a run stopped by a daily limit continues where it left off.
Small runs, and all Groq runs, use synchronous calls. Larger Claude runs go through the
Message Batches API, saved to the `jobs` table before waiting so a crashed run resumes
instead of paying twice (CLS-09).

Reviews are sent with short per-request ids (r1, r2, ...) in place of the 64-character
review keys, and code maps them back. Guards on every reply:

- an id that wasn't in the request is discarded (CLS-03)
- a repeated id keeps its first result (CLS-04)
- a theme_id outside the taxonomy becomes unassigned (CLS-01)
- missing reviews get one more try, then are stored as unassigned (CLS-02)
- a cut-off, refused or malformed reply is split in half and retried until single
  reviews are isolated; a single review that still fails is stored as unassigned
  (CLS-05, CLS-06)

Replies hold only an id and a theme: every extra field costs tokens on every review.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date

from pydantic import BaseModel

from groww_pulse.analyze.corpus import load_corpus
from groww_pulse.analyze.weeks import IsoWeek, last_complete_week
from groww_pulse.config import Settings
from groww_pulse.ingest.pipeline import default_window
from groww_pulse.llm.client import (
    BatchItem,
    InvalidReply,
    LimitReached,
    LLMClient,
    Refused,
    Truncated,
)
from groww_pulse.llm.prompts import Prompt, classify_prompt, review_lines
from groww_pulse.store.analysis import (
    ActiveTaxonomy,
    Job,
    active_taxonomy,
    add_job,
    assigned_keys,
    open_jobs,
    save_assignments,
    set_job_status,
    theme_counts,
)
from groww_pulse.store.models import Assignment

log = logging.getLogger(__name__)

JOB_KIND = "classify"
EFFORT = "low"
POLL_SECONDS = 30
UNASSIGNED_WARNING = 0.20  # THM-08


class ClassifyError(Exception):
    """Classification can't go ahead. Messages never include review text."""


# --- structured output -----------------------------------------------------------------------


class ReviewResult(BaseModel):
    id: str
    theme_id: str | None


class ClassifyResult(BaseModel):
    results: list[ReviewResult]


# --- core: classify items, no database -------------------------------------------------------


@dataclass(frozen=True)
class Item:
    key: str
    rating: int
    text: str


@dataclass
class Tally:
    unknown_ids: int = 0  # CLS-03
    duplicates: int = 0  # CLS-04
    bad_theme: int = 0  # CLS-01
    split_retries: int = 0  # CLS-05/06
    missing_retried: int = 0  # CLS-02
    batch_retried: int = 0  # CLS-07: batch requests redone synchronously
    failed: int = 0  # stored unassigned after retries


Outcome = ReviewResult | None  # None: the review couldn't be classified


def chunked(items: list[Item], size: int) -> Iterator[list[Item]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def user_message(chunk: list[Item]) -> str:
    return f"Classify these {len(chunk)} reviews:\n" + review_lines(
        (f"r{i}", item.rating, item.text) for i, item in enumerate(chunk, 1)
    )


def interpret(
    keys: list[str], result: ClassifyResult, theme_ids: set[str], tally: Tally
) -> dict[str, ReviewResult]:
    """Map short ids back to review keys and apply the guards."""
    by_short = {f"r{i}": key for i, key in enumerate(keys, 1)}
    out: dict[str, ReviewResult] = {}
    for r in result.results:
        key = by_short.get(r.id)
        if key is None:
            tally.unknown_ids += 1
            continue
        if key in out:
            tally.duplicates += 1
            log.warning("duplicate result for %s in one reply; kept the first", r.id)
            continue
        theme = r.theme_id
        if theme is not None and theme not in theme_ids:
            tally.bad_theme += 1
            theme = None
        out[key] = r.model_copy(update={"theme_id": theme})
    return out


def classify_items(
    llm: LLMClient,
    prompt: Prompt,
    items: list[Item],
    *,
    batch_size: int,
    theme_ids: set[str],
    tally: Tally,
) -> dict[str, Outcome]:
    """Classify `items` with synchronous calls. Every item gets an outcome."""
    results: dict[str, Outcome] = {}
    pending = list(items)
    for attempt in (1, 2):
        missing: list[Item] = []
        for chunk in chunked(pending, batch_size):
            got = _call_chunk(llm, prompt, chunk, theme_ids, tally)
            results.update(got)
            missing += [item for item in chunk if item.key not in got]
        if not missing:
            return results
        if attempt == 1:
            tally.missing_retried += len(missing)
            log.warning("%d review(s) missing from replies; retrying them once", len(missing))
        pending = missing
    for item in pending:
        results[item.key] = None
        tally.failed += 1
    return results


def _call_chunk(
    llm: LLMClient, prompt: Prompt, chunk: list[Item], theme_ids: set[str], tally: Tally
) -> dict[str, Outcome]:
    try:
        result = llm.call(
            system=prompt.system,
            user=user_message(chunk),
            schema=ClassifyResult,
            effort=EFFORT,
        )
    except (Truncated, Refused, InvalidReply) as exc:
        if len(chunk) == 1:
            log.warning("one review couldn't be classified (%s); left unassigned", exc)
            tally.failed += 1
            return {chunk[0].key: None}
        tally.split_retries += 1
        mid = len(chunk) // 2
        return {
            **_call_chunk(llm, prompt, chunk[:mid], theme_ids, tally),
            **_call_chunk(llm, prompt, chunk[mid:], theme_ids, tally),
        }
    return interpret([item.key for item in chunk], result, theme_ids, tally)


# --- the database run ------------------------------------------------------------------------


@dataclass
class ClassifyStats:
    taxonomy_ver: int
    corpus: int = 0  # eligible reviews in the 12-week window
    already: int = 0  # had an assignment before this run
    pending: int = 0  # sent in this run
    stored: int = 0
    resumed_jobs: int = 0
    batch_ids: list[str] = field(default_factory=list)
    still_running: bool = False
    limit_reached: str | None = None  # the provider's message; `left` reviews remain
    left: int = 0
    tally: Tally = field(default_factory=Tally)
    classified: int = 0  # corpus reviews with an assignment after the run
    assigned: int = 0  # ... of which have a theme
    week: IsoWeek | None = None
    week_classified: int = 0
    week_unassigned: int = 0

    @property
    def assigned_share(self) -> float:
        return self.assigned / self.classified if self.classified else 0.0

    @property
    def week_unassigned_share(self) -> float:
        return self.week_unassigned / self.week_classified if self.week_classified else 0.0

    @property
    def warn_unassigned(self) -> bool:
        return self.week_unassigned_share > UNASSIGNED_WARNING


@dataclass
class _Run:
    conn: sqlite3.Connection
    llm: LLMClient
    settings: Settings
    taxonomy: ActiveTaxonomy
    prompt: Prompt
    items: dict[str, Item]
    stats: ClassifyStats
    wait: bool
    sleep: Callable[[float], None]
    clock: Callable[[], float]

    def store(self, outcomes: dict[str, Outcome]) -> None:
        rows = [
            Assignment(
                review_key=key,
                taxonomy_ver=self.taxonomy.version,
                theme_id=r.theme_id if r else None,
                model=self.llm.model,
                prompt_ver=self.prompt.version,
            )
            for key, r in outcomes.items()
            if key in self.items  # a review that left the window isn't stored
        ]
        save_assignments(self.conn, rows)
        self.stats.stored += len(rows)

    def classify_sync(self, items: list[Item]) -> dict[str, Outcome]:
        return classify_items(
            self.llm,
            self.prompt,
            items,
            batch_size=self.settings.llm.classify_batch_size,
            theme_ids=self.taxonomy.ids,
            tally=self.stats.tally,
        )

    def classify_and_save(self, items: list[Item]) -> None:
        """One request at a time, saving each, so a failure loses at most one request."""
        done = 0
        for chunk in chunked(items, self.settings.llm.classify_batch_size):
            try:
                outcomes = self.classify_sync(chunk)
            except LimitReached as exc:
                self.stats.limit_reached = str(exc)
                self.stats.left = len(items) - done
                return
            with self.conn:
                self.store(outcomes)
            done += len(chunk)
            log.info("classified %d of %d", done, len(items))

    def submit(self, pending: list[Item]) -> Job:
        version = self.taxonomy.version
        chunks = list(chunked(pending, self.settings.llm.classify_batch_size))
        request_map = {
            f"v{version}-{i:04d}": [item.key for item in chunk] for i, chunk in enumerate(chunks, 1)
        }
        batch = [
            BatchItem(cid, self.prompt.system, user_message(chunk), EFFORT)
            for cid, chunk in zip(request_map, chunks, strict=True)
        ]
        batch_id = self.llm.submit_batch(batch, ClassifyResult)
        with self.conn:  # saved before waiting, so a crash can resume (CLS-09)
            add_job(self.conn, batch_id, JOB_KIND, version, request_map)
        self.stats.batch_ids.append(batch_id)
        log.info("submitted batch %s with %d request(s)", batch_id, len(batch))
        return Job(batch_id, JOB_KIND, version, "submitted", request_map)

    def collect(self, job: Job) -> None:
        deadline = self.clock() + self.settings.llm.batch_wait_minutes * 60
        while self.llm.batch_status(job.job_id) != "ended":
            if not self.wait or self.clock() >= deadline:
                self.stats.still_running = True  # CLS-08: the next run collects it
                return
            self.sleep(POLL_SECONDS)

        outcomes: dict[str, Outcome] = {}
        retry: list[Item] = []
        seen: set[str] = set()
        for result in self.llm.batch_results(job.job_id, ClassifyResult):
            keys = job.request_map.get(result.custom_id)
            if keys is None:
                continue
            seen.add(result.custom_id)
            if result.status == "ok" and isinstance(result.value, ClassifyResult):
                got = interpret(keys, result.value, self.taxonomy.ids, self.stats.tally)
                outcomes.update(got)
                retry += [self.items[k] for k in keys if k not in got and k in self.items]
            else:
                self.stats.tally.batch_retried += 1
                retry += [self.items[k] for k in keys if k in self.items]
        for custom_id, keys in job.request_map.items():
            if custom_id not in seen:
                self.stats.tally.batch_retried += 1
                retry += [self.items[k] for k in keys if k in self.items]
        if retry:
            # Synchronous calls carry the server-side refusal fallback (CLS-06, CLS-07).
            outcomes.update(self.classify_sync(retry))
        with self.conn:
            self.store(outcomes)
            set_job_status(self.conn, job.job_id, "collected")


def classify(
    conn: sqlite3.Connection,
    llm: LLMClient,
    settings: Settings,
    *,
    today: date,
    allow_large: bool = False,
    wait: bool = True,
    window: tuple[date, date] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> ClassifyStats:
    """`window` limits which review dates are classified; the default is the whole corpus."""
    taxonomy = active_taxonomy(conn)
    if taxonomy is None:
        raise ClassifyError(
            "No approved taxonomy yet. Run `pulse themes discover`, review "
            "config/themes.proposed.yaml, then run `pulse themes approve`."
        )
    since, until = window or default_window(today, settings.window.corpus_weeks)
    corpus = load_corpus(conn, since, until, settings.analysis)
    newest_first = sorted(corpus, key=lambda r: r.review_date, reverse=True)
    items = {r.review_key: Item(r.review_key, r.rating, r.text) for r in newest_first}
    stats = ClassifyStats(taxonomy.version, corpus=len(items))
    run = _Run(
        conn,
        llm,
        settings,
        taxonomy,
        classify_prompt(taxonomy.themes),
        items,
        stats,
        wait,
        sleep,
        clock,
    )

    jobs = open_jobs(conn, JOB_KIND)
    with conn:
        for job in jobs:
            # THM-07: results for an old taxonomy, or from a provider no longer in use
            if job.taxonomy_ver != taxonomy.version or not llm.supports_batches:
                set_job_status(conn, job.job_id, "failed")
    jobs = [j for j in jobs if j.taxonomy_ver == taxonomy.version and llm.supports_batches]
    in_flight = {key for job in jobs for keys in job.request_map.values() for key in keys}
    done = assigned_keys(conn, taxonomy.version)
    stats.already = len(done & items.keys())
    pending = [item for key, item in items.items() if key not in done and key not in in_flight]
    stats.pending = len(pending)

    limit = settings.llm.max_reviews_per_run
    if len(pending) > limit and not allow_large:  # ING-24, before any LLM call
        raise ClassifyError(
            f"{len(pending)} reviews need classifying, more than max_reviews_per_run "
            f"({limit}). Re-run with --allow-large to go ahead."
        )

    for job in jobs:
        stats.resumed_jobs += 1
        run.collect(job)

    if pending:
        if not llm.supports_batches or len(pending) < settings.llm.sync_threshold:
            run.classify_and_save(pending)
        else:
            run.collect(run.submit(pending))

    _summarize(conn, stats, taxonomy.version, corpus_dates(corpus), today)
    return stats


def corpus_dates(corpus: Iterable) -> dict[str, date]:
    return {r.review_key: r.review_date for r in corpus}


def _summarize(
    conn: sqlite3.Connection,
    stats: ClassifyStats,
    version: int,
    dates: dict[str, date],
    today: date,
) -> None:
    counts = theme_counts(conn, version, dates.keys())
    stats.classified = sum(counts.values())
    stats.assigned = stats.classified - counts[None]
    week = last_complete_week(today)
    week_counts = theme_counts(conn, version, [k for k, d in dates.items() if d in week])
    stats.week = week
    stats.week_classified = sum(week_counts.values())
    stats.week_unassigned = week_counts[None]
