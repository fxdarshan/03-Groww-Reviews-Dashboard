"""Command-line entry point: `pulse <command>` (architecture §11).

Commands that write are wrapped in `@writes`: one at a time (`data/.lock`), logged to
`data/logs/runs.jsonl`, with disk and database errors reported as a failed run.
"""

from __future__ import annotations

import io
import json
import logging
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from enum import StrEnum
from functools import wraps
from pathlib import Path
from typing import Annotated, Any, NoReturn
from zoneinfo import ZoneInfo

import typer
from dotenv import load_dotenv

from groww_pulse import __version__
from groww_pulse.analyze.classify import ClassifyError, ClassifyStats
from groww_pulse.analyze.classify import classify as run_classify
from groww_pulse.analyze.corpus import corpus_counts
from groww_pulse.analyze.discover import (
    TaxonomyError,
    approve,
    discover,
    file_differs,
    write_proposal,
)
from groww_pulse.analyze.evaluate import EvalError, load_labeled, run_eval
from groww_pulse.analyze.rank import RankError
from groww_pulse.analyze.reference import check_shares, load_reference
from groww_pulse.analyze.refresh import compare, describe
from groww_pulse.analyze.trends import TrendError, load_trends
from groww_pulse.analyze.weeks import IsoWeek, last_complete_week
from groww_pulse.compose.pipeline import (
    NO_TAXONOMY,
    ComposeError,
    ComposeReport,
    compose_week,
    parse_week,
    require_ingested,
    write_atomic,
)
from groww_pulse.compose.quotes import QuoteError
from groww_pulse.config import ConfigError, Settings, load_mcp_config, load_settings
from groww_pulse.dashboard import render_dashboard
from groww_pulse.ingest.base import IngestError
from groww_pulse.ingest.pipeline import default_window, make_adapter, run_ingest
from groww_pulse.llm.budget import DailyBudget
from groww_pulse.llm.client import LimitReached, LLMClient, LLMError
from groww_pulse.llm.groq_client import GroqClient
from groww_pulse.llm.prompts import CLASSIFY_VERSION, COMPOSE
from groww_pulse.lock import LockBusy, run_lock
from groww_pulse.privacy.audit import Finding, audit_database, audit_fixtures, audit_outputs
from groww_pulse.publish.index import update_index
from groww_pulse.publish.mcp_client import PublishError, Target
from groww_pulse.publish.pipeline import PublishReport, check_config, publish_week
from groww_pulse.publish.site import publish_site
from groww_pulse.runlog import Session, duration
from groww_pulse.site import SiteError, render_site, site_data
from groww_pulse.store.analysis import active_taxonomy, theme_counts
from groww_pulse.store.db import DatabaseError, connect, connect_readonly, set_meta

app = typer.Typer(
    name="pulse",
    help=(
        "Groww weekly review pulse: public Play Store reviews -> themes -> one-page note "
        "-> Google Doc + Gmail draft (through MCP)."
    ),
    no_args_is_help=True,
    add_completion=False,
)
themes_app = typer.Typer(
    help="Discover, approve and show the theme taxonomy (3-5 themes).",
    no_args_is_help=True,
)
app.add_typer(themes_app, name="themes")
eval_app = typer.Typer(help="Measure pipeline quality on labeled data.", no_args_is_help=True)
app.add_typer(eval_app, name="eval")


class Source(StrEnum):
    file = "file"
    play_public = "play_public"


class Stage(StrEnum):
    ingest = "ingest"
    classify = "classify"
    validate = "validate"


WeekOption = Annotated[
    str | None,
    typer.Option(
        "--week",
        help="ISO week such as 2026-W48. Defaults to the last complete week in Asia/Kolkata.",
    ),
]
DryRunOption = Annotated[
    bool, typer.Option("--dry-run", help="Do everything except call MCP servers.")
]
DateOption = Annotated[datetime | None, typer.Option(formats=["%Y-%m-%d"])]


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"pulse {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    config_dir: Annotated[
        Path, typer.Option("--config-dir", help="Folder holding settings.toml and mcp.toml.")
    ] = Path("config"),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Log progress.")] = False,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = False,
) -> None:
    """Groww weekly review pulse."""
    ctx.obj = {"config_dir": config_dir}
    for stream in (sys.stdout, sys.stderr):
        # Piped output on Windows uses a legacy encoding without ▲ or ★: print "?" instead
        # of crashing after the work is done.
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )


def _settings(ctx: typer.Context, *, required: bool = True) -> Settings:
    path = ctx.obj["config_dir"] / "settings.toml"
    if not required and not path.exists():
        return Settings()
    return load_settings(path)


TRY_LATER = 3  # exit code: nothing is wrong, run the same command again later


