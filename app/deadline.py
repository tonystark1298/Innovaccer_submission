"""Measure-year deadline: the as-of date, days left, and the score boost.

Kept apart from ``priority.py`` so the base score, and the ``/worklist`` that
uses it, stay exactly as they were.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from .config import Settings

BOOST_PER_GAP = 5.0      # extra points per open care gap
BOOST_WINDOW_DAYS = 30   # applies when strictly fewer days than this are left


@dataclass(frozen=True)
class Deadline:
    as_of: date
    now: datetime  # the instant contact staleness is measured from
    measure_year_end: date
    days_left: int
    boost_active: bool

    def boost(self, open_gaps: list[str] | None) -> float:
        return BOOST_PER_GAP * len(open_gaps or []) if self.boost_active else 0.0


def resolve_deadline(settings: Settings, now: datetime | None = None) -> Deadline:
    """Work out the deadline from settings.

    With no ``as_of_date`` configured, the as-of date is the current date in
    the plan's timezone. With no ``measure_year_end``, it is 31 December of the
    as-of year, so the boost turns itself off on 1 January.
    """
    tz = ZoneInfo(settings.plan_timezone)
    if settings.as_of_date is not None:
        as_of = settings.as_of_date
        now = datetime.combine(as_of, time.max, tzinfo=tz).astimezone(timezone.utc)
    else:
        now = now or datetime.now(timezone.utc)
        as_of = now.astimezone(tz).date()

    year_end = settings.measure_year_end or date(as_of.year, 12, 31)
    days_left = (year_end - as_of).days
    return Deadline(
        as_of=as_of,
        now=now,
        measure_year_end=year_end,
        days_left=days_left,
        # The last day itself (0 left) still counts; a year already over doesn't.
        boost_active=(
            settings.deadline_boost_enabled and 0 <= days_left < BOOST_WINDOW_DAYS
        ),
    )
