"""`pulse audit`: check stored data and outputs for PII, and fixtures for the synthetic marker.

Findings name a location (a short review-key prefix or a file path) and the kinds of PII
found, never the matched text, so the report itself is safe to share.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from groww_pulse.privacy.scrub import lint
from groww_pulse.store.db import iter_review_texts

OUTPUT_SUFFIXES = (".md", ".html", ".txt", ".json", ".eml")
FIXTURE_SUFFIXES = (".csv",)
SYNTHETIC_MARKER = "# SYNTHETIC"
# The link to our own published Doc, which `publish` saves in manifest.json (PII-20).
_OWN_DOC_LINK = re.compile(
    r'"doc_url": "https://docs\.google\.com/document/d/[\w-]+/edit(?:\?usp=[\w-]+)?"'
)


@dataclass(frozen=True)
class Finding:
    location: str
    kinds: Counter[str]


def audit_database(conn: sqlite3.Connection) -> tuple[int, list[Finding]]:
    """Lint every stored title and text. Returns (rows checked, findings)."""
    checked = 0
    findings: list[Finding] = []
    for key, title, text in iter_review_texts(conn):
        checked += 1
        kinds = Counter(h.kind for h in lint(title) + lint(text))
        if kinds:
            findings.append(Finding(f"review {key[:12]}", kinds))
    return checked, findings


def audit_outputs(out_dir: Path) -> tuple[int, list[Finding]]:
    """Lint every text output file under `out_dir`. Returns (files checked, findings)."""
    if not out_dir.is_dir():
        return 0, []
    checked = 0
    findings: list[Finding] = []
    for path in sorted(out_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in OUTPUT_SUFFIXES:
            continue
        checked += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.name == "manifest.json":
            text = _OWN_DOC_LINK.sub('"doc_url": null', text)
        kinds = Counter(h.kind for h in lint(text))
        if kinds:
            findings.append(Finding(path.as_posix(), kinds))
    return checked, findings


def audit_fixtures(fixtures_dir: Path) -> tuple[int, list[str]]:
    """Every CSV fixture must start with the `# SYNTHETIC` marker (edge case PII-17)."""
    if not fixtures_dir.is_dir():
        return 0, []
    checked = 0
    unmarked: list[str] = []
    for path in sorted(fixtures_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in FIXTURE_SUFFIXES:
            continue
        checked += 1
        with path.open(encoding="utf-8-sig", errors="replace") as f:
            first_line = f.readline()
        if not first_line.startswith(SYNTHETIC_MARKER):
            unmarked.append(path.as_posix())
    return checked, unmarked
