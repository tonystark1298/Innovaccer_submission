"""The single do-not-contact rule, applied to a stored member.

A member must not be contacted if the export says so (deceased or opted out)
or if an agent recorded it. An export can lag behind a phone call, so it never
clears what an agent recorded; only a later ``opted_in`` outcome does. That in
turn never overrides the export's own opt-out.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .merge import dnc_reason
from .models import GoldenMember, Outcome
from .normalize import normalize_opt_out

RECORDED_REASONS = {
    "opted_out": "opted_out_recorded",
    "deceased": "deceased_recorded",
    "opted_in": None,
}


def refresh_contact_status(session: Session, member: GoldenMember) -> None:
    """Recompute the flags. Pending outcomes must be flushed first."""
    _, ambiguous = normalize_opt_out(member.outreach_opt_out_raw)
    reason = dnc_reason(member.deceased_date, member.opted_out, ambiguous)
    if reason is None:
        latest = session.execute(
            select(Outcome.outcome)
            .where(
                Outcome.tenant_id == member.tenant_id,
                Outcome.mbr_id == member.mbr_id,
                Outcome.outcome.in_(RECORDED_REASONS),
            )
            .order_by(Outcome.contacted_at.desc(), Outcome.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        reason = RECORDED_REASONS.get(latest)
    member.do_not_contact = reason is not None
    member.dnc_reason = reason
