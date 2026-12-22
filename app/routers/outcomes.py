"""Record contact outcomes. Outcomes are persisted and survive restarts."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_tenant
from ..db import get_session
from ..logging_conf import get_logger, mbr_ref
from ..models import AuditEvent, GoldenMember, Outcome
from ..schemas import OutcomeIn, OutcomeOut

router = APIRouter(tags=["outcomes"])
log = get_logger()


@router.post(
    "/members/{mbr_id}/outcomes",
    response_model=OutcomeOut,
    status_code=status.HTTP_201_CREATED,
)
def record_outcome(
    mbr_id: str,
    body: OutcomeIn,
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> OutcomeOut:
    member = session.execute(
        select(GoldenMember).where(
            GoldenMember.tenant_id == tenant_id, GoldenMember.mbr_id == mbr_id
        )
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="member not found")

    contacted_at = body.contacted_at or datetime.now(timezone.utc)
    if contacted_at.tzinfo is None:
        contacted_at = contacted_at.replace(tzinfo=timezone.utc)

    outcome = Outcome(
        tenant_id=tenant_id,
        mbr_id=mbr_id,
        outcome=body.outcome,
        channel=body.channel,
        notes=body.notes,
        contacted_at=contacted_at,
    )
    session.add(outcome)

    # Advance the golden record's last-contact state when this is newer, so
    # the worklist reflects the outreach. This survives export replays: the
    # content hash is unchanged, so a re-ingest of the same snapshot won't
    # overwrite a locally recorded, newer contact.
    current = member.last_contact_at
    if current is not None and current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if current is None or contacted_at >= current:
        member.last_contact_at = contacted_at
        member.last_contact_outcome = body.outcome

    session.add(
        AuditEvent(
            tenant_id=tenant_id, action="outcome_recorded",
            mbr_ref=mbr_ref(mbr_id), detail={"outcome": body.outcome},
        )
    )
    session.commit()
    session.refresh(outcome)

    log.info(
        "outcome_recorded",
        tenant=tenant_id, member=mbr_ref(mbr_id), outcome=body.outcome,
    )
    return OutcomeOut(
        id=outcome.id, mbr_id=mbr_id, outcome=outcome.outcome,
        channel=outcome.channel, notes=outcome.notes,
        contacted_at=outcome.contacted_at, recorded_at=outcome.recorded_at,
    )


@router.get("/members/{mbr_id}/outcomes", response_model=list[OutcomeOut])
def list_outcomes(
    mbr_id: str,
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> list[OutcomeOut]:
    rows = session.execute(
        select(Outcome)
        .where(Outcome.tenant_id == tenant_id, Outcome.mbr_id == mbr_id)
        .order_by(Outcome.contacted_at.desc())
    ).scalars().all()
    return [
        OutcomeOut(
            id=o.id, mbr_id=o.mbr_id, outcome=o.outcome, channel=o.channel,
            notes=o.notes, contacted_at=o.contacted_at, recorded_at=o.recorded_at,
        )
        for o in rows
    ]
