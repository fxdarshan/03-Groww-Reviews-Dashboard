"""`pulse site`: the page for the web. Synthetic data, stub MCP servers."""

from __future__ import annotations

import json
import re
import subprocess

import pytest

import groww_pulse.cli as cli
from groww_pulse.privacy.audit import audit_outputs
from groww_pulse.site import public_text, render_site
from tests.test_run import Project, project  # noqa: F401 (fixture)


def page_data(page: str) -> dict:
    return json.loads(re.search(r"const D=(.*);\n", page)[1])


def test_site_holds_the_pulse_and_anonymous_reviews(project: Project):  # noqa: F811
    assert project.run().exit_code == 0
    result = project.run(command="site")
    assert result.exit_code == 0, result.output
    page = (project.out.parent / "site.html").read_text(encoding="utf-8")
    data = page_data(page)
    pulse = data["weeks"][-1]["pulse"]
    assert data["weeks"][-1]["label"] == project.week.label
    assert [len(pulse[k]) for k in ("themes", "quotes", "actions")] == [3, 3, 3]
    assert all(line["id"] for k in ("themes", "quotes", "actions") for line in pulse[k])
    assert pulse["doc"] and pulse["words"] <= 250
    assert sum(sum(w["stars"]) for w in data["weeks"]) >= len(data["reviews"]) > 0
    for key in project.manifest()["quote_review_keys"]:
        assert key not in page
    flagged = [f.location for f in audit_outputs(project.out.parent)[1]]
    assert not any(name.endswith("site.html") for name in flagged), flagged


def test_site_without_a_database_fails_cleanly(project: Project):  # noqa: F811
    result = project.run(command="site")
    assert result.exit_code == 1 and "pulse ingest" in result.output


def test_PII_05_text_that_may_name_someone_is_left_out():
    assert public_text("The chart is slow every single morning") is not None
    assert public_text("Regards, Testname Sampleson") is None
    assert public_text("Mail me at someone@example.com today") is None
    assert public_text("neha and 2 more never replied to my chat") is None
    assert public_text("mr sampleson closed my ticket without a fix") is None
    assert public_text("Complaint 12345678 is still open after a week") is None
    assert public_text("My number is [redacted] please call") is None


def test_review_text_cannot_break_out_of_the_page():
    page = render_site({"reviews": ["</script><script>alert(1)</script>\u2028"]})
    assert "</script><script>alert" not in page and "\u2028" not in page
    assert page_data(page)["reviews"][0].startswith("</script>")


def test_audit_still_flags_other_links_on_the_site_page(tmp_path):
    page = tmp_path / "site.html"
    page.write_text("const DOC='https://docs.google.com/document/d/';", encoding="utf-8")
    assert audit_outputs(tmp_path) == (1, [])
    page.write_text("see https://docs.google.com/document/d/abc/edit", encoding="utf-8")
    assert len(audit_outputs(tmp_path)[1]) == 1


# --- putting it online ------------------------------------------------------------------------


def git(*args: str, cwd) -> str:
    who = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
    done = subprocess.run(["git", *who, *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.fixture
def host(project: Project, monkeypatch):  # noqa: F811
    """A bare repo standing in for GitHub, set as site_repo."""
    for key in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{key}_NAME", "Test")
        monkeypatch.setenv(f"{key}_EMAIL", "test@example.com")
    seed, bare = project.root / "seed", project.root / "host.git"
    (seed / "docs").mkdir(parents=True)
    (seed / "docs" / "index.html").write_text("old", encoding="utf-8")
    (seed / "README.md").write_text("keep me", encoding="utf-8")
    git("init", "-qb", "main", cwd=seed)
    git("add", "-A", cwd=seed)
    git("commit", "-qm", "start", cwd=seed)
    git("clone", "-q", "--bare", str(seed), str(bare), cwd=project.root)
    settings = project.config / "settings.toml"
    text = settings.read_text(encoding="utf-8") + f'site_repo = "{bare.as_posix()}"\n'
    settings.write_text(text, encoding="utf-8")
    return bare


def test_a_published_run_updates_the_web_page_once(project: Project, host):  # noqa: F811
    result = project.run()
    assert result.exit_code == 0 and "Web page: updated online" in result.output
    assert project.week.label in git("show", "main:docs/index.html", cwd=host)
    assert git("show", "main:README.md", cwd=host) == "keep me"
    assert git("show", "--name-only", "--format=", "main", cwd=host) == "docs/index.html"
    again = project.run("--publish", command="site")
    assert again.exit_code == 0 and "already up to date" in again.output
    assert git("rev-list", "--count", "main", cwd=host) == "2"


def test_a_page_that_fails_the_audit_never_goes_online(
    project: Project,  # noqa: F811
    host,
    monkeypatch,
):
    monkeypatch.setattr(cli, "render_site", lambda _data: "write to someone@example.com")
    result = project.run()
    assert result.exit_code == 0 and "failed the privacy audit" in result.output
    assert "someone@" not in result.output
    assert git("show", "main:docs/index.html", cwd=host) == "old"


def test_an_unreachable_host_never_fails_a_published_run(project: Project, host):  # noqa: F811
    host.rename(host.with_name("gone.git"))
    result = project.run()
    assert result.exit_code == 0 and "web page wasn't updated" in result.output
    assert project.run("--publish", command="site").exit_code == 1


def test_site_publish_needs_a_repo(project: Project):  # noqa: F811
    result = project.run("--publish", command="site")
    assert result.exit_code == 1 and "site_repo" in result.output
