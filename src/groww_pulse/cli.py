"""Command-line entry point: `pulse <command>` (architecture §11).

Phase 0 ships stubs only. Each command names the phase that implements it.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated

import typer

from groww_pulse import __version__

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


@app.command()
def ingest(since: DateOption = None, until: DateOption = None) -> None:
    """Import the Play Store export, strip PII and store reviews in SQLite."""
    _not_implemented("ingest", 1)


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
