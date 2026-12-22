"""Member lookup, search, and the prioritized worklist."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_tenant
from ..config import get_settings
from ..db import get_session
from ..models import GoldenMember
from ..priority import score_member
from ..schemas import MemberOut, WorklistItem
from ..serializers import member_to_out

router = APIRouter(tags=["members"])


@router.get("/members/{mbr_id}", response_model=MemberOut)
def get_member(
    mbr_id: str,
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> MemberOut:
    m = session.execute(
        select(GoldenMember).where(
            GoldenMember.tenant_id == tenant_id, GoldenMember.mbr_id == mbr_id
        )
    ).scalar_one_or_none()
    if m is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="member not found")
    return member_to_out(session, m)


@router.get("/members", response_model=list[MemberOut])
def search_members(
    care_manager: str | None = Query(default=None, description="Filter by care manager"),
    contactable_only: bool = Query(
        default=False, description="Exclude do-not-contact members"
    ),
    limit: int = Query(default=100, le=1000),
    offset: int = Query(default=0, ge=0),
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> list[MemberOut]:
    """Search members, optionally filtered by care manager.

    Do-not-contact members are *flagged* (``contactable=false`` + reason) in
    the results, not silently dropped, unless ``contactable_only=true``.
    """
    stmt = select(GoldenMember).where(GoldenMember.tenant_id == tenant_id)
    if care_manager:
        stmt = stmt.where(GoldenMember.care_manager == care_manager)
    if contactable_only:
        stmt = stmt.where(GoldenMember.do_not_contact.is_(False))
    stmt = stmt.order_by(GoldenMember.mbr_id).limit(limit).offset(offset)
    rows = session.execute(stmt).scalars().all()
    return [member_to_out(session, m, with_claims=False) for m in rows]


@router.get("/worklist", response_model=list[WorklistItem])
def worklist(
    care_manager: str = Query(..., description="Care manager to build the worklist for"),
    limit: int = Query(default=50, le=500),
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> list[WorklistItem]:
    """Prioritized outreach list for one care manager.

    Members who must not be contacted (deceased / opted-out) are excluded
    entirely — they never appear on a worklist.
    """
    stale_days = get_settings().stale_contact_days
    rows = session.execute(
        select(GoldenMember).where(
            GoldenMember.tenant_id == tenant_id,
            GoldenMember.care_manager == care_manager,
            GoldenMember.do_not_contact.is_(False),
        )
    ).scalars().all()

    items: list[WorklistItem] = []
    for m in rows:
        score, reasons, days = score_member(
            risk_tier=m.risk_tier,
            open_gaps=m.open_gaps,
            last_contact_at=m.last_contact_at,
            last_contact_outcome=m.last_contact_outcome,
            stale_days=stale_days,
        )
        items.append(
            WorklistItem(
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
            )
        )
    items.sort(key=lambda i: (i.priority_score, i.mbr_id), reverse=True)
    return items[:limit]
