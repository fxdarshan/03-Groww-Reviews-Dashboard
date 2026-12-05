"""`pulse eval classify`: score the classifier on a labeled set (implementation plan, Phase 2).

The labeled set is a CSV with columns `id, rating, text, expected_theme`. An empty
`expected_theme` means the review should stay unassigned. Lines starting with `#` at the
top are comments; the committed set starts with `# SYNTHETIC`. Nothing is written to
the database.
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from groww_pulse.analyze.classify import Item, Tally, classify_items
from groww_pulse.llm.client import LLMClient
from groww_pulse.llm.prompts import classify_prompt
from groww_pulse.store.analysis import ActiveTaxonomy

UNASSIGNED = "(none)"


class EvalError(Exception):
    pass


@dataclass(frozen=True)
class LabeledReview:
    id: str
    rating: int
    text: str
    expected: str | None


@dataclass
class EvalReport:
    taxonomy_ver: int
    themes: list[str]
    total: int = 0
    correct: int = 0
    failed: int = 0
    confusion: Counter[tuple[str, str]] = field(default_factory=Counter)

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0

    @property
    def predicted_unassigned(self) -> int:
        return sum(n for (_, pred), n in self.confusion.items() if pred == UNASSIGNED)

    @property
    def unassigned_rate(self) -> float:
        return self.predicted_unassigned / self.total if self.total else 0.0

    def recall(self, theme: str) -> float:
        row = sum(n for (exp, _), n in self.confusion.items() if exp == theme)
        return self.confusion[(theme, theme)] / row if row else 0.0

    def precision(self, theme: str) -> float:
        col = sum(n for (_, pred), n in self.confusion.items() if pred == theme)
        return self.confusion[(theme, theme)] / col if col else 0.0

    def table(self) -> str:
        """Confusion table: rows are expected themes, columns predicted ones (THM-04)."""
        labels = [*self.themes, UNASSIGNED]
        width = max(len(label) for label in labels) + 2
        header = "expected \\ predicted".ljust(width) + "".join(
            f"{i:>5}" for i in range(1, len(labels) + 1)
        )
        lines = [header]
        for exp in labels:
            cells = "".join(f"{self.confusion[(exp, pred)]:>5}" for pred in labels)
            lines.append(exp.ljust(width) + cells)
        lines.append("")
        lines += [f"  {i} = {label}" for i, label in enumerate(labels, 1)]
        return "\n".join(lines)


def load_labeled(path: Path) -> list[LabeledReview]:
    if not path.exists():
        raise EvalError(f"{path} not found.")
    text = path.read_text(encoding="utf-8-sig")
    body = "".join(line for line in io.StringIO(text) if not line.startswith("#"))
    rows = list(csv.DictReader(io.StringIO(body)))
    needed = {"id", "rating", "text", "expected_theme"}
    if not rows or not needed <= set(rows[0]):
        raise EvalError(f"{path} needs the columns {', '.join(sorted(needed))}.")
    return [
        LabeledReview(
            row["id"].strip(),
            int(row["rating"]),
            row["text"].strip(),
            row["expected_theme"].strip() or None,
        )
        for row in rows
    ]


def run_eval(
    llm: LLMClient, taxonomy: ActiveTaxonomy, labeled: list[LabeledReview], *, batch_size: int
) -> EvalReport:
    unknown = sorted({r.expected for r in labeled if r.expected and r.expected not in taxonomy.ids})
    if unknown:
        raise EvalError(
            f"The labeled set uses theme ids that aren't in taxonomy v{taxonomy.version}: "
            f"{', '.join(unknown)}. Relabel it for the approved themes."
        )
    tally = Tally()
    outcomes = classify_items(
        llm,
        classify_prompt(taxonomy.themes),
        [Item(r.id, r.rating, r.text) for r in labeled],
        batch_size=batch_size,
        theme_ids=taxonomy.ids,
        tally=tally,
    )
    report = EvalReport(taxonomy.version, [t.id for t in taxonomy.themes], failed=tally.failed)
    for review in labeled:
        outcome = outcomes.get(review.id)
        predicted = outcome.theme_id if outcome and outcome.theme_id else UNASSIGNED
        expected = review.expected or UNASSIGNED
        report.total += 1
        report.correct += predicted == expected
        report.confusion[(expected, predicted)] += 1
    return report
