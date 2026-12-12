"""Reference taxonomy (option C), `pulse themes check` and the synthetic eval set.

Implementation plan, Phase 3 "Theme clustering strategy". Synthetic data only.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

import groww_pulse.cli as cli
from groww_pulse.analyze.discover import TaxonomyError, approve, read_taxonomy_file
from groww_pulse.analyze.evaluate import load_labeled
from groww_pulse.analyze.reference import UNASSIGNED, check_shares, load_reference
from groww_pulse.privacy.audit import SYNTHETIC_MARKER
from groww_pulse.store.analysis import active_taxonomy, save_assignments
from groww_pulse.store.db import connect
from groww_pulse.store.models import Assignment
from tests.test_themes_classify import seed

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "config" / "themes.reference.yaml"
EVAL_SET = ROOT / "tests" / "eval" / "classify_labeled.csv"
OPTION_C = [
    "app_trading_reliability",
    "money_account",
    "customer_support",
    "charges_fees",
    "ease_of_use",
]


def counts_for(shares: dict[str | None, int]) -> Counter:
    return Counter(shares)


# --- the committed reference file --------------------------------------------------------------


def test_reference_file_is_option_c_and_approvable(tmp_path, db):
    themes = read_taxonomy_file(REFERENCE)
    assert [t.id for t in themes] == OPTION_C
    assert all(t.inclusion_rules for t in themes)
    result = approve(db, REFERENCE, tmp_path / "themes.yaml")
    assert result.changed and result.version == 1
    written = yaml.safe_load((tmp_path / "themes.yaml").read_text(encoding="utf-8"))
    assert "reference" not in written  # shares never leak into the approved taxonomy


def test_reference_shares_cover_every_theme_and_add_up():
    ref = load_reference(REFERENCE)
    assert set(ref.shares) == set(OPTION_C)
    assert sum(ref.shares.values()) + ref.unassigned == pytest.approx(1, abs=0.02)
    assert ref.tolerance_points == 5
    assert ref.unassigned_range == (0.14, 0.20)


@pytest.mark.parametrize(
    ("block", "message"),
    [
        (None, "no 'reference' block"),
        ({"shares": {"a": 0.5}, "unassigned": 0.1}, "add up to 1"),
        ({"shares": {"a": 1.5}, "unassigned": 0.0}, "between 0 and 1"),
        ({"shares": {"a": 0.8}, "unassigned": 0.2, "unassigned_range": [0.3, 0.1]}, "within"),
    ],
)
def test_invalid_reference_blocks_fail_clearly(tmp_path, block, message):
    path = tmp_path / "ref.yaml"
    data = {"themes": []} if block is None else {"reference": block}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(TaxonomyError, match=message):
        load_reference(path)


def test_missing_reference_file(tmp_path):
    with pytest.raises(TaxonomyError, match="not found"):
        load_reference(tmp_path / "nope.yaml")


# --- check_shares ------------------------------------------------------------------------------


def test_shares_within_tolerance_raise_no_flags():
    ref = load_reference(REFERENCE)
    counts = counts_for(
        {
            "app_trading_reliability": 33,
            "money_account": 22,
            "ease_of_use": 15,
            "charges_fees": 9,
            "customer_support": 5,
            None: 16,
        }
    )
    report = check_shares(ref, OPTION_C, counts)
    assert report.classified == 100
    assert not report.flagged
    reliability = report.rows[0]
    assert reliability.gap_points == pytest.approx(2)


def test_theme_far_from_reference_is_flagged_with_direction():
    ref = load_reference(REFERENCE)
    counts = counts_for(
        {
            "app_trading_reliability": 20,
            "money_account": 24,
            "ease_of_use": 14,
            "charges_fees": 10,
            "customer_support": 17,
            None: 15,
        }
    )
    flagged = {r.theme_id: r.flag for r in check_shares(ref, OPTION_C, counts).flagged}
    assert set(flagged) == {"app_trading_reliability", "customer_support"}
    assert "11 points below" in flagged["app_trading_reliability"]
    assert "10 points above" in flagged["customer_support"]


@pytest.mark.parametrize(("unassigned", "hint"), [(5, "under 14%"), (30, "over 20%")])
def test_unassigned_outside_range_is_flagged(unassigned, hint):
    ref = load_reference(REFERENCE)
    rest = 100 - unassigned
    counts = counts_for({tid: rest // 5 for tid in OPTION_C} | {None: unassigned})
    rows = {r.theme_id: r for r in check_shares(ref, OPTION_C, counts).rows}
    assert hint in (rows[UNASSIGNED].flag or "")


def test_theme_missing_from_reference_is_flagged():
    ref = load_reference(REFERENCE)
    ids = [*OPTION_C[:4], "kyc_onboarding"]
    counts = counts_for({tid: 17 for tid in ids} | {None: 15})
    flags = {r.theme_id: r.flag for r in check_shares(ref, ids, counts).rows}
    assert flags["kyc_onboarding"] == "not in the reference; compare by hand"


def test_nothing_classified_is_an_error():
    with pytest.raises(TaxonomyError, match="pulse classify"):
        check_shares(load_reference(REFERENCE), OPTION_C, Counter())


# --- CLI ---------------------------------------------------------------------------------------


def _cli_setup(tmp_path, spread: list[str | None]) -> list[str]:
    config = tmp_path / "config"
    config.mkdir()
    data = (tmp_path / "data").as_posix()
    (config / "settings.toml").write_text(
        f'[paths]\ndata_dir = "{data}"\ndb_path = "{data}/pulse.db"\nout_dir = "{data}/out"\n',
        encoding="utf-8",
    )
    (config / "themes.reference.yaml").write_text(
        REFERENCE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    conn = connect(tmp_path / "data" / "pulse.db")
    today = datetime.now(cli.ZoneInfo("Asia/Kolkata")).date()
    reviews = seed(conn, len(spread), start=today - timedelta(days=30))
    approve(conn, REFERENCE, config / "themes.yaml")
    ver = active_taxonomy(conn).version
    with conn:
        save_assignments(
            conn,
            [
                Assignment(
                    review_key=r.review_key,
                    taxonomy_ver=ver,
                    theme_id=tid,
                    model="fake",
                    prompt_ver="classify-v1",
                )
                for r, tid in zip(reviews[: len(spread)], spread, strict=True)
            ],
        )
    conn.close()
    return ["--config-dir", str(config)]


def _spread(counts: dict[str | None, int]) -> list[str | None]:
    return [tid for tid, n in counts.items() for _ in range(n)]


def test_cli_themes_check_passes_near_reference(tmp_path):
    spread = _spread(
        {
            "app_trading_reliability": 31,
            "money_account": 24,
            "ease_of_use": 14,
            "charges_fees": 10,
            "customer_support": 6,
            None: 15,
        }
    )
    base = _cli_setup(tmp_path, spread)
    result = CliRunner().invoke(cli.app, [*base, "themes", "check"])
    assert result.exit_code == 0, result.output
    assert "100 classified reviews" in result.output
    assert "All shares are within the reference tolerance." in result.output


def test_cli_themes_check_fails_on_a_gap(tmp_path):
    spread = _spread(
        {
            "app_trading_reliability": 10,
            "money_account": 45,
            "ease_of_use": 14,
            "charges_fees": 10,
            "customer_support": 6,
            None: 15,
        }
    )
    base = _cli_setup(tmp_path, spread)
    result = CliRunner().invoke(cli.app, [*base, "themes", "check"])
    assert result.exit_code == 1
    assert "21 points below" in result.output and "21 points above" in result.output
    assert "2 row(s) need a look" in result.output


def test_cli_themes_check_without_taxonomy(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    data = (tmp_path / "data").as_posix()
    (config / "settings.toml").write_text(
        f'[paths]\ndata_dir = "{data}"\ndb_path = "{data}/pulse.db"\nout_dir = "{data}/out"\n',
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        cli.app, ["--config-dir", str(config), "themes", "check", "--reference", str(REFERENCE)]
    )
    assert result.exit_code == 1 and "No approved taxonomy" in result.output


# --- synthetic eval set ------------------------------------------------------------------------


def test_eval_set_is_synthetic_and_uses_reference_ids():
    assert EVAL_SET.read_text(encoding="utf-8").startswith(SYNTHETIC_MARKER)
    labeled = load_labeled(EVAL_SET)
    assert len(labeled) >= 100
    assert len({r.id for r in labeled}) == len(labeled)
    expected = Counter(r.expected for r in labeled)
    assert set(expected) == {*OPTION_C, None}
    assert all(n >= 10 for n in expected.values())
    assert sum(r.id.startswith("rule-") for r in labeled) >= 10  # inclusion-rule overlaps
    assert all(1 <= r.rating <= 5 for r in labeled)