class Failed(typer.Exit):
    """An exit that remembers its message, for the run log and the run summary."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(code)
        self.message = message


def _fail(message: str, code: int = 1) -> NoReturn:
    typer.echo(f"Error: {message}", err=True)
    raise Failed(message, code)


def _code(exc: BaseException) -> int:
    return TRY_LATER if isinstance(exc, LimitReached) else 1


def _logged(session: Session, name: str, call: Callable[[], Any]) -> Any:
    """Run one stage, recording its outcome and time."""
    stage = session.start(name)
    began = time.monotonic()

    def finish(status: str, error: str | None = None) -> None:
        session.finish(stage, status, time.monotonic() - began, error)

    try:
        result = call()
    except typer.Exit as exc:
        finish("failed" if exc.exit_code else "ok", getattr(exc, "message", None))
        raise
    except (OSError, sqlite3.Error) as exc:  # OPS-04, OPS-06: disk full, locked database
        reason = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
        message = f"Couldn't read or write local files during {name}: {reason}. Safe to re-run."
        finish("failed", message)
        _fail(message)
    except BaseException as exc:  # a bug or Ctrl+C: the type only, details may hold data
        finish("crashed", type(exc).__name__)
        raise
    finish("ok")
    return result


def writes(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """For commands that write: take the lock and log the run. Nested calls share both."""

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(fn)
        def wrapper(**kwargs: Any) -> Any:
            obj = kwargs["ctx"].obj

            def call() -> Any:
                return fn(**kwargs)

            if "session" in obj:  # called by `pulse run`
                return _logged(obj["session"], name, call)
            try:
                data_dir = _settings(kwargs["ctx"]).paths.data_dir
            except ConfigError as exc:
                _fail(str(exc))
            try:
                with run_lock(data_dir / ".lock", name):
                    obj["session"] = Session(data_dir / "logs" / "runs.jsonl")
                    try:
                        return _logged(obj["session"], name, call)
                    finally:
                        del obj["session"]
            except LockBusy as exc:
                _fail(str(exc), TRY_LATER)

        return wrapper

    return decorate


def _load_env() -> None:
    load_dotenv(Path.cwd() / ".env", override=False)


def _today(settings: Settings) -> date:
    return datetime.now(ZoneInfo(settings.window.timezone)).date()


@contextmanager
def _database(settings: Settings) -> Iterator[sqlite3.Connection]:
    paths = settings.paths
    with closing(connect(paths.db_path, paths.data_dir / "backups")) as conn:
        yield conn


def _make_llm(settings: Settings) -> LLMClient | GroqClient:
    """Build the configured provider's client. Tests replace this with a fake."""
    llm = settings.llm
    if llm.provider == "anthropic":
        return LLMClient(llm.model)
    path = settings.paths.data_dir / "llm_usage.json"
    return GroqClient(llm.model, DailyBudget(path, llm.daily_token_budget))


def _llm(settings: Settings) -> LLMClient | GroqClient:
    _load_env()
    llm = _make_llm(settings)
    llm.check()  # fail fast on credentials or a retired model (CLS-12, CLS-13)
    return llm


def _usage(llm: LLMClient | GroqClient) -> None:
    budget = getattr(llm, "budget", None)
    today = f"; {budget.used:,} of {budget.tokens:,} tokens used today" if budget else ""
    typer.echo(f"LLM usage: {llm.usage.summary()}{today}")


def _note_llm(ctx: typer.Context, stage: str, llm: LLMClient, prompt_ver: str) -> None:
    """Record a stage's model and token usage, for the run log and the week's manifest."""
    session: Session = ctx.obj["session"]
    usage = llm.usage.as_dict()
    session.llm.append(
        {"stage": stage, "model": llm.model, "prompt_ver": prompt_ver, **usage},
    )
    session.note(model=llm.model, **usage)


AnalysisErrors = (
    ConfigError,
    DatabaseError,
    LLMError,
    TaxonomyError,
    ClassifyError,
    EvalError,
    RankError,
    QuoteError,
    ComposeError,
    PublishError,
    TrendError,
)


@app.command()
@writes("ingest")
def ingest(
    ctx: typer.Context,
    since: DateOption = None,
    until: DateOption = None,
    source: Annotated[
        Source | None,
        typer.Option(
            "--source",
            help="file: exports in data/imports/play/. play_public: the public Play Store "
            "listing. Defaults to [ingest] source in settings.toml.",
        ),
    ] = None,
) -> None:
    """Import Play Store reviews, strip PII and store them in SQLite."""
    try:
        settings = _settings(ctx)
        _load_env()
        paths = settings.paths
        adapter = make_adapter(settings, source.value if source else None)
        with closing(connect(paths.db_path, paths.data_dir / "backups")) as conn:
            stats = run_ingest(
                conn,
                settings,
                os.environ.get("PULSE_SALT"),
                since=since.date() if since else None,
                until=until.date() if until else None,
                adapter=adapter,
            )
    except (ConfigError, IngestError, DatabaseError) as exc:
        _fail(str(exc))

    ctx.obj["session"].note(
        read=stats.read,
        inserted=stats.inserted,
        updated=stats.updated,
        unchanged=stats.unchanged,
        redacted=stats.redacted,
        skipped=sum(stats.skipped.values()),
    )
    report = getattr(adapter, "report", None)
    if report is not None:
        typer.echo(
            f"Fetched {report.reviews} reviews in {report.pages} page(s) from the public Play "
            f"Store listing for {stats.since} to {stats.until}"
        )
    else:
        typer.echo(f"Ingested {len(stats.files)} file(s) for {stats.since} to {stats.until}")
    typer.echo(
        f"  read {stats.read}, kept {stats.kept} (inserted {stats.inserted}, updated "
        f"{stats.updated}, unchanged {stats.unchanged}), redacted {stats.redacted}"
    )
    if stats.skipped:
        skipped = ", ".join(f"{reason} {n}" for reason, n in sorted(stats.skipped.items()))
        typer.echo(f"  skipped: {skipped}")
    if report is not None and report.hit_cap:
        typer.echo(
            f"Warning: stopped at max_reviews ({settings.ingest.play_public.max_reviews}). The "
            f"oldest review fetched is from {report.oldest}, so the weeks before it are "
            "incomplete. Raise [ingest.play_public] max_reviews to cover the whole window.",
            err=True,
        )


