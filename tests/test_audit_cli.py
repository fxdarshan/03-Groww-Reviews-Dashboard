"""`pulse ingest` and `pulse audit` through the CLI."""

from pathlib import Path

from typer.testing import CliRunner

from groww_pulse.cli import app
from tests.conftest import FIXTURE, SALT, row, write_csv

runner = CliRunner()


def _config(tmp_path: Path) -> Path:
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    (config / "settings.toml").write_text(
        f"""
[ingest]
imports_dir = "{(tmp_path / "imports").as_posix()}"

[paths]
data_dir = "{(tmp_path / "data").as_posix()}"
out_dir = "{(tmp_path / "out").as_posix()}"
db_path = "{(tmp_path / "data" / "pulse.db").as_posix()}"
""",
        encoding="utf-8",
    )
    return config


def _invoke(tmp_path, monkeypatch, *args, salt=SALT):
    monkeypatch.chdir(tmp_path)  # so no real .env is read
    env = {"PULSE_SALT": salt} if salt else {}
    if not salt:
        monkeypatch.delenv("PULSE_SALT", raising=False)
    return runner.invoke(app, ["--config-dir", str(_config(tmp_path)), *args], env=env)


def test_ingest_command_prints_counts(tmp_path, monkeypatch):
    write_csv(tmp_path / "imports" / "export.csv", [row(date="2026-11-28")])
    result = _invoke(tmp_path, monkeypatch, "ingest", "--since", "2026-11-01")
    assert result.exit_code == 0, result.output
    assert "inserted 1" in result.output
    assert "Withdrawals" not in result.output  # counts only, never review text


def test_ingest_command_without_salt_fails(tmp_path, monkeypatch):
    write_csv(tmp_path / "imports" / "export.csv", [row()])
    result = _invoke(tmp_path, monkeypatch, "ingest", salt=None)
    assert result.exit_code == 1
    assert "PULSE_SALT" in result.output


def test_ingest_command_needs_settings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["--config-dir", str(tmp_path / "nope"), "ingest"])
    assert result.exit_code == 1
    assert "settings.example.toml" in result.output


def test_audit_clean_after_ingest(tmp_path, monkeypatch):
    write_csv(tmp_path / "imports" / "export.csv", [row(text="Call 9876543210 please")])
    _invoke(tmp_path, monkeypatch, "ingest", "--since", "2026-11-01")
    result = _invoke(tmp_path, monkeypatch, "audit", "--fixtures-dir", str(FIXTURE.parent))
    assert result.exit_code == 0, result.output
    assert "audit clean" in result.output


def test_audit_finds_pii_in_outputs_without_printing_it(tmp_path, monkeypatch):
    out = tmp_path / "out" / "2026-W48"
    out.mkdir(parents=True)
    (out / "pulse.md").write_text("Contact test.user@example.com", encoding="utf-8")
    result = _invoke(tmp_path, monkeypatch, "audit", "--fixtures-dir", str(tmp_path / "none"))
    assert result.exit_code == 1
    assert "email x1" in result.output
    assert "test.user@example.com" not in result.output


def test_PII_17_unmarked_fixture_fails_audit(tmp_path, monkeypatch):
    fixtures = tmp_path / "fixtures"
    write_csv(fixtures / "real_looking.csv", [row()])
    result = _invoke(tmp_path, monkeypatch, "audit", "--fixtures-dir", str(fixtures))
    assert result.exit_code == 1
    assert "real_looking.csv" in result.output
