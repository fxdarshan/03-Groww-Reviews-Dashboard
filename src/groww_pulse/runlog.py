"""Structured run log: one JSON line per event in `data/logs/runs.jsonl`.

Events hold counts, ids and timings, never review text. Error messages are PII-scrubbed
first, because an MCP server's reply can quote an email address. A log that can't be
written never fails the run.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from groww_pulse.privacy.scrub import scrub

log = logging.getLogger(__name__)


@dataclass
class Stage:
    name: str
    status: str = "running"  # ok | failed | crashed
    seconds: float = 0.0
    error: str | None = None
    counts: dict[str, Any] = field(default_factory=dict)


@dataclass
class Session:
    """One pulse command, with a Stage for itself and each command it runs."""

    path: Path
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    stages: list[Stage] = field(default_factory=list)
    active: list[Stage] = field(default_factory=list)
    llm: list[dict[str, Any]] = field(default_factory=list)  # usage per stage (manifest shape)

    def start(self, name: str) -> Stage:
        stage = Stage(name)
        self.stages.append(stage)
        self.active.append(stage)
        self._write("start", stage)
        return stage

    def finish(self, stage: Stage, status: str, seconds: float, error: str | None = None) -> None:
        stage.status, stage.seconds = status, round(seconds, 2)
        stage.error = scrub(error).text if error else None
        self.active.remove(stage)
        self._write("end", stage)

    def note(self, **counts: Any) -> None:
        """Attach counts or ids to the stage that is running now."""
        self.active[-1].counts.update(counts)

    def _write(self, event: str, stage: Stage) -> None:
        record: dict[str, Any] = {
            "at": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "session": self.session_id,
            "event": event,
            "stage": stage.name,
        }
        if event == "end":
            record |= {"status": stage.status, "seconds": stage.seconds, **stage.counts}
            if stage.error:
                record["error"] = stage.error
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as exc:
            log.warning("couldn't write the run log (%s)", exc.strerror or type(exc).__name__)


def duration(seconds: float) -> str:
    total = round(seconds)
    return f"{total // 60}m {total % 60:02d}s" if total >= 60 else f"{total}s"
