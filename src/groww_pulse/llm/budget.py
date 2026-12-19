"""A daily token cap kept by us, below the provider's own limit.

The count lives in `data/llm_usage.json` (numbers only), so it holds across commands and
restarts. The day is UTC. A request that could pass the cap is refused before it is sent.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from groww_pulse.llm.client import LimitReached


def _utc_day() -> str:
    return datetime.now(UTC).date().isoformat()


@dataclass
class DailyBudget:
    path: Path
    tokens: int
    today: Callable[[], str] = _utc_day

    @property
    def used(self) -> int:
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            return int(saved["tokens"]) if saved["day"] == self.today() else 0
        except FileNotFoundError:
            return 0
        except (ValueError, KeyError, TypeError):
            return self.tokens  # unreadable: fail closed for today rather than overspend

    def require(self, need: int) -> None:
        used = self.used
        if used + need > self.tokens:
            raise LimitReached(
                f"Today's token budget is used up ({used:,} of {self.tokens:,}; the next request "
                f"needs about {need:,}). It resets at 00:00 UTC (05:30 IST). Finished work is "
                "saved, so run the same command again then."
            )

    def spend(self, tokens: int) -> None:
        total = self.used + tokens
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".partial")
        tmp.write_text(json.dumps({"day": self.today(), "tokens": total}), encoding="utf-8")
        os.replace(tmp, self.path)
