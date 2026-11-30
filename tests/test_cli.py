"""Phase 0 smoke tests for the `pulse` command-line interface."""

import pytest
from typer.testing import CliRunner

from groww_pulse import __version__
from groww_pulse.cli import app

runner = CliRunner()


def test_help_lists_every_command():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("ingest", "themes", "classify", "compose", "publish", "run"):
        assert command in result.output


def test_themes_help_lists_subcommands():
    result = runner.invoke(app, ["themes", "--help"])
    assert result.exit_code == 0
    for command in ("discover", "approve", "show"):
        assert command in result.output


def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["ingest"],
        ["classify"],
        ["compose", "--week", "2026-W48"],
        ["publish", "--week", "2026-W48", "--dry-run"],
        ["run", "--until", "validate"],
        ["themes", "discover"],
        ["themes", "approve"],
        ["themes", "show"],
    ],
)
def test_stubs_fail_clearly_until_implemented(args):
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert "not implemented yet" in result.output
