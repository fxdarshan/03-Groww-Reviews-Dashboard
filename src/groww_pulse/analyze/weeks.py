"""ISO weeks in Asia/Kolkata (architecture §5.3): the pulse reports on the last complete one."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta


@dataclass(frozen=True)
class IsoWeek:
    start: date  # Monday
    end: date  # Sunday

    @property
    def label(self) -> str:
        year, week, _ = self.start.isocalendar()
        return f"{year}-W{week:02d}"

    def __contains__(self, day: object) -> bool:
        return isinstance(day, date) and self.start <= day <= self.end


def week_of(day: date) -> IsoWeek:
    start = day - timedelta(days=day.weekday())
    return IsoWeek(start, start + timedelta(days=6))


def last_complete_week(today: date) -> IsoWeek:
    """The Monday-Sunday week before the one containing `today`."""
    return week_of(today - timedelta(days=7))
