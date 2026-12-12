"""`pulse themes check`: compare classified theme shares with the reference taxonomy.

The reference (`config/themes.reference.yaml`, implementation plan Phase 3 "Theme
clustering strategy") carries keyword-proxy shares for each theme. After `pulse classify`,
a theme more than `tolerance_points` away from its reference share, or an unassigned share
outside `unassigned_range`, points at unclear inclusion rules. The check only reads counts;
it never touches review text.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from groww_pulse.analyze.discover import TaxonomyError


class _Reference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shares: dict[str, float]
    unassigned: float = Field(ge=0, le=1)
    tolerance_points: float = Field(default=5, gt=0)
    unassigned_range: tuple[float, float] = (0.14, 0.20)

    @model_validator(mode="after")
    def _check(self) -> _Reference:
        if any(not 0 <= v <= 1 for v in self.shares.values()):
            raise ValueError("shares must be between 0 and 1")
        if abs(sum(self.shares.values()) + self.unassigned - 1) > 0.02:
            raise ValueError("shares plus unassigned must add up to 1")
        low, high = self.unassigned_range
        if not 0 <= low <= high <= 1:
            raise ValueError("unassigned_range must be [low, high] within 0..1")
        return self


@dataclass(frozen=True)
class Reference:
    shares: dict[str, float]
    unassigned: float
    tolerance_points: float
    unassigned_range: tuple[float, float]


@dataclass(frozen=True)
class ShareCheck:
    theme_id: str  # "(unassigned)" for the unassigned row
    count: int
    share: float
    reference: float | None  # None: the theme isn't in the reference
    flag: str | None  # why the row needs a look, or None

    @property
    def gap_points(self) -> float | None:
        return None if self.reference is None else (self.share - self.reference) * 100


@dataclass(frozen=True)
class CheckReport:
    classified: int
    rows: list[ShareCheck]

    @property
    def flagged(self) -> list[ShareCheck]:
        return [r for r in self.rows if r.flag]


UNASSIGNED = "(unassigned)"


def load_reference(path: Path) -> Reference:
    if not path.exists():
        raise TaxonomyError(f"{path} not found.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        raise TaxonomyError(f"{path} isn't valid YAML.") from None
    block = data.get("reference") if isinstance(data, dict) else None
    if not isinstance(block, dict):
        raise TaxonomyError(f"{path} has no 'reference' block with shares.")
    try:
        ref = _Reference.model_validate(block)
    except ValidationError as exc:
        problems = sorted({e["msg"] for e in exc.errors()})
        raise TaxonomyError(f"{path} reference block is invalid: " + "; ".join(problems)) from None
    return Reference(ref.shares, ref.unassigned, ref.tolerance_points, ref.unassigned_range)


def check_shares(reference: Reference, theme_ids: list[str], counts: Counter) -> CheckReport:
    """Compare per-theme shares of classified reviews with the reference shares."""
    classified = sum(counts.values())
    if classified == 0:
        raise TaxonomyError("No reviews are classified for this taxonomy. Run `pulse classify`.")
    tol = reference.tolerance_points / 100
    rows: list[ShareCheck] = []
    for tid in theme_ids:
        share = counts[tid] / classified
        ref = reference.shares.get(tid)
        if ref is None:
            flag = "not in the reference; compare by hand"
        elif abs(share - ref) > tol:
            direction = "above" if share > ref else "below"
            flag = (
                f"{abs(share - ref) * 100:.0f} points {direction} the reference; "
                "read 20 of its reviews before tuning the inclusion rules"
            )
        else:
            flag = None
        rows.append(ShareCheck(tid, counts[tid], share, ref, flag))
    low, high = reference.unassigned_range
    share = counts[None] / classified
    flag = None
    if share < low:
        flag = f"under {low:.0%}: themes may be absorbing vague or off-topic reviews"
    elif share > high:
        flag = f"over {high:.0%}: a topic may be missing; consider re-running discovery"
    rows.append(ShareCheck(UNASSIGNED, counts[None], share, reference.unassigned, flag))
    return CheckReport(classified, rows)
