"""Theme discovery and the human approval gate (architecture §8.1).

`discover` asks Claude for 3-5 themes from a rating-balanced sample of the analysis
corpus and writes them to `config/themes.proposed.yaml`. A person reviews and edits that
file, then `approve` freezes it: a new `taxonomy_ver` in the database and a copy in
`config/themes.yaml`. The pipeline always reads the approved version from the database
(THM-05), so editing a YAML file changes nothing until it is approved.
"""

from __future__ import annotations

import os
import random
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError

from groww_pulse.analyze.corpus import CorpusReview, load_corpus
from groww_pulse.config import Settings, Taxonomy, Theme
from groww_pulse.ingest.pipeline import default_window
from groww_pulse.llm.client import LLMClient
from groww_pulse.llm.prompts import DISCOVER, review_lines
from groww_pulse.store.analysis import active_taxonomy, save_taxonomy

MIN_CORPUS = 50
RATINGS = (1, 2, 3, 4, 5)


class TaxonomyError(Exception):
    """Discovery or approval can't go ahead. Messages never include review text."""


# --- structured output -----------------------------------------------------------------------


class ProposedTheme(BaseModel):
    theme_id: str
    name: str
    description: str
    inclusion_rules: list[str]
    example_ids: list[str]


class DiscoveryResult(BaseModel):
    themes: list[ProposedTheme] = Field(min_length=3, max_length=5)  # THM-01, THM-02


# --- discovery -------------------------------------------------------------------------------


@dataclass
class Proposal:
    themes: list[Theme]
    sample_size: int
    corpus_size: int
    coverage: dict[str, int]  # theme_id -> sample reviews the model put in it
    model: str
    prompt_ver: str
    groups: dict[str, list[str]] = field(default_factory=dict)  # theme_id -> review_keys

    @property
    def unassigned(self) -> int:
        return self.sample_size - sum(self.coverage.values())


