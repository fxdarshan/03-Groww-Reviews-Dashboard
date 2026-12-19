"""Command-line entry point: `pulse <command>` (architecture §11).

Commands not built yet exit with an error naming the phase that implements them.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, NoReturn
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
from groww_pulse.compose.pipeline import ComposeError, ComposeReport, compose_week, parse_week
from groww_pulse.compose.quotes import QuoteError
from groww_pulse.config import ConfigError, Settings, load_mcp_config, load_settings
from groww_pulse.ingest.base import IngestError
from groww_pulse.ingest.pipeline import default_window, make_adapter, run_ingest
from groww_pulse.llm.client import LLMClient, LLMError, Usage
from groww_pulse.privacy.audit import Finding, audit_database, audit_fixtures, audit_outputs
from groww_pulse.publish.mcp_client import PublishError, Target
from groww_pulse.publish.pipeline import PublishReport, publish_week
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
    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )


def _settings(ctx: typer.Context, *, required: bool = True) -> Settings:
    path = ctx.obj["config_dir"] / "settings.toml"
    if not required and not path.exists():
        return Settings()
    return load_settings(path)


def _fail(message: str) -> NoReturn:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code=1)


def _load_env() -> None:
    load_dotenv(Path.cwd() / ".env", override=False)


def _today(settings: Settings) -> date:
    return datetime.now(ZoneInfo(settings.window.timezone)).date()


@contextmanager
def _database(settings: Settings) -> Iterator[sqlite3.Connection]:
    paths = settings.paths
    with closing(connect(paths.db_path, paths.data_dir / "backups")) as conn:
        yield conn


def _make_llm(model: str) -> LLMClient:
    """Build the Claude client. Tests replace this with a recorded-response fake."""
    return LLMClient(model)


def _llm(settings: Settings) -> LLMClient:
    _load_env()
    llm = _make_llm(settings.llm.model)
    llm.check()  # fail fast on credentials or a retired model (CLS-12, CLS-13)
    return llm


def _usage(usage: Usage) -> None:
    typer.echo(f"Claude usage: {usage.summary()}")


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
)


@app.command()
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
) -> None:
    """Assign analysis-corpus reviews to the approved themes with Claude."""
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
            )
            with conn:
                set_meta(conn, "last_classify_usage", json.dumps(llm.usage.as_dict()))
    except AnalysisErrors as exc:
        _fail(str(exc))
    _print_classify(stats)
    _usage(llm.usage)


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
def compose(ctx: typer.Context, week: WeekOption = None) -> None:
    """Rank themes, pick quotes, write and validate the weekly note."""
    try:
        settings = _settings(ctx)
        today = _today(settings)
        target = parse_week(week, today)
        llm = _llm(settings)
        with _database(settings) as conn:
            report = compose_week(conn, llm, settings, week=target, today=today)
    except AnalysisErrors as exc:
        _fail(str(exc))
    _print_compose(report)
    _usage(llm.usage)
    if report.outcome.status != "validated":
        raise typer.Exit(code=1)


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
    _print_publish(report)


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
def run(
    ctx: typer.Context,
    week: WeekOption = None,
    until: Annotated[Stage | None, typer.Option("--until", help="Stop after this stage.")] = None,
    dry_run: DryRunOption = False,
) -> None:
    """Run the whole pipeline for one week: ingest, classify, compose, publish."""
    ctx.invoke(ingest, ctx=ctx, since=None, until=None, source=None)
    if until == Stage.ingest:
        return
    try:
        settings = _settings(ctx)
        today = _today(settings)
        target = parse_week(week, today)
    except AnalysisErrors as exc:
        _fail(str(exc))
    ctx.invoke(classify, ctx=ctx, allow_large=False, no_wait=False)
    if until == Stage.classify:
        return
    ctx.invoke(compose, ctx=ctx, week=target.label)
    if until == Stage.validate:
        if dry_run:
            typer.echo("Dry run: no MCP calls were made.")
        return
    ctx.invoke(publish, ctx=ctx, week=target.label, dry_run=dry_run, force_new_draft=False)


@themes_app.command("discover")
def themes_discover(
    ctx: typer.Context,
    sample_size: Annotated[
        int | None, typer.Option("--sample-size", help="Reviews to sample (default 400).")
    ] = None,
    seed: Annotated[int, typer.Option("--seed", help="Sampling seed.")] = 7,
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite an existing themes.proposed.yaml.")
    ] = False,
) -> None:
    """Propose 3-5 themes from a sample of reviews (writes themes.proposed.yaml)."""
    path = ctx.obj["config_dir"] / "themes.proposed.yaml"
    if path.exists() and not force:
        _fail(f"{path} already exists (it may hold your edits). Use --force to replace it.")
    try:
        settings = _settings(ctx)
        llm = _llm(settings)
        with _database(settings) as conn:
            today = _today(settings)
            proposal = discover(
                conn, llm, settings, today=today, sample_size=sample_size, seed=seed
            )
        write_proposal(path, proposal, today)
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
    _usage(llm.usage)
    typer.echo(f"Review and edit {path}, then run `pulse themes approve`.")


@themes_app.command("approve")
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
                _fail("No approved taxonomy yet. Run `pulse themes discover`, then approve.")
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
                _fail("No approved taxonomy yet. Run `pulse themes discover`, then approve.")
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
            _fail("No approved taxonomy yet. Run `pulse themes discover`, then approve.")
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
    _usage(llm.usage)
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
