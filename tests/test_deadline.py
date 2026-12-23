"""Measure-year deadline and the per-gap boost."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from app.config import Settings
from app.deadline import resolve_deadline


def _deadline(as_of=None, *, now=None, **kw):
    return resolve_deadline(Settings(as_of_date=as_of, **kw), now=now)


@pytest.mark.parametrize(
    ("as_of", "days_left", "active"),
    [
        (date(2026, 12, 1), 30, False),   # "under 30" excludes 30 itself
        (date(2026, 12, 2), 29, True),
        (date(2026, 12, 31), 0, True),    # last day still counts
        (date(2027, 1, 1), 364, False),   # new measure year: off by itself
    ],
)
def test_boost_window(as_of, days_left, active):
    d = _deadline(as_of)
    assert (d.days_left, d.boost_active) == (days_left, active)


def test_boost_is_five_points_per_open_gap():
    d = _deadline(date(2026, 12, 16))
    assert d.boost(["COL-E", "GSD"]) == 10.0
    assert d.boost(["COL-E"]) == 5.0
    assert d.boost([]) == d.boost(None) == 0.0


def test_flag_switches_boost_off():
    d = _deadline(date(2026, 12, 16), deadline_boost_enabled=False)
    assert d.boost(["COL-E"]) == 0.0


def test_no_boost_after_a_configured_year_end():
    d = _deadline(date(2027, 1, 2), measure_year_end=date(2026, 12, 31))
    assert d.days_left == -2 and not d.boost_active


def test_default_as_of_is_today_in_the_plan_timezone():
    # 03:00 UTC on 1 January is still 31 December in Virginia.
    d = _deadline(now=datetime(2027, 1, 1, 3, tzinfo=timezone.utc))
    assert d.as_of == date(2026, 12, 31) and d.days_left == 0