def stratified_sample(corpus: list[CorpusReview], size: int, seed: int) -> list[CorpusReview]:
    """Up to `size` reviews, as even across star ratings as the corpus allows."""
    rng = random.Random(seed)
    pools: dict[int, list[CorpusReview]] = defaultdict(list)
    for review in corpus:
        pools[review.rating].append(review)
    for pool in pools.values():
        rng.shuffle(pool)

    quota = dict.fromkeys(RATINGS, 0)
    remaining = min(size, len(corpus))
    while remaining:
        open_ratings = [r for r in RATINGS if quota[r] < len(pools[r])]
        share = max(1, remaining // len(open_ratings))
        for rating in open_ratings:
            take = min(share, len(pools[rating]) - quota[rating], remaining)
            quota[rating] += take
            remaining -= take
            if not remaining:
                break
    sample = [review for r in RATINGS for review in pools[r][: quota[r]]]
    rng.shuffle(sample)
    return sample


def discover(
    conn: sqlite3.Connection,
    llm: LLMClient,
    settings: Settings,
    *,
    today: date,
    sample_size: int | None = None,
    seed: int = 7,
) -> Proposal:
    since, until = default_window(today, settings.window.corpus_weeks)
    corpus = load_corpus(conn, since, until, settings.analysis)
    if len(corpus) < MIN_CORPUS:
        raise TaxonomyError(
            f"Only {len(corpus)} reviews in {since}..{until} pass the analysis filter "
            f"(at least {MIN_CORPUS} needed). Run `pulse ingest` first."
        )
    sample = stratified_sample(corpus, sample_size or settings.llm.discover_sample_size, seed)
    ids = {f"s{i:03d}": review for i, review in enumerate(sample, 1)}
    user = f"A sample of {len(sample)} reviews, balanced by star rating:\n" + review_lines(
        (sid, r.rating, r.text) for sid, r in ids.items()
    )
    result = llm.call(
        system=DISCOVER.system,
        user=user,
        schema=DiscoveryResult,
        effort="high",
        max_tokens=32_000,
    )
    themes = _to_themes(result)

    groups: dict[str, list[str]] = defaultdict(list)
    seen: set[str] = set()
    for proposed in result.themes:
        for sid in proposed.example_ids:
            if sid in ids and sid not in seen:  # unknown or repeated ids don't count
                seen.add(sid)
                groups[proposed.theme_id].append(ids[sid].review_key)
    return Proposal(
        themes=themes,
        sample_size=len(sample),
        corpus_size=len(corpus),
        coverage={t.id: len(groups[t.id]) for t in themes},
        model=llm.model,
        prompt_ver=DISCOVER.version,
        groups=dict(groups),
    )


def _to_themes(result: DiscoveryResult) -> list[Theme]:
    """Check the proposal against the taxonomy rules a second time (THM-01..03)."""
    try:
        taxonomy = Taxonomy(
            themes=[
                Theme(
                    id=t.theme_id,
                    name=t.name,
                    description=t.description,
                    inclusion_rules=t.inclusion_rules,
                )
                for t in result.themes
            ]
        )
    except ValidationError as exc:
        problems = sorted({_describe(e) for e in exc.errors()})
        raise TaxonomyError(
            "Discovery returned an invalid taxonomy: " + "; ".join(problems)
        ) from None
    return taxonomy.themes


def write_proposal(path: Path, proposal: Proposal, today: date, notes: Sequence[str] = ()) -> None:
    lines = [
        f"# Theme proposal from `pulse themes discover` on {today}.",
        f"# Sample: {proposal.sample_size} of {proposal.corpus_size} eligible reviews, "
        f"balanced by star rating. Model {proposal.model}, prompt {proposal.prompt_ver}.",
        "# Rough coverage of the sample (from the model's own grouping):",
    ]
    for theme in proposal.themes:
        lines.append(f"#   {theme.id}: {_share(proposal.coverage[theme.id], proposal.sample_size)}")
    lines.append(f"#   unassigned: {_share(proposal.unassigned, proposal.sample_size)}")
    if notes:
        lines += ["#", *(f"# {note}" for note in notes)]
    lines += [
        "#",
        "# Review and edit (3-5 themes; keep ids lowercase_snake_case), then run",
        "# `pulse themes approve`. Merge themes that overlap.",
        "",
    ]
    body = yaml.safe_dump(
        {"themes": [t.model_dump() for t in proposal.themes]},
        sort_keys=False,
        allow_unicode=True,
        width=88,
    )
    _write_atomic(path, "\n".join(lines) + body)


def _share(count: int, total: int) -> str:
    return f"{count} ({count / total:.0%})" if total else str(count)


# --- approval --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Approval:
    version: int
    changed: bool
    themes: list[Theme]


def read_taxonomy_file(path: Path) -> list[Theme]:
    """Parse and validate a proposal or taxonomy file (THM-01..03)."""
    if not path.exists():
        raise TaxonomyError(f"{path} not found. Run `pulse themes discover` first.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise TaxonomyError(f"{path} isn't valid YAML{where}.") from None
    if not isinstance(data, dict):
        raise TaxonomyError(f"{path} must be a mapping with a 'themes' list.")
    data.pop("taxonomy_ver", None)  # approve assigns the version
    data.pop("reference", None)  # reference shares are for `pulse themes check` only
    try:
        return Taxonomy.model_validate(data).themes
    except ValidationError as exc:
        problems = sorted({_describe(e) for e in exc.errors()})
        raise TaxonomyError(f"{path} is invalid: " + "; ".join(problems)) from None


def approve(conn: sqlite3.Connection, proposal_path: Path, themes_path: Path) -> Approval:
    themes = read_taxonomy_file(proposal_path)
    current = active_taxonomy(conn)
    if current is not None and _same(current.themes, themes):
        if not themes_path.exists():
            write_taxonomy_file(themes_path, current.version, current.themes)
        return Approval(current.version, False, current.themes)

    tmp = themes_path.with_suffix(".yaml.tmp")
    with conn:
        version = save_taxonomy(conn, themes)
        write_taxonomy_file(tmp, version, themes)
    os.replace(tmp, themes_path)
    return Approval(version, True, themes)


def write_taxonomy_file(path: Path, version: int, themes: list[Theme]) -> None:
    header = (
        f"# Approved taxonomy, version {version}, written by `pulse themes approve`.\n"
        "# The pipeline reads the approved version from the database. To change themes,\n"
        "# edit config/themes.proposed.yaml and run `pulse themes approve` again.\n\n"
    )
    body = yaml.safe_dump(
        {"taxonomy_ver": version, "themes": [t.model_dump() for t in themes]},
        sort_keys=False,
        allow_unicode=True,
        width=88,
    )
    _write_atomic(path, header + body)


def file_differs(conn: sqlite3.Connection, themes_path: Path) -> bool:
    """True when config/themes.yaml doesn't match the approved version (THM-05)."""
    current = active_taxonomy(conn)
    if current is None or not themes_path.exists():
        return False
    try:
        return not _same(read_taxonomy_file(themes_path), current.themes)
    except TaxonomyError:
        return True


def _same(a: list[Theme], b: list[Theme]) -> bool:
    return [t.model_dump() for t in a] == [t.model_dump() for t in b]


def _describe(error: dict) -> str:
    loc = ".".join(str(p) for p in error["loc"]) or "themes"
    return f"{loc}: {error['msg']}"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".partial")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
