"""Today's 20: the members to call today, ranked for the measure-year deadline.

``/worklist`` is deliberately left alone. This ranks with the same base score
and adds the deadline boost on top.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_tenant
from ..config import get_settings
from ..db import get_session
from ..deadline import resolve_deadline
from ..models import GoldenMember, Outcome
from ..priority import score_member
from ..schemas import TodayExcluded, TodayItem, TodayOut

router = APIRouter(tags=["members"])

TODAY_SIZE = 20


def _local_date(value: datetime | None, tz: ZoneInfo) -> date | None:
    if value is None:
        return None
    if value.tzinfo is None:  # SQLite drops the offset; stored values are UTC
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(tz).date()


@router.get("/worklist/today", response_model=TodayOut)
def todays_20(
    care_manager: str | None = Query(
        default=None, description="One care manager's 20; omit for the whole plan"
    ),
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> TodayOut:
    """The top 20 members to call today.

    Never includes do-not-contact members. Also leaves out members who can't or
    shouldn't be called today, and reports how many under ``excluded``: opt-out
    left blank in the export, no valid phone, or already contacted today.
    """
    settings = get_settings()
    deadline = resolve_deadline(settings)
    tz = ZoneInfo(settings.plan_timezone)

    stmt = select(GoldenMember).where(
        GoldenMember.tenant_id == tenant_id,
        GoldenMember.do_not_contact.is_(False),
    )
    if care_manager:
        stmt = stmt.where(GoldenMember.care_manager == care_manager)
    rows = session.execute(stmt).scalars().all()

    # A recorded opt-in answers the question a blank leaves open.
    opted_in = set(
        session.execute(
            select(Outcome.mbr_id).where(
                Outcome.tenant_id == tenant_id, Outcome.outcome == "opted_in"
            )
        ).scalars()
    )

    blank = bad_phone = contacted = 0
    ranked: list[tuple[float, str, dict]] = []
    for m in rows:
        if (
            settings.hold_blank_opt_out
            and not (m.outreach_opt_out_raw or "").strip()
            and m.mbr_id not in opted_in
        ):
            blank += 1
            continue
        if not m.phone_valid:
            bad_phone += 1
            continue
        if _local_date(m.last_contact_at, tz) == deadline.as_of:
            contacted += 1
            continue

        base, reasons, days = score_member(
            risk_tier=m.risk_tier,
            open_gaps=m.open_gaps,
            last_contact_at=m.last_contact_at,
            last_contact_outcome=m.last_contact_outcome,
            now=deadline.now,
            stale_days=settings.stale_contact_days,
        )
        boost = deadline.boost(m.open_gaps)
        if boost:
            reasons = [*reasons, f"deadline_{deadline.days_left}d_left"]
        score = round(base + boost, 2)
        ranked.append((score, m.mbr_id, dict(
            mbr_id=m.mbr_id,
            care_manager=m.care_manager,
            risk_tier=m.risk_tier,
            open_gaps=m.open_gaps or [],
            open_gap_count=len(m.open_gaps or []),
            last_contact_at=m.last_contact_at,
            last_contact_outcome=m.last_contact_outcome,
            days_since_contact=days,
            priority_score=score,
            reasons=reasons,
            base_score=base,
            deadline_boost=boost,
        )))

    # Same tie-break as /worklist, so equal scores order the same in both.
    ranked.sort(key=lambda r: (r[0], r[1]), reverse=True)
    return TodayOut(
        as_of=deadline.as_of,
        measure_year_end=deadline.measure_year_end,
        days_left=deadline.days_left,
        deadline_boost_active=deadline.boost_active,
        care_manager=care_manager,
        excluded=TodayExcluded(
            blank_opt_out=blank, invalid_phone=bad_phone, contacted_today=contacted
        ),
        members=[
            TodayItem(rank=i, **item)
            for i, (_, _, item) in enumerate(ranked[:TODAY_SIZE], start=1)
        ],
    )