@app.command()
def audit(
    ctx: typer.Context,
    fixtures_dirs: Annotated[
        list[Path] | None,
        typer.Option(
            "--fixtures-dir",
            help="Folders of test data that must be marked synthetic (repeatable). "
            "Default: tests/fixtures and tests/eval.",
        ),
    ] = None,
) -> None:
    """Check the database and outputs for PII, and fixtures for the synthetic marker."""
    try:
        settings = _settings(ctx, required=False)
    except ConfigError as exc:
        _fail(str(exc))

    problems = 0
    db_path = settings.paths.db_path
    if db_path.exists():
        with closing(connect_readonly(db_path)) as conn:
            rows, findings = audit_database(conn)
        problems += len(findings)
        _report(f"database: {rows} review(s) checked", findings)
    else:
        typer.echo(f"database: {db_path} not found, skipped")

    files, findings = audit_outputs(settings.paths.out_dir)
    problems += len(findings)
    _report(f"outputs: {files} file(s) checked in {settings.paths.out_dir}", findings)

    fixtures, unmarked = 0, []
    for folder in fixtures_dirs or [Path("tests/fixtures"), Path("tests/eval")]:
        checked, missing = audit_fixtures(folder)
        fixtures += checked
        unmarked += missing
    problems += len(unmarked)
    typer.echo(f"fixtures: {fixtures} file(s) checked, {len(unmarked)} without '# SYNTHETIC'")
    for path in unmarked:
        typer.echo(f"  {path}")

    if problems:
        _fail(f"audit found {problems} problem(s)")
    typer.echo("audit clean")


def _report(header: str, findings: list[Finding]) -> None:
    typer.echo(f"{header}, {len(findings)} with PII")
    for finding in findings:
        kinds = ", ".join(f"{kind} x{n}" for kind, n in sorted(finding.kinds.items()))
        typer.echo(f"  {finding.location}: {kinds}")


@app.command()
@writes("classify")
def classify(
    ctx: typer.Context,
    allow_large: Annotated[
        bool,
        typer.Option("--allow-large", help="Allow more than max_reviews_per_run reviews."),
    ] = False,
    no_wait: Annotated[
        bool,
        typer.Option("--no-wait", help="Submit a Message Batch and return without waiting."),
    ] = False,
) -> ClassifyStats:
    """Assign analysis-corpus reviews to the approved themes."""
    return _classify(ctx, allow_large=allow_large, no_wait=no_wait)


def _classify(
    ctx: typer.Context,
    *,
    allow_large: bool = False,
    no_wait: bool = False,
    window: tuple[date, date] | None = None,
) -> ClassifyStats:
    try:
        settings = _settings(ctx)
        llm = _llm(settings)
        with _database(settings) as conn:
            stats = run_classify(
                conn,
                llm,
                settings,
                today=_today(settings),
                allow_large=allow_large,
                wait=not no_wait,
                window=window,
            )
            with conn:
                set_meta(conn, "last_classify_usage", json.dumps(llm.usage.as_dict()))
    except AnalysisErrors as exc:
        _fail(str(exc), _code(exc))
    _note_llm(ctx, "classify", llm, CLASSIFY_VERSION)
    ctx.obj["session"].note(
        taxonomy_ver=stats.taxonomy_ver,
        sent=stats.pending,
        classified=stats.classified,
        assigned=stats.assigned,
        batch_running=stats.still_running,
    )
    _print_classify(stats)
    _usage(llm)
    if stats.limit_reached:
        _fail(f"{stats.limit_reached} {stats.left} review(s) are left.", TRY_LATER)
    return stats


