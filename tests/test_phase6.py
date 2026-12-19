"""Phase 6: dashboard, living index doc and theme refresh. Synthetic data, stub MCP servers."""

from __future__ import annotations

from datetime import timedelta

from typer.testing import CliRunner

import groww_pulse.cli as cli
from groww_pulse.analyze.discover import Proposal
from groww_pulse.analyze.refresh import compare, describe
from groww_pulse.analyze.trends import load_trends, version_key
from groww_pulse.analyze.weeks import last_complete_week
from groww_pulse.config import Settings, Theme
from groww_pulse.dashboard import render_dashboard
from groww_pulse.privacy.audit import audit_outputs
from groww_pulse.publish.index import INDEX_TITLE
from groww_pulse.store.analysis import active_taxonomy, save_assignments
from groww_pulse.store.db import connect
from groww_pulse.store.models import Assignment
from tests.conftest import TODAY, make_settings
from tests.llm_fakes import FakeLLM
from tests.test_run import MARKER, Project, project  # noqa: F401 (fixture)
from tests.test_themes_classify import approved, discovery_reply, seed  # noqa: F401 (fixture)


def assign(db, rows, theme_of) -> None:
    with db:
        save_assignments(
            db,
            [
                Assignment(
                    review_key=r.review_key,
                    taxonomy_ver=1,
                    theme_id=theme_of(i),
                    model="fake",
                    prompt_ver="test",
                )
                for i, r in enumerate(rows)
            ],
        )


def enable_index(project: Project) -> None:  # noqa: F811
    path = project.config / "settings.toml"
    path.write_text(path.read_text(encoding="utf-8") + "index_doc = true\n", encoding="utf-8")


# --- dashboard -------------------------------------------------------------------------------


def test_run_writes_a_dashboard_without_review_text_or_network(project):  # noqa: F811
    result = project.run()
    assert result.exit_code == 0, result.output
    page = (project.root / "out" / "dashboard.html").read_text(encoding="utf-8")
    assert project.week.label in page and "5.12.3" in page
    assert MARKER not in page
    assert "src=" not in page and "@import" not in page and "url(" not in page
    assert page.count("<svg") >= 3 + 3  # volume, ratings, versions and at least 3 themes


def test_dashboard_audit_allows_only_the_pulse_list_links(tmp_path):
    link = "https://docs.google.com/document/d/abc-123_X/edit"
    page = tmp_path / "dashboard.html"
    page.write_text(f'<li><a href="{link}">2026-W50</a></li>', encoding="utf-8")
    assert audit_outputs(tmp_path) == (1, [])
    page.write_text(f"<p>{link}</p>", encoding="utf-8")
    assert len(audit_outputs(tmp_path)[1]) == 1


def test_partly_classified_week_is_a_gap_not_a_number(tmp_path, db, approved):  # noqa: F811
    rows = seed(db, 120)
    settings = make_settings(tmp_path)
    taxonomy = active_taxonomy(db)
    first = next(iter(taxonomy.themes)).id
    last = last_complete_week(TODAY)
    inside = [r for r in rows[:120] if r.review_date in last]
    assert len(inside) > 1
    assign(db, inside[:-1], lambda _i: first)
    trends = load_trends(db, taxonomy, settings, TODAY)
    assert trends.weeks[-1].week == last and trends.weeks[-1].themes is None
    assert last.label in trends.unclassified_weeks

    assign(db, inside[-1:], lambda _i: None)
    point = load_trends(db, taxonomy, settings, TODAY).weeks[-1]
    count, share = point.themes[first]
    assert count == len(inside) - 1 and abs(share - count / len(inside)) < 1e-9
    page = render_dashboard(load_trends(db, taxonomy, settings, TODAY), TODAY)
    assert "not classified yet" in page


def test_dashboard_before_themes_and_with_no_data(tmp_path, db):
    seed(db, 60)
    page = render_dashboard(load_trends(db, None, make_settings(tmp_path), TODAY), TODAY)
    assert "No classified weeks yet" in page and "None published yet" in page

    config = tmp_path / "empty"
    config.mkdir()
    (config / "settings.toml").write_text(
        f'[paths]\ndb_path = "{(tmp_path / "none.db").as_posix()}"\n', encoding="utf-8"
    )
    result = CliRunner().invoke(cli.app, ["--config-dir", str(config), "dashboard"])
    assert result.exit_code == 1 and "pulse ingest" in result.output


def test_versions_sort_by_number_and_text_is_escaped(tmp_path, db):
    assert version_key("18.9.0") < version_key("18.10.0") < version_key("19.0")
    seed(db, 60)
    with db:
        db.execute("UPDATE reviews SET app_version = '<b>1.0'")
    page = render_dashboard(load_trends(db, None, make_settings(tmp_path), TODAY), TODAY)
    assert "&lt;b&gt;1.0" in page and "<b>1.0" not in page


def test_dashboard_failure_never_fails_a_published_run(project, monkeypatch):  # noqa: F811
    def full_disk(_settings):
        raise OSError("disk full")

    monkeypatch.setattr(cli, "_write_dashboard", full_disk)
    result = project.run()
    assert result.exit_code == 0 and "dashboard wasn't updated" in result.output


# --- index doc -------------------------------------------------------------------------------


