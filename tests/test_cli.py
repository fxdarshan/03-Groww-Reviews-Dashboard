"""Phase 0 smoke tests for the `pulse` command-line interface."""

from pathlib import Path

from typer.testing import CliRunner

from groww_pulse import __version__
from groww_pulse.cli import app

runner = CliRunner()


def test_help_lists_every_command():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("ingest", "audit", "themes", "classify", "compose", "publish", "run"):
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


def test_publish_without_a_composed_week_fails_clearly(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSE_MCP_TOKEN", "test-token-" + "x" * 32)  # mcp.example.toml names it
    config = tmp_path / "config"
    config.mkdir()
    data = (tmp_path / "data").as_posix()
    (config / "settings.toml").write_text(
        f'[paths]\ndata_dir = "{data}"\ndb_path = "{data}/pulse.db"\nout_dir = "{data}/out"\n'
        '[publish]\ndraft_recipient = "pulse@example.com"\n',
        encoding="utf-8",
    )
    (config / "mcp.toml").write_text(
        (Path(__file__).parents[1] / "config" / "mcp.example.toml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    result = runner.invoke(
        app, ["--config-dir", str(config), "publish", "--week", "2026-W48", "--dry-run"]
    )
    assert result.exit_code == 1
    assert "run `pulse compose --week 2026-W48` first" in result.output
