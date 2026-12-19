"""Phase 5: the weekly `pulse run`, its lock, its logs and every failure path.

Covers OPS-01..08 and the failure table in architecture §11. Everything is synthetic: the
Claude API is FakeLLM and the MCP servers are the in-memory stubs from test_publish.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

import groww_pulse.cli as cli
import groww_pulse.compose.pipeline as compose_pipeline
from groww_pulse.analyze.discover import approve
from groww_pulse.compose.pipeline import parse_week, write_together
from groww_pulse.llm.client import LLMError, Refused
from groww_pulse.lock import LockBusy, run_lock
from groww_pulse.publish import mcp_client
from groww_pulse.runlog import Session
from groww_pulse.store.db import connect
from tests.conftest import SALT, write_csv
from tests.llm_fakes import KEYWORDS, FakeLLM
from tests.test_compose import sentence
from tests.test_publish import Stub, mcp_config
from tests.test_themes_classify import write_themes

ROOT = Path(__file__).resolve().parents[1]
MARKER = "needs work"  # in every synthetic review; must never reach the console or logs


@dataclass
class Project:
    root: Path
    week: Any
    stub: Stub
    llms: list[FakeLLM] = field(default_factory=list)
    make_llm: Any = FakeLLM

    @property
    def config(self) -> Path:
        return self.root / "config"

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def out(self) -> Path:
        return self.root / "out" / self.week.label

    def run(self, *args: str, command: str = "run"):
        return CliRunner().invoke(cli.app, ["--config-dir", str(self.config), command, *args])

    def manifest(self) -> dict[str, Any]:
        return json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))

    def log(self) -> list[dict[str, Any]]:
        lines = (self.data / "logs" / "runs.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    @property
    def llm_calls(self) -> int:
        return sum(len(llm.calls) for llm in self.llms)


def toml_mcp() -> str:
    """The stub mapping as config/mcp.toml text."""
    config = mcp_config()
    lines = []
    for name, server in config.servers.items():
        lines += [f"[servers.{name}]", 'transport = "http"', f'url = "{server.url}"']
    for op, binding in config.tools.items():
        lines += [f'[tools."{op}"]', f'server = "{binding.server}"', f'tool = "{binding.tool}"']
    return "\n".join(lines) + "\n"


@pytest.fixture
def project(tmp_path, monkeypatch) -> Project:
    week = parse_week(None, datetime.now(ZoneInfo("Asia/Kolkata")).date())
    rows: list[dict[str, Any]] = []
    for back in range(4):
        start = week.start - timedelta(days=7 * back)
        for (_, words), count in zip(KEYWORDS.items(), (12, 9, 6, 4), strict=True):
            for i in range(count):
                rows.append(
                    {
                        "review_id": f"syn-{len(rows)}",
                        "rating": str(1 + i % 5),
                        "title": "",
                        "text": sentence(10, f"The {words[0]} part {MARKER}."),
                        "date": (start + timedelta(days=i % 7)).isoformat(),
                        "app_version": "5.12.3",
                    }
                )
    rows[0]["date"] = week.end.isoformat()
    write_csv(tmp_path / "imports" / "reviews.csv", rows)

    p = Project(tmp_path, week, Stub())
    p.config.mkdir()
    base = tmp_path.as_posix()
    (p.config / "settings.toml").write_text(
        f'[ingest]\nsource = "file"\nimports_dir = "{base}/imports"\n'
        f'[paths]\ndata_dir = "{base}/data"\ndb_path = "{base}/data/pulse.db"\n'
        f'out_dir = "{base}/out"\n[publish]\ndraft_recipient = "pulse@example.com"\n',
        encoding="utf-8",
    )
    (p.config / "mcp.toml").write_text(toml_mcp(), encoding="utf-8")
    write_themes(p.config / "themes.proposed.yaml")
    conn = connect(p.data / "pulse.db")
    approve(conn, p.config / "themes.proposed.yaml", p.config / "themes.yaml")
    conn.close()

    def make(_model: str) -> FakeLLM:
        p.llms.append(p.make_llm())
        return p.llms[-1]

    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setenv("PULSE_SALT", SALT)
    monkeypatch.setattr(cli, "_load_env", lambda: None)
    monkeypatch.setattr(cli, "_make_llm", make)
    monkeypatch.setattr(cli, "_mcp_targets", lambda: p.stub.targets)
    monkeypatch.setattr(mcp_client.anyio, "sleep", instant)
    return p


# --- the whole run ---------------------------------------------------------------------------


def test_full_run_publishes_and_prints_one_summary_line(project):
    result = project.run()
    assert result.exit_code == 0, result.output
    assert project.stub.names() == ["search_documents", "create_document", "create_draft"]
    summary = [x for x in result.output.splitlines() if x.startswith("Run summary:")]
    assert len(summary) == 1 and result.output.rstrip().endswith(summary[0])
    assert f"{project.week.label} published in" in summary[0]
    for part in ("ingest ", "classify ", "compose ", "publish ", "31 reviews", "LLM "):
        assert part in summary[0]
    assert "doc created, draft created" in summary[0]

    m = project.manifest()
    assert m["status"] == "published"
    assert [x["stage"] for x in m["llm"]] == ["classify", "compose"]
    assert all(x["input_tokens"] > 0 and x["cost_usd"] is not None for x in m["llm"])


def test_run_log_has_counts_ids_and_timings_but_no_text(project):
    project.run()
    events = project.log()
    assert len({e["session"] for e in events}) == 1
    ends = {e["stage"]: e for e in events if e["event"] == "end"}
    assert list(ends) == ["ingest", "classify", "compose", "publish", "run"]
    assert all(e["status"] == "ok" and e["seconds"] >= 0 for e in ends.values())
    assert ends["ingest"]["inserted"] == 124
    assert ends["publish"]["doc_id"] and ends["publish"]["draft_id"]
    assert ends["run"]["outcome"] == "published"
    raw = (project.data / "logs" / "runs.jsonl").read_text(encoding="utf-8")
    assert MARKER not in raw and "@" not in raw


def test_OPS_08_published_week_is_not_redone(project):
    project.run()
    before, calls = project.manifest(), project.llm_calls
    project.stub.calls.clear()
    result = project.run()
    assert result.exit_code == 0 and "already published; nothing to do" in result.output
    assert project.stub.calls == [] and project.llm_calls == calls
    assert project.manifest() == before


def test_recompose_updates_the_same_doc(project):
    project.run()
    project.stub.calls.clear()
    result = project.run("--recompose")
    assert result.exit_code == 0, result.output
    assert project.stub.names() == ["update_document"]
    assert len(project.stub.docs) == 1 and len(project.stub.drafts) == 1


def test_validated_note_is_published_as_is(project):
    assert project.run("--until", "validate").exit_code == 0
    note, calls = (project.out / "pulse.md").read_text(encoding="utf-8"), project.llm_calls
    result = project.run()
    assert result.exit_code == 0, result.output
    assert project.llm_calls == calls  # the note a person checked is the one published
    assert next(iter(project.stub.docs.values()))["content"] == note


# --- the failure table (architecture §11): nothing is published ---------------------------------


def failed(project, result, where: str) -> None:
    assert result.exit_code == 1, result.output
    assert f"FAILED at {where}" in result.output
    assert MARKER not in result.output
    assert project.stub.drafts == {}
    end = project.log()[-1]
    assert end["stage"] == "run" and end["status"] == "failed" and end["error"]


def test_OPS_02_missing_import_stops_before_any_llm_call(project):
    (project.root / "imports" / "reviews.csv").unlink()
    result = project.run()
    failed(project, result, "ingest")
    assert project.llm_calls == 0 and project.stub.calls == []


def test_OPS_02_old_export_stops_before_any_llm_call(project):
    path = project.root / "imports" / "reviews.csv"
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(
        "\n".join([lines[0], *(x for x in lines[1:] if x.split(",")[4] < str(project.week.start))]),
        encoding="utf-8",
    )
    result = project.run()
    assert result.exit_code == 1 and "isn't fully ingested" in result.output
    assert project.llm_calls == 0 and project.stub.calls == []


@pytest.mark.parametrize("salt", ["", "another-salt-0123456789abcdef"])
def test_missing_or_changed_salt_fails_at_ingest(project, monkeypatch, salt):
    if salt:
        assert project.run("--until", "ingest").exit_code == 0
    monkeypatch.setenv("PULSE_SALT", salt)
    failed(project, project.run(), "ingest")


def test_too_many_reviews_to_classify(project):
    with (project.config / "settings.toml").open("a", encoding="utf-8") as fh:
        fh.write("[llm]\nmax_reviews_per_run = 5\n")
    result = project.run()
    failed(project, result, "classify")
    assert "--allow-large" in result.output and project.llm_calls == 0


def test_llm_rate_limit_or_5xx_fails_the_run_and_a_rerun_recovers(project):
    class Down(FakeLLM):
        def call(self, **kwargs):
            raise LLMError("Claude API error 529 after 4 retries. Nothing was lost; re-run later.")

    project.make_llm = Down
    failed(project, project.run(), "classify")
    project.make_llm = FakeLLM
    assert project.run().exit_code == 0


def test_llm_refusal_during_compose(project):
    project.make_llm = lambda: FakeLLM(compose_replies=[Refused("declined")] * 3)
    failed(project, project.run(), "compose")
    assert not (project.out / "pulse.md").exists()
    assert project.manifest()["status"] == "failed"


def test_validation_failure_publishes_nothing_and_keeps_the_draft(project):
    from tests.llm_fakes import auto_compose

    def wordy(user: str):
        note = auto_compose(user)
        note.themes[0].summary = "far too many words " * 10
        return note

    project.make_llm = lambda: FakeLLM(compose_replies=[wordy] * 3)
    result = project.run()
    failed(project, result, "compose")
    assert (project.out / "draft.json").exists() and not (project.out / "pulse.md").exists()
    assert project.stub.calls == []


def test_docs_failure_makes_no_draft_and_rerun_reuses_the_note(project):
    project.stub.fail["create_document"] = ["503 unavailable"] * 4
    failed(project, project.run(), "publish")
    assert "create_draft" not in project.stub.names()
    calls = project.llm_calls
    result = project.run()
    assert result.exit_code == 0, result.output
    assert project.llm_calls == calls and len(project.stub.drafts) == 1


def test_gmail_failure_keeps_the_doc_and_rerun_adds_only_the_draft(project):
    project.stub.fail["create_draft"] = ["invalid recipient someone@example.com"]
    failed(project, project.run(), "publish")
    doc_id = project.manifest()["publish"]["doc_id"]
    assert doc_id and project.manifest()["status"] == "validated"
    raw = (project.data / "logs" / "runs.jsonl").read_text(encoding="utf-8")
    assert "someone@example.com" not in raw  # server messages are scrubbed in the log
    assert project.run().exit_code == 0
    assert list(project.stub.docs) == [doc_id] and len(project.stub.drafts) == 1


def test_publish_settings_are_checked_before_any_paid_call(project):
    (project.config / "mcp.toml").unlink()
    result = project.run()
    failed(project, result, "start")
    assert project.llms == [] and "ingest" not in {e["stage"] for e in project.log()}


def test_CLS_08_unfinished_batch_never_reaches_compose(project):
    with (project.config / "settings.toml").open("a", encoding="utf-8") as fh:
        fh.write("[llm]\nsync_threshold = 0\nbatch_wait_minutes = 0\n")
    project.make_llm = lambda: FakeLLM(pending_polls=99)
    result = project.run()
    assert result.exit_code == cli.TRY_LATER, result.output
    assert "not finished at" in result.output and not project.out.exists()


# --- clock, disk and lock --------------------------------------------------------------------


def test_RNK_09_wrong_clock_warns(project):
    project.run("--until", "ingest")
    conn = sqlite3.connect(project.data / "pulse.db")
    with conn:
        conn.execute(
            "UPDATE reviews SET review_date = '2999-01-01', review_key = 'x' WHERE rowid = 1"
        )
    conn.close()
    assert "Check this machine's clock" in project.run("--until", "ingest").output


def test_OPS_06_full_disk_keeps_the_previous_files_together(tmp_path, monkeypatch):
    files = [tmp_path / n for n in ("pulse.md", "pulse.html", "manifest.json")]
    write_together({f: "old" for f in files})
    real = Path.write_text

    def full(self, *args, **kwargs):
        if self.name.startswith("manifest"):
            raise OSError(28, "No space left on device")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", full)
    with pytest.raises(OSError):
        write_together({f: "new" for f in files})
    assert [f.read_text(encoding="utf-8") for f in files] == ["old"] * 3
    assert sorted(tmp_path.iterdir()) == sorted(files)  # no .partial left


def test_OPS_06_full_disk_fails_the_run_cleanly(project, monkeypatch):
    def full(_files):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(compose_pipeline, "write_together", full)
    result = project.run()
    failed(project, result, "compose")
    assert "No space left on device" in result.output and project.stub.calls == []


def test_OPS_04_locked_database_fails_the_run_cleanly(project, monkeypatch):
    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(cli, "run_ingest", locked)
    result = project.run()
    failed(project, result, "ingest")
    assert "database is locked" in result.output


@pytest.mark.parametrize("command", ["run", "ingest", "classify", "compose", "publish"])
def test_OPS_03_second_command_exits_without_changes(project, command):
    with run_lock(project.data / ".lock", "run"):
        result = project.run(command=command)
    assert result.exit_code == cli.TRY_LATER
    assert "already running (`pulse run`" in result.output
    assert project.llms == [] and project.stub.calls == []
    assert not (project.data / "logs").exists()


def test_OPS_03_lock_is_free_again_after_success_and_failure(tmp_path):
    path = tmp_path / ".lock"
    with run_lock(path, "ingest"), pytest.raises(LockBusy), run_lock(path, "run"):
        pass
    with pytest.raises(ValueError), run_lock(path, "ingest"):
        raise ValueError
    with run_lock(path, "ingest"):
        pass


def test_OPS_03_killed_process_leaves_no_stale_lock(tmp_path):
    path = tmp_path / ".lock"
    code = (
        "import sys, time; from pathlib import Path; from groww_pulse.lock import run_lock\n"
        "with run_lock(Path(sys.argv[1]), 'run'):\n    print('held', flush=True); time.sleep(60)"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert child.stdout is not None and child.stdout.readline().strip() == "held"
        with pytest.raises(LockBusy, match="pulse run"), run_lock(path, "ingest"):
            pass
    finally:
        child.kill()
        child.wait()
        child.stdout.close()
    with run_lock(path, "ingest"):
        pass


def test_unwritable_run_log_never_fails_the_run(tmp_path):
    (tmp_path / "logs").write_text("a file where the folder should be", encoding="utf-8")
    session = Session(tmp_path / "logs" / "runs.jsonl")
    session.finish(session.start("ingest"), "ok", 1.0)


# --- OPS-01: the Windows schedule ------------------------------------------------------------


@pytest.mark.skipif(os.name != "nt", reason="Windows Task Scheduler")
def test_OPS_01_schedule_script_describes_monday_0900_ist():
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
        + [str(ROOT / "scripts" / "schedule_weekly.ps1"), "-Preview"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    task = json.loads(result.stdout)
    start = datetime.fromisoformat(task["FirstRunUtc"].replace("Z", "+00:00"))
    ist = start.astimezone(ZoneInfo("Asia/Kolkata"))
    assert (ist.weekday(), ist.hour, ist.minute) == (0, 9, 0)
    assert task["StartWhenAvailable"] is True and task["MultipleInstances"] == "IgnoreNew"
    assert "run_weekly.ps1" in task["Arguments"]


def test_example_settings_need_no_weekly_export():
    example = tomllib.loads((ROOT / "config/settings.example.toml").read_text(encoding="utf-8"))
    assert example["ingest"]["source"] == "play_public"


def test_piped_windows_output_never_crashes_on_symbols():
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    code = (
        "import typer, groww_pulse.cli as c\n"
        "c.app.command('symbols')(lambda: typer.echo('\\u25b27 pts'))\n"
        "c.app(['symbols'])"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == b"?7 pts"
