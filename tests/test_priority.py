"""Priority scoring logic."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.priority import score_member

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)


def _score(**kw):
    defaults = dict(
        risk_tier=1, open_gaps=[], last_contact_at=NOW,
        last_contact_outcome="reached", now=NOW, stale_days=60,
    )
    defaults.update(kw)
    return score_member(**defaults)


def test_higher_risk_tier_scores_higher():
    low, _, _ = _score(risk_tier=1)
    high, _, _ = _score(risk_tier=4)
    assert high > low


def test_more_open_gaps_scores_higher():
    one, _, _ = _score(open_gaps=["COL-E"])
    two, _, _ = _score(open_gaps=["COL-E", "GSD"])
    assert two > one


def test_never_contacted_boosts_and_flags():
    score, reasons, days = _score(last_contact_at=None, last_contact_outcome=None)
    assert days is None
    assert "never_contacted" in reasons
    assert score > _score(last_contact_at=NOW)[0]


def test_staleness_increases_score():
    recent, _, _ = _score(last_contact_at=NOW - timedelta(days=5))
    stale, reasons, days = _score(last_contact_at=NOW - timedelta(days=90))
    assert stale > recent
    assert days == 90 and any(r.startswith("stale_") for r in reasons)


def test_reached_recently_deprioritizes():
    reached, _, _ = _score(
        last_contact_at=NOW - timedelta(days=5), last_contact_outcome="reached"
    )
    no_answer, _, _ = _score(
        last_contact_at=NOW - timedelta(days=5), last_contact_outcome="no_answer"
    )
    assert no_answer > reached


def test_score_is_deterministic():
    assert _score(risk_tier=3, open_gaps=["A", "B"]) == _score(
        risk_tier=3, open_gaps=["A", "B"]
    )