def _print_classify(stats: ClassifyStats) -> None:
    typer.echo(
        f"Taxonomy v{stats.taxonomy_ver}: {stats.corpus} reviews in the analysis corpus, "
        f"{stats.already} already classified, {stats.pending} sent now"
    )
    if stats.resumed_jobs:
        typer.echo(f"  resumed {stats.resumed_jobs} batch(es) from an earlier run")
    t = stats.tally
    issues = {
        "unknown ids discarded": t.unknown_ids,
        "duplicates dropped": t.duplicates,
        "unknown theme ids set to unassigned": t.bad_theme,
        "requests split and retried": t.split_retries,
        "missing reviews retried": t.missing_retried,
        "batch requests redone": t.batch_retried,
        "reviews left unassigned after retries": t.failed,
    }
    found = [f"{label} {n}" for label, n in issues.items() if n]
    if found:
        typer.echo("  " + ", ".join(found))
    if stats.still_running:
        typer.echo(
            f"Batch {', '.join(stats.batch_ids) or 'from an earlier run'} is still processing. "
            "Run `pulse classify` again later to collect it; nothing is submitted twice."
        )
    typer.echo(
        f"Assigned to a theme: {stats.assigned} of {stats.classified} classified "
        f"({stats.assigned_share:.0%})"
    )
    if stats.week and stats.week_classified:
        typer.echo(
            f"{stats.week.label}: {stats.week_unassigned} of {stats.week_classified} "
            f"unassigned ({stats.week_unassigned_share:.0%})"
        )
        if stats.warn_unassigned:
            typer.echo(
                f"Warning: more than 20% of {stats.week.label} is unassigned. Consider "
                "re-running `pulse themes discover`.",
                err=True,
            )


@app.command()
@writes("compose")
def compose(ctx: typer.Context, week: WeekOption = None) -> None:
    """Rank themes, pick quotes, write and validate the weekly note."""
    try:
        settings = _settings(ctx)
        today = _today(settings)
        target = parse_week(week, today)
        llm = _llm(settings)
        with _database(settings) as conn:
            report = compose_week(
                conn,
                llm,
                settings,
                week=target,
                today=today,
                earlier_llm=ctx.obj["session"].llm,
            )
    except AnalysisErrors as exc:
        _fail(str(exc), _code(exc))
    _note_llm(ctx, "compose", llm, COMPOSE.version)
    ctx.obj["session"].note(
        week=report.week.label,
        reviews=report.ranking.total_reviews,
        analysed=report.ranking.corpus_reviews,
        words=report.outcome.words,
        attempts=report.outcome.attempts,
        note=report.outcome.status,
    )
    _print_compose(report)
    _usage(llm)
    if report.outcome.status != "validated":
        raise Failed("the note failed validation, so nothing can be published")


def _print_compose(report: ComposeReport) -> None:
    r = report.ranking
    window = f"{r.window.start} to {r.window.end}"
    typer.echo(
        f"{report.week.label}: {r.total_reviews} reviews, {r.corpus_reviews} in the analysis "
        f"corpus; ranked on {window}" + (" (widened: quiet week)" if r.widened else "")
    )
    for i, stat in enumerate(r.top, 1):
        typer.echo(
            f"  {i}. {stat.theme_id}: {stat.count} reviews ({stat.share:.0%}, {stat.change})"
        )
    relaxed = (
        f" (relaxed: {', '.join(report.candidates.relaxed)})" if report.candidates.relaxed else ""
    )
    typer.echo(f"  quote candidates: {len(report.candidates.candidates)}{relaxed}")
    outcome = report.outcome
    if outcome.status == "validated":
        typer.echo(
            f"Validated after {outcome.attempts} attempt(s): {outcome.words} words. "
            f"Wrote {report.out_dir / 'pulse.md'}, pulse.html and manifest.json."
        )
        return
    typer.echo(
        f"Failed validation after {outcome.attempts} attempt(s); nothing can be published. "
        f"Details are in {report.out_dir / 'manifest.json'}.",
        err=True,
    )
    for error in outcome.errors:
        typer.echo(f"  - {error}", err=True)


def _mcp_targets() -> dict[str, Target] | None:
    """How to reach each MCP server; None means as config/mcp.toml says (tests override)."""
    return None


@app.command()
@writes("publish")
def publish(
    ctx: typer.Context,
    week: WeekOption = None,
    dry_run: DryRunOption = False,
    force_new_draft: Annotated[
        bool,
        typer.Option("--force-new-draft", help="Create a new Gmail draft even if one exists."),
    ] = False,
) -> None:
    """Create or update the Google Doc and create the Gmail draft through MCP."""
    try:
        settings = _settings(ctx)
        target = parse_week(week, _today(settings))
        mcp = load_mcp_config(ctx.obj["config_dir"] / "mcp.toml")
        _load_env()  # bearer tokens for hosted MCP servers live in .env
        with _database(settings) as conn:
            report = publish_week(
                settings,
                mcp,
                target.label,
                conn=conn,
                dry_run=dry_run,
                force_new_draft=force_new_draft,
                targets=_mcp_targets(),
            )
    except AnalysisErrors as exc:
        _fail(str(exc))
    if report.doc is not None and report.draft is not None:
        ctx.obj["session"].note(
            week=target.label,
            doc_id=report.doc.doc_id,
            doc=report.doc.action,
            draft_id=report.draft.draft_id,
            draft="kept" if report.draft.skipped else "created",
        )
    _print_publish(report)
    if not dry_run and settings.publish and settings.publish.index_doc:
        try:
            _update_index(ctx, settings)
        except (*AnalysisErrors, sqlite3.Error) as exc:  # the week is published either way
            typer.echo(
                f"Warning: the index doc wasn't updated ({exc}) Run `pulse index` to retry.",
                err=True,
            )


