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
from ..schemas import OutcomeHistoryOut, OutcomeIn, OutcomeOut, RecordedOutcomeOut

router = APIRouter(tags=["outcomes"])
log = get_logger()


def _get_member(session: Session, tenant_id: str, mbr_id: str) -> GoldenMember:
    member = session.execute(
        select(GoldenMember).where(
            GoldenMember.tenant_id == tenant_id, GoldenMember.mbr_id == mbr_id
        )
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="member not found")
    return member


def _contact_flags(member: GoldenMember) -> dict:
    return {
        "contactable": not member.do_not_contact,
        "do_not_contact": member.do_not_contact,
        "dnc_reason": member.dnc_reason,
    }


@router.post(
    "/members/{mbr_id}/outcomes",
    response_model=RecordedOutcomeOut,
    status_code=status.HTTP_201_CREATED,
)
def record_outcome(
    mbr_id: str,
    body: OutcomeIn,
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> RecordedOutcomeOut:
    """Save a contact outcome.

    Accepted for do-not-contact members too, because contact that already
    happened must be on record. The response flags them.
    """
    member = _get_member(session, tenant_id, mbr_id)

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
    return RecordedOutcomeOut(
        id=outcome.id, mbr_id=mbr_id, outcome=outcome.outcome,
        channel=outcome.channel, notes=outcome.notes,
        contacted_at=outcome.contacted_at, recorded_at=outcome.recorded_at,
        **_contact_flags(member),
    )


@router.get("/members/{mbr_id}/outcomes", response_model=OutcomeHistoryOut)
def list_outcomes(
    mbr_id: str,
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> OutcomeHistoryOut:
    """Outcome history, newest first, with the member's contact status."""
    member = _get_member(session, tenant_id, mbr_id)
    rows = session.execute(
        select(Outcome)
        .where(Outcome.tenant_id == tenant_id, Outcome.mbr_id == mbr_id)
        .order_by(Outcome.contacted_at.desc())
    ).scalars().all()
    return OutcomeHistoryOut(
        mbr_id=mbr_id,
        **_contact_flags(member),
        outcomes=[
            OutcomeOut(
                id=o.id, mbr_id=o.mbr_id, outcome=o.outcome, channel=o.channel,
                notes=o.notes, contacted_at=o.contacted_at, recorded_at=o.recorded_at,
            )
            for o in rows
        ],
    )
