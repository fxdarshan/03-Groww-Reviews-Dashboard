"""Command-line entry point: `pulse <command>` (architecture §11).

Commands not built yet exit with an error naming the phase that implements them.
"""

from __future__ import annotations

import logging
import os
from contextlib import closing
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from dotenv import load_dotenv

from groww_pulse import __version__
from groww_pulse.config import ConfigError, Settings, load_settings
from groww_pulse.ingest.base import IngestError
from groww_pulse.ingest.pipeline import make_adapter, run_ingest
from groww_pulse.privacy.audit import Finding, audit_database, audit_fixtures, audit_outputs
from groww_pulse.store.db import DatabaseError, connect, connect_readonly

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


def _not_implemented(command: str, phase: int) -> None:
    typer.echo(
        f"pulse {command}: not implemented yet (planned for Phase {phase}, "
        "see Docs/implementation-plan.md).",
        err=True,
    )
    raise typer.Exit(code=1)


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
        load_dotenv(Path.cwd() / ".env", override=False)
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
    fixtures_dir: Annotated[
        Path, typer.Option("--fixtures-dir", help="Test fixtures that must be marked synthetic.")
    ] = Path("tests/fixtures"),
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

    fixtures, unmarked = audit_fixtures(fixtures_dir)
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
    allow_large: Annotated[
        bool,
        typer.Option("--allow-large", help="Allow more than max_reviews_per_run reviews."),
    ] = False,
) -> None:
    """Assign new reviews to the approved themes with Claude."""
    _not_implemented("classify", 2)


@app.command()
def compose(week: WeekOption = None) -> None:
    """Rank themes, pick quotes, write and validate the weekly note."""
    _not_implemented("compose", 3)


@app.command()
def publish(
    week: WeekOption = None,
    dry_run: DryRunOption = False,
    force_new_draft: Annotated[
        bool,
        typer.Option("--force-new-draft", help="Create a new Gmail draft even if one exists."),
    ] = False,
) -> None:
    """Create or update the Google Doc and create the Gmail draft through MCP."""
    _not_implemented("publish", 4)


@app.command()
def run(
    week: WeekOption = None,
    until: Annotated[Stage | None, typer.Option("--until", help="Stop after this stage.")] = None,
    dry_run: DryRunOption = False,
) -> None:
    """Run the whole pipeline for one week."""
    _not_implemented("run", 5)


@themes_app.command("discover")
def themes_discover() -> None:
    """Propose 3-5 themes from a sample of reviews (writes themes.proposed.yaml)."""
    _not_implemented("themes discover", 2)


@themes_app.command("approve")
def themes_approve() -> None:
    """Validate the edited proposal and freeze it as the approved taxonomy."""
    _not_implemented("themes approve", 2)


@themes_app.command("show")
def themes_show() -> None:
    """Show the approved taxonomy."""
    _not_implemented("themes show", 2)