def _update_index(ctx: typer.Context, settings: Settings, dry_run: bool = False) -> None:
    mcp = load_mcp_config(ctx.obj["config_dir"] / "mcp.toml")
    _load_env()
    with _database(settings) as conn:
        weeks, doc = update_index(settings, mcp, conn, dry_run=dry_run, targets=_mcp_targets())
    if doc is None:
        typer.echo(f"Dry run: the index doc would list {weeks} week(s). No MCP calls were made.")
        return
    typer.echo(f"Index doc {doc.action} with {weeks} week(s): {doc.doc_url}")
    for warning in doc.warnings:
        typer.echo(f"Warning: {warning}", err=True)


@app.command()
@writes("index")
def index(ctx: typer.Context, dry_run: DryRunOption = False) -> None:
    """Create or update the Google Doc that links to every published pulse."""
    try:
        _update_index(ctx, _settings(ctx), dry_run)
    except AnalysisErrors as exc:
        _fail(str(exc))


@app.command()
def dashboard(ctx: typer.Context) -> None:
    """Write out/dashboard.html: weekly volume, ratings, themes and app versions."""
    try:
        path = _write_dashboard(_settings(ctx))
    except (*AnalysisErrors, OSError, sqlite3.Error) as exc:
        _fail(str(exc))
    typer.echo(f"Wrote {path}. Open it in a browser.")


@app.command()
def site(
    ctx: typer.Context,
    online: Annotated[
        bool, typer.Option("--publish", help="Also push it to [publish] site_repo (public).")
    ] = False,
) -> None:
    """Write out/site.html: the interactive dashboard, as one file to put online."""
    try:
        settings = _settings(ctx)
        if online:
            if not (settings.publish and settings.publish.site_repo):
                _fail("Set site_repo under [publish] in settings.toml first.")
            typer.echo(_publish_site(settings))
            return
        path = _write_site(settings)
    except (*AnalysisErrors, SiteError, OSError, sqlite3.Error) as exc:
        _fail(str(exc))
    typer.echo(f"Wrote {path}. It holds review text: publish it, but don't commit it.")


def _write_site(settings: Settings) -> Path:
    if not settings.paths.db_path.exists():
        raise TrendError("No database yet. Run `pulse ingest` first.")
    today = _today(settings)
    with closing(connect_readonly(settings.paths.db_path)) as conn:
        page = render_site(site_data(conn, active_taxonomy(conn), settings, today))
    path = settings.paths.out_dir / "site.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, page)
    return path


def _publish_site(settings: Settings) -> str:
    """Rebuild the page and push it to the repo that hosts it. Returns what happened."""
    page = _write_site(settings)
    clone = settings.paths.db_path.parent / "site-repo"
    week = last_complete_week(_today(settings)).label
    changed = publish_site(page, settings.publish.site_repo, clone, week)
    return "Web page: updated online." if changed else "Web page: already up to date."


def _write_dashboard(settings: Settings) -> Path:
    if not settings.paths.db_path.exists():
        raise TrendError("No database yet. Run `pulse ingest` first.")
    today = _today(settings)
    with closing(connect_readonly(settings.paths.db_path)) as conn:
        trends = load_trends(conn, active_taxonomy(conn), settings, today)
    path = settings.paths.out_dir / "dashboard.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, render_dashboard(trends, today))
    return path


def _print_publish(report: PublishReport) -> None:
    plan = report.plan
    if report.dry_run:
        doc = f"update doc {plan.doc_id}" if plan.doc_id else "create (or find) the doc"
        draft = f"keep draft {plan.draft_id}" if plan.draft_id else "create a draft"
        typer.echo(
            f"Dry run for {plan.week}: pre-flight passed (settings, tool mapping, PII lint). "
            f"Would {doc} '{plan.title}' and {draft} to the configured alias. "
            "No MCP calls were made."
        )
        return
    assert report.doc is not None and report.draft is not None
    typer.echo(f"{plan.week}: doc {report.doc.action}: {report.doc.doc_url}")
    if report.draft.skipped:
        typer.echo(f"Gmail draft already exists ({report.draft.draft_id}); not re-created.")
    else:
        typer.echo(f"Gmail draft created ({report.draft.draft_id}). Draft only: nothing was sent.")
    for warning in report.warnings:
        typer.echo(f"Warning: {warning}", err=True)


