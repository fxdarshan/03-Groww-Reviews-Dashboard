"""`pulse site`: the page for the web. Synthetic data, stub MCP servers."""

from __future__ import annotations

import json
import re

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
