"""`pulse site`: the interactive dashboard as one HTML file, ready to put online.

`web/site.html` is the page; this module fills in its data. Unlike `dashboard.html` the page
shows the text of detailed reviews, so every text must pass the PII lint and the name check.
A review that fails either keeps its stars and theme but loses its text. Review keys never
leave the database. The output goes to `out/`, which git ignores.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any

from groww_pulse.analyze.corpus import is_eligible
from groww_pulse.analyze.trends import load_trends, version_key
from groww_pulse.config import Settings
from groww_pulse.privacy.scrub import REDACTED, lint, name_hits
from groww_pulse.store.analysis import ActiveTaxonomy

PLACEHOLDER = "/*DATA*/null"
NO_THEME, NOT_LABELLED = -1, -2

_THEME = re.compile(
    r"^\d\. \*\*(?P<name>.+?)\*\* — (?P<share>\d+)% \((?P<change>.*?)\) · ★(?P<stars>[\d.]+)"
    r"(?P<spike> · spike)?\s*\n\s+_(?P<summary>.+)_\s*$",
    re.MULTILINE,
)
_QUOTE = re.compile(r"^- (?P<text>“.+) — ★(?P<stars>\d), Play Store", re.MULTILINE)
_ACTION = re.compile(r"^\d\. \*\*(?P<title>.+?)\*\* — (?P<why>.+)$", re.MULTILINE)


# Extra caution for a page anyone can open: titles and common first names in any case, and
# ticket-length numbers. Losing a harmless text is fine here, showing a name is not.
_TITLED = re.compile(r"\b(?:mr|mrs|ms|miss|shri|smt)\b\.?\s+[a-z]{2,}", re.IGNORECASE)
_TICKET = re.compile(r"\d{7,}")
_FIRST_NAMES = frozenset(
    """abhishek ajay akash amit anil anjali ankit ankur arjun arun ashok darshan deepak dinesh
    divya ganesh gaurav harish imran karan kavita kiran krishna lalit mahesh manish manoj
    mohammad mohammed mohd mukesh naveen neha nikhil nitin pankaj pooja pramod praveen prakash
    priya priyanka rahul raj rajesh raju rakesh ramesh ravi rohan rohit sachin sandeep sanjay
    santosh sarah saurabh shreya shubham sneha sumit sunil suresh swati vijay vikas vikram
    vinod vishal vivek kumar patel patil sharma singh verma yadav gupta reddy""".split()  # noqa: SIM905
)
_WORD = re.compile(r"[a-z]+")


class SiteError(Exception):
    """The page can't be built from what is stored."""


def public_text(text: str) -> str | None:
    """The review text, or None when it may identify someone."""
    if lint(text) or name_hits(text) or REDACTED in text:
        return None
    if _TITLED.search(text) or _TICKET.search(text):
        return None
    if _FIRST_NAMES.intersection(_WORD.findall(text.lower())):
        return None
    return text


def read_pulse(folder: Path, theme_of: dict[str, str | None]) -> dict[str, Any] | None:
    """The saved note of one week, or None when there isn't a validated one."""
    note, manifest = folder / "pulse.md", folder / "manifest.json"
    if not (note.is_file() and manifest.is_file()):
        return None
    meta = json.loads(manifest.read_text(encoding="utf-8"))
    if meta.get("status") not in ("validated", "published"):
        return None
    text = note.read_text(encoding="utf-8")
    themes_part, _, rest = text.partition("## What users said")
    quotes_part, _, actions_part = rest.partition("## Action ideas")
    themes = [m.groupdict() for m in _THEME.finditer(themes_part)]
    quotes = [m.groupdict() for m in _QUOTE.finditer(quotes_part)]
    actions = [m.groupdict() for m in _ACTION.finditer(actions_part)]
    if not (len(themes) == len(quotes) == len(actions) == 3):
        raise SiteError(f"{note} doesn't have 3 themes, 3 quotes and 3 actions.")
    for theme, theme_id in zip(themes, meta["top_themes"], strict=True):
        theme["id"] = theme_id
    for quote, key in zip(quotes, meta["quote_review_keys"], strict=True):
        quote["id"] = theme_of.get(key)
    for action, theme_id in zip(actions, meta.get("action_themes") or [None] * 3, strict=True):
        action["id"] = theme_id
    publish = meta.get("publish") or {}
    return {
        "themes": themes,
        "quotes": quotes,
        "actions": actions,
        "words": meta["word_count"],
        "doc": publish.get("doc_id") if meta["status"] == "published" else None,
    }


def site_data(
    conn: sqlite3.Connection, taxonomy: ActiveTaxonomy | None, settings: Settings, today: date
) -> dict[str, Any]:
    trends = load_trends(conn, taxonomy, settings, today)
    ids = [t.id for t in taxonomy.themes] if taxonomy else []
    rows = conn.execute(
        "SELECT r.review_key, r.review_date, r.rating, r.app_version, r.text, r.language, "
        "a.review_key IS NOT NULL, a.theme_id FROM reviews r "
        "LEFT JOIN assignments a ON a.review_key = r.review_key AND a.taxonomy_ver = ? "
        "WHERE r.review_date BETWEEN ? AND ? ORDER BY r.review_date DESC, r.review_key",
        (
            taxonomy.version if taxonomy else -1,
            trends.weeks[0].week.start.isoformat(),
            trends.weeks[-1].week.end.isoformat(),
        ),
    ).fetchall()
    week_at = {w.week.start: i for i, w in enumerate(trends.weeks)}
    stars = [[0] * 5 for _ in trends.weeks]
    versions: dict[str, list[list[int]]] = {}
    detailed: list[list[Any]] = []
    theme_of: dict[str, str | None] = {}
    for key, day, rating, version, text, language, labelled, theme_id in rows:
        when = date.fromisoformat(day)
        week = week_at[date.fromordinal(when.toordinal() - when.weekday())]
        stars[week][rating - 1] += 1
        if version:
            cells = versions.setdefault(version, [[0, 0] for _ in trends.weeks])
            cells[week][0] += 1
            cells[week][1] += rating <= 2
        if is_eligible(text, language, settings.analysis):
            theme = NOT_LABELLED
            if labelled:
                theme = ids.index(theme_id) if theme_id in ids else NO_THEME
                theme_of[key] = theme_id
            detailed.append([day, week, rating, version or "", theme, public_text(text)])
    weeks = []
    for i, point in enumerate(trends.weeks):
        label = point.week.label
        weeks.append(
            {
                "label": label,
                "start": point.week.start.isoformat(),
                "end": point.week.end.isoformat(),
                "stars": stars[i],
                "pulse": read_pulse(settings.paths.out_dir / label, theme_of),
            }
        )
    return {
        "updated": today.isoformat(),
        "weeks": weeks,
        "themes": [{"id": t.id, "name": t.name, "about": t.description} for t in taxonomy.themes]
        if taxonomy
        else [],
        "versions": sorted(versions.items(), key=lambda v: version_key(v[0]), reverse=True),
        "reviews": detailed,
    }


def render_site(data: dict[str, Any]) -> str:
    page = resources.files("groww_pulse").joinpath("web/site.html").read_text(encoding="utf-8")
    if page.count(PLACEHOLDER) != 1:
        raise SiteError("web/site.html has no single place for the data.")
    # "<" is escaped so that no review text can close the script or open a tag.
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    blob = blob.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return page.replace(PLACEHOLDER, blob)