@app.command()
@writes("run")
def run(
    ctx: typer.Context,
    week: WeekOption = None,
    until: Annotated[Stage | None, typer.Option("--until", help="Stop after this stage.")] = None,
    dry_run: DryRunOption = False,
    recompose: Annotated[
        bool,
        typer.Option(
            "--recompose", help="Write a new note even if the week already has a validated one."
        ),
    ] = False,
) -> None:
    """Run the whole pipeline for one week: ingest, classify, compose, publish."""
    session: Session = ctx.obj["session"]
    began = time.monotonic()
    label = week or ""
    try:
        settings = _settings(ctx)
        target = parse_week(week, _today(settings))
        label = target.label
        outcome = _run_week(ctx, settings, target, until, dry_run, recompose)
    except (*AnalysisErrors, typer.Exit) as exc:
        message = exc.message if isinstance(exc, Failed) else str(exc)
        if not isinstance(exc, typer.Exit):
            typer.echo(f"Error: {message}", err=True)
        failed = next((x.name for x in session.stages[1:] if x.status == "failed"), "start")
        later = isinstance(exc, typer.Exit) and exc.exit_code == TRY_LATER
        state = "not finished" if later else "FAILED"
        summary = _summary(session, label, f"{state} at {failed}", time.monotonic() - began)
        typer.echo(summary, err=True)
        raise Failed(message, exc.exit_code if isinstance(exc, typer.Exit) else 1) from None
    session.note(week=label, outcome=outcome)
    if outcome == "published":
        try:
            typer.echo(f"Dashboard: {_write_dashboard(settings)}")
        except (*AnalysisErrors, OSError, sqlite3.Error) as exc:  # never fails a finished run
            typer.echo(f"Warning: the dashboard wasn't updated: {exc}", err=True)
        if settings.publish and settings.publish.site_repo:
            try:
                typer.echo(_publish_site(settings))
            except (*AnalysisErrors, SiteError, OSError, sqlite3.Error) as exc:
                typer.echo(
                    f"Warning: the web page wasn't updated: {exc} "
                    "Run `pulse site --publish` to try again.",
                    err=True,
                )
    typer.echo(_summary(session, label, outcome, time.monotonic() - began))


def _run_week(
    ctx: typer.Context,
    settings: Settings,
    target: IsoWeek,
    until: Stage | None,
    dry_run: bool,
    recompose: bool,
) -> str:
    """The stages of `pulse run`. Returns what happened, for the summary line."""
    publishing = until is None
    if publishing:  # before ingest and any paid call
        _load_env()
        check_config(settings, load_mcp_config(ctx.obj["config_dir"] / "mcp.toml"))

    reuse = False
    if until in (None, Stage.validate) and not recompose:
        status = _note_status(settings, target)
        if status == "published":
            typer.echo(
                f"{target.label} is already published; nothing to do. "
                "Use --recompose to write and publish a new note."
            )
            return "already published"
        reuse = status == "validated"
    if reuse:
        # A finished note is never rewritten by a retry: the doc and draft stay the same text.
        typer.echo(f"{target.label} already has a validated note; using it (--recompose to redo).")
        if not publishing:
            return "already validated"
    else:
        if until != Stage.ingest:
            with _database(settings) as conn:
                if active_taxonomy(conn) is None:
                    _fail(NO_TAXONOMY)
            _llm(settings)  # credentials and model, before a 90-second fetch
        ctx.invoke(ingest, ctx=ctx, since=None, until=None, source=None)
        _warn_clock(settings)
        if until == Stage.ingest:
            return "ingested"
        with _database(settings) as conn:
            require_ingested(conn, target)  # before any paid call
        # Only the reporting week and the 4 weeks it is compared with. `pulse classify`
        # covers the whole 12-week corpus.
        window = (target.start - timedelta(weeks=4), target.end)

        def classify_window() -> None:
            stats = _classify(ctx, window=window)
            if stats.still_running:  # CLS-08: never compose from half the classifications
                _fail("The batch is still processing. Run `pulse run` again later.", TRY_LATER)

        _logged(ctx.obj["session"], "classify", classify_window)
        if until == Stage.classify:
            return "classified"
        ctx.invoke(compose, ctx=ctx, week=target.label)
        if not publishing:
            if dry_run:
                typer.echo("Dry run: no MCP calls were made.")
            return "validated"
    ctx.invoke(publish, ctx=ctx, week=target.label, dry_run=dry_run, force_new_draft=False)
    return "ready to publish (dry run)" if dry_run else "published"


def _note_status(settings: Settings, week: IsoWeek) -> str | None:
    """`validated` or `published` when the week has a complete note, else None."""
    out = settings.paths.out_dir / week.label
    try:
        status = json.loads((out / "manifest.json").read_text(encoding="utf-8")).get("status")
    except (FileNotFoundError, ValueError):
        return None
    complete = (out / "pulse.md").exists() and (out / "pulse.html").exists()
    return status if complete and status in ("validated", "published") else None