def test_index_is_off_by_default(project):  # noqa: F811
    assert project.run().exit_code == 0
    assert [d["title"] for d in project.stub.docs.values()] != [] and INDEX_TITLE not in {
        d["title"] for d in project.stub.docs.values()
    }


def test_index_lists_each_week_once_and_keeps_its_doc(project):  # noqa: F811
    enable_index(project)
    assert project.run().exit_code == 0
    found = [(i, d) for i, d in project.stub.docs.items() if d["title"] == INDEX_TITLE]
    assert len(found) == 1 and len(project.stub.drafts) == 1
    week, url = project.week.label, project.manifest()["publish"]["doc_url"]
    assert f"- [{week}]({url})" in found[0][1]["content"]

    conn = connect(project.data / "pulse.db")
    earlier = (project.week.start - timedelta(days=7)).isocalendar()
    older = f"{earlier[0]}-W{earlier[1]:02d}"
    with conn:
        for n, status in enumerate(("published", "published", "failed")):
            conn.execute(
                "INSERT INTO runs VALUES (?, ?, ?, NULL, ?, NULL, '{}', ?)",
                (f"old-{n}", older, status, f"https://docs.example/old{n}", f"2026-01-0{n + 1}"),
            )
    conn.close()
    result = project.run(command="index")
    assert result.exit_code == 0 and "updated with 2 week(s)" in result.output
    content = project.stub.docs[found[0][0]]["content"]
    assert content.index(week) < content.index(older) and content.count(older) == 1
    assert "old1" in content  # the latest published run of that week
    assert len([d for d in project.stub.docs.values() if d["title"] == INDEX_TITLE]) == 1


def test_index_failure_leaves_the_week_published(project):  # noqa: F811
    enable_index(project)
    create = project.stub.fail.setdefault("update_document", [])
    assert project.run().exit_code == 0
    create += ["boom"] * 5
    result = project.run("--force-new-draft", command="publish")
    # The week's own doc fails here, which is a real failure.
    assert result.exit_code == 1
    create.clear()
    conn = connect(project.data / "pulse.db")
    with conn:
        conn.execute("UPDATE meta SET value = 'gone' WHERE key = 'index_doc_id'")
    conn.close()
    project.stub.fail["create_document"] = ["boom"] * 5
    result = project.run(command="publish")
    assert result.exit_code == 0 and "pulse index" in result.output
    assert project.manifest()["status"] == "published"


def test_index_needs_a_published_week_and_dry_run_calls_nothing(project):  # noqa: F811
    assert "No published pulse" in project.run(command="index").output
    assert project.run().exit_code == 0
    before = len(project.stub.calls)
    result = project.run("--dry-run", command="index")
    assert result.exit_code == 0 and len(project.stub.calls) == before


# --- theme refresh ---------------------------------------------------------------------------


def proposal(groups: dict[str, list[str]]) -> Proposal:
    themes = [Theme(id=t, name=t.title(), description=t) for t in groups]
    sizes = {t: len(k) for t, k in groups.items()}
    return Proposal(themes, sum(sizes.values()), 100, sizes, "fake", "test", groups)


def test_refresh_compares_by_reviews_not_names(db, approved):  # noqa: F811
    rows = seed(db, 60)[:60]
    ids = [t.id for t in active_taxonomy(db).themes]
    assign(db, rows[:40], lambda i: ids[i // 10] if i < 30 else None)
    keys = [r.review_key for r in rows]

    renamed = compare(
        db,
        active_taxonomy(db),
        proposal({f"renamed_{n}": keys[n * 10 : n * 10 + 10] for n in range(3)}),
    )
    assert [t.current_id for t in renamed.themes] == ids[:3]
    assert renamed.missing == ids[3:]

    new = compare(
        db,
        active_taxonomy(db),
        proposal({"one": keys[:5], "two": keys[5:10], "topic": keys[30:40], "fresh": keys[40:50]}),
    )
    assert new.merged == {ids[0]: ["one", "two"]}
    assert new.themes[2].current_id is None and new.themes[2].unassigned == 10
    text = "\n".join(describe(new))
    assert "NEW" in text and "too few classified" in text and "split across one, two" in text


def test_refresh_command_changes_nothing_until_approval(project):  # noqa: F811
    assert project.run("--until", "classify").exit_code == 0
    project.make_llm = lambda: FakeLLM(discovery=discovery_reply())
    before = (project.config / "themes.yaml").read_text(encoding="utf-8")
    args = ["--config-dir", str(project.config), "themes", "refresh"]
    blocked = CliRunner().invoke(cli.app, args)
    assert blocked.exit_code == 1 and "--force" in blocked.output
    result = CliRunner().invoke(cli.app, [*args, "--force"])
    assert result.exit_code == 0, result.output
    assert "Compared with approved taxonomy v1" in result.output
    written = (project.config / "themes.proposed.yaml").read_text(encoding="utf-8")
    assert "# Compared with approved taxonomy v1" in written and MARKER not in written
    assert (project.config / "themes.yaml").read_text(encoding="utf-8") == before


def test_discovery_sample_fits_each_provider():
    assert Settings().llm.discover_sample_size == 60
    paid = Settings.model_validate({"llm": {"provider": "anthropic"}})
    assert paid.llm.discover_sample_size == 400
