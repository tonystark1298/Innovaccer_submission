"""Priority scoring for a care manager's worklist.

Higher score = contact sooner. The score is a transparent, deterministic sum
so the ``reasons`` can be returned alongside each member.

Assumptions (documented in the README; one-line changes to tune):
  * ``risk_tier`` is treated as higher-number = higher acuity (tier 4 most
    urgent). Flip ``RISK_WEIGHT`` sign if the plan's convention is inverted.
  * "Never contacted" and stale contacts are prioritized; a member reached
    recently is deprioritized.
Members who must not be contacted (deceased / opted-out) are filtered out of
the worklist entirely by the caller, never merely reordered.
"""
from __future__ import annotations

from datetime import datetime, timezone

RISK_WEIGHT = 10.0        # per risk tier
GAP_WEIGHT = 5.0          # per open care gap
NEVER_CONTACTED = 25.0    # no outreach ever logged
STALE_MAX = 20.0          # full weight once past the stale horizon
BAD_LAST_OUTCOME = 6.0    # last attempt was wrong_number / no_answer
REACHED_RECENTLY = -8.0   # reached within the horizon -> lower priority

_BAD_OUTCOMES = {"wrong_number", "no_answer"}


def score_member(
    *,
    risk_tier: int | None,
    open_gaps: list[str] | None,
    last_contact_at: datetime | None,
    last_contact_outcome: str | None,
    now: datetime | None = None,
    stale_days: int = 60,
) -> tuple[float, list[str], int | None]:
    now = now or datetime.now(timezone.utc)
    reasons: list[str] = []
    score = 0.0

    tier = risk_tier or 0
    if tier:
        score += RISK_WEIGHT * tier
        reasons.append(f"risk_tier={tier}")

    gaps = open_gaps or []
    if gaps:
        score += GAP_WEIGHT * len(gaps)
        reasons.append(f"open_gaps={len(gaps)}")

    days_since: int | None = None
    if last_contact_at is None:
        score += NEVER_CONTACTED
        reasons.append("never_contacted")
    else:
        if last_contact_at.tzinfo is None:
            last_contact_at = last_contact_at.replace(tzinfo=timezone.utc)
        days_since = max(0, (now - last_contact_at).days)
        frac = min(1.0, days_since / stale_days) if stale_days > 0 else 1.0
        score += STALE_MAX * frac
        if days_since >= stale_days:
            reasons.append(f"stale_{days_since}d")
        if last_contact_outcome == "reached" and days_since < stale_days:
            score += REACHED_RECENTLY
            reasons.append("reached_recently")

    if last_contact_outcome in _BAD_OUTCOMES:
        score += BAD_LAST_OUTCOME
        reasons.append(f"last_{last_contact_outcome}")

    return round(score, 2), reasons, days_since