def _warn_clock(settings: Settings) -> None:
    """RNK-09: stored reviews from the future mean this machine's clock is wrong."""
    with _database(settings) as conn:
        newest = conn.execute("SELECT MAX(review_date) FROM reviews").fetchone()[0]
    today = _today(settings)
    if newest and date.fromisoformat(newest) > today:
        typer.echo(
            f"Warning: the newest stored review is dated {newest}, after today ({today}). "
            "Check this machine's clock; the week may be wrong.",
            err=True,
        )


def _summary(session: Session, week: str, outcome: str, seconds: float) -> str:
    """One line: what happened, how long each stage took, sizes and cost."""
    stages = session.stages[1:]  # the first is `run` itself
    counts: dict[str, Any] = {}
    for stage in stages:
        counts |= stage.counts
    timing = ", ".join(f"{x.name} {duration(x.seconds)}" for x in stages)
    parts = [f"Run summary: {week} {outcome} in {duration(seconds)}".replace("  ", " ")]
    if timing:
        parts[0] += f" ({timing})"
    if "reviews" in counts:
        parts.append(f"{counts['reviews']} reviews, {counts['analysed']} analysed")
        parts.append(f"{counts['words']} words")
    if session.llm:
        costs = [entry["cost_usd"] for entry in session.llm]
        tokens = sum(
            entry[k]
            for entry in session.llm
            for k in ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")
        )
        cost = f"${sum(costs):.2f}" if None not in costs else "cost unknown"
        parts.append(f"LLM {tokens:,} tokens, {cost}")
    if "doc" in counts:
        parts.append(f"doc {counts['doc']}, draft {counts['draft']}")
    return "; ".join(parts)


@themes_app.command("discover")
@writes("themes discover")
def themes_discover(
    ctx: typer.Context,
    sample_size: Annotated[
        int | None, typer.Option("--sample-size", help="Reviews to sample (Groq 60, Claude 400).")
    ] = None,
    seed: Annotated[int, typer.Option("--seed", help="Sampling seed.")] = 7,
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite an existing themes.proposed.yaml.")
    ] = False,
) -> None:
    """Propose 3-5 themes from a sample of reviews (writes themes.proposed.yaml)."""
    _propose(ctx, sample_size, seed, force, against_approved=False)


@themes_app.command("refresh")
@writes("themes refresh")
def themes_refresh(
    ctx: typer.Context,
    sample_size: Annotated[
        int | None,
        typer.Option("--sample-size", help="Reviews to sample (Groq 60, Claude 400)."),
    ] = None,
    seed: Annotated[int, typer.Option("--seed", help="Sampling seed.")] = 7,
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite an existing themes.proposed.yaml.")
    ] = False,
) -> None:
    """Propose themes again and compare them with the approved ones. Changes nothing."""
    _propose(ctx, sample_size, seed, force, against_approved=True)


def _propose(
    ctx: typer.Context, sample_size: int | None, seed: int, force: bool, against_approved: bool
) -> None:
    path = ctx.obj["config_dir"] / "themes.proposed.yaml"
    if path.exists() and not force:
        _fail(f"{path} already exists (it may hold your edits). Use --force to replace it.")
    try:
        settings = _settings(ctx)
        with _database(settings) as conn:
            current = active_taxonomy(conn) if against_approved else None
        if against_approved and current is None:
            _fail(NO_TAXONOMY)
        llm = _llm(settings)
        with _database(settings) as conn:
            today = _today(settings)
            proposal = discover(
                conn, llm, settings, today=today, sample_size=sample_size, seed=seed
            )
            notes = describe(compare(conn, current, proposal)) if current else []
        write_proposal(path, proposal, today, notes)
    except AnalysisErrors as exc:
        _fail(str(exc))
    typer.echo(
        f"Proposed {len(proposal.themes)} themes from {proposal.sample_size} sampled reviews "
        f"(of {proposal.corpus_size} in the analysis corpus):"
    )
    for theme in proposal.themes:
        n = proposal.coverage[theme.id]
        typer.echo(f"  {theme.id}: {theme.name} ({n}, {n / proposal.sample_size:.0%})")
    typer.echo(f"  unassigned: {proposal.unassigned / proposal.sample_size:.0%} of the sample")
    for note in notes:
        typer.echo(note)
    _usage(llm)
    typer.echo(f"Review and edit {path}, then run `pulse themes approve`.")


@themes_app.command("approve")
@writes("themes approve")
def themes_approve(
    ctx: typer.Context,
    file: Annotated[
        Path | None,
        typer.Option("--file", help="Proposal to approve (default config/themes.proposed.yaml)."),
    ] = None,
) -> None:
    """Validate the edited proposal and freeze it as the approved taxonomy."""
    config_dir = ctx.obj["config_dir"]
    try:
        settings = _settings(ctx)
        with _database(settings) as conn:
            result = approve(
                conn, file or config_dir / "themes.proposed.yaml", config_dir / "themes.yaml"
            )
    except AnalysisErrors as exc:
        _fail(str(exc))
    if not result.changed:
        typer.echo(f"No change: this is already approved taxonomy v{result.version}.")
        return
    typer.echo(f"Approved taxonomy v{result.version} with {len(result.themes)} themes:")
    for theme in result.themes:
        typer.echo(f"  {theme.id}: {theme.name}")
    typer.echo(f"Wrote {config_dir / 'themes.yaml'}. Run `pulse classify` next.")


@themes_app.command("show")
def themes_show(ctx: typer.Context) -> None:
    """Show the approved taxonomy and how many reviews each theme has."""
    try:
        settings = _settings(ctx)
        with _database(settings) as conn:
            taxonomy = active_taxonomy(conn)
            if taxonomy is None:
                _fail(NO_TAXONOMY)
            counts = theme_counts(conn, taxonomy.version)
            differs = file_differs(conn, ctx.obj["config_dir"] / "themes.yaml")
            total, eligible = corpus_counts(conn, *_window(settings), settings.analysis)
    except AnalysisErrors as exc:
        _fail(str(exc))
    classified = sum(counts.values())
    typer.echo(
        f"Approved taxonomy v{taxonomy.version} ({classified} of {eligible} analysis-corpus "
        f"reviews classified; {total} reviews in the window)"
    )
    for theme in taxonomy.themes:
        typer.echo(f"  {theme.id}: {theme.name} ({counts[theme.id]})")
        typer.echo(f"      {theme.description}")
    typer.echo(f"  unassigned ({counts[None]})")
    if differs:
        typer.echo(
            "Warning: config/themes.yaml differs from the approved version. The pipeline "
            "uses the approved one; run `pulse themes approve` to change it.",
            err=True,
        )


@themes_app.command("check")
def themes_check(
    ctx: typer.Context,
    reference: Annotated[
        Path | None,
        typer.Option("--reference", help="Reference file (default config/themes.reference.yaml)."),
    ] = None,
) -> None:
    """Compare classified theme shares with the reference taxonomy's shares."""
    path = reference or ctx.obj["config_dir"] / "themes.reference.yaml"
    try:
        settings = _settings(ctx)
        ref = load_reference(path)
        with _database(settings) as conn:
            taxonomy = active_taxonomy(conn)
            if taxonomy is None:
                _fail(NO_TAXONOMY)
            counts = theme_counts(conn, taxonomy.version)
        report = check_shares(ref, [t.id for t in taxonomy.themes], counts)
    except AnalysisErrors as exc:
        _fail(str(exc))
    typer.echo(
        f"Taxonomy v{taxonomy.version}: {report.classified} classified reviews compared with "
        f"{path.as_posix()} (tolerance {ref.tolerance_points:g} points)"
    )
    for row in report.rows:
        ref_text = "  —" if row.reference is None else f"{row.reference:4.0%}"
        mark = "!" if row.flag else " "
        typer.echo(
            f" {mark} {row.theme_id:28s} {row.count:5d}  {row.share:4.0%}  (reference {ref_text})"
        )
        if row.flag:
            typer.echo(f"      {row.flag}")
    if report.flagged:
        _fail(f"{len(report.flagged)} row(s) need a look before trusting the ranking.")
    typer.echo("All shares are within the reference tolerance.")


def _window(settings: Settings) -> tuple[date, date]:
    return default_window(_today(settings), settings.window.corpus_weeks)


@eval_app.command("classify")
def eval_classify(
    ctx: typer.Context,
    file: Annotated[
        Path, typer.Option("--file", help="Labeled CSV: id, rating, text, expected_theme.")
    ] = Path("tests/eval/classify_labeled.csv"),
) -> None:
    """Classify a labeled set and report accuracy, unassigned rate and a confusion table."""
    try:
        settings = _settings(ctx)
        labeled = load_labeled(file)
        with _database(settings) as conn:
            taxonomy = active_taxonomy(conn)
        if taxonomy is None:
            _fail(NO_TAXONOMY)
        llm = _llm(settings)
        report = run_eval(llm, taxonomy, labeled, batch_size=settings.llm.classify_batch_size)
    except AnalysisErrors as exc:
        _fail(str(exc))
    typer.echo(
        f"Taxonomy v{report.taxonomy_ver}, {report.total} labeled reviews: accuracy "
        f"{report.accuracy:.0%}, predicted unassigned {report.unassigned_rate:.0%}"
    )
    typer.echo("")
    typer.echo(report.table())
    typer.echo("")
    for theme in report.themes:
        typer.echo(
            f"  {theme}: precision {report.precision(theme):.0%}, recall {report.recall(theme):.0%}"
        )
    _usage(llm)
    out = settings.paths.out_dir / "eval" / f"classify-{_today(settings)}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "taxonomy_ver": report.taxonomy_ver,
                "labeled_set": file.as_posix(),
                "total": report.total,
                "accuracy": round(report.accuracy, 4),
                "unassigned_rate": round(report.unassigned_rate, 4),
                "confusion": [
                    {"expected": e, "predicted": p, "n": n}
                    for (e, p), n in sorted(report.confusion.items())
                ],
                "usage": llm.usage.as_dict(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    typer.echo(f"Wrote {out}")
