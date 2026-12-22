"""Record contact outcomes. Outcomes are persisted and survive restarts."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import require_tenant
from ..contact import RECORDED_REASONS, refresh_contact_status
from ..db import get_session
from ..logging_conf import get_logger, mbr_ref
from ..models import AuditEvent, GoldenMember, Outcome, OutcomeKey
from ..schemas import OutcomeHistoryOut, OutcomeIn, OutcomeOut, RecordedOutcomeOut

router = APIRouter(tags=["outcomes"])
log = get_logger()

MAX_CLOCK_SKEW = timedelta(minutes=5)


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


def _to_out(outcome: Outcome, member: GoldenMember) -> RecordedOutcomeOut:
    return RecordedOutcomeOut(
        id=outcome.id, mbr_id=outcome.mbr_id, outcome=outcome.outcome,
        channel=outcome.channel, notes=outcome.notes,
        contacted_at=outcome.contacted_at, recorded_at=outcome.recorded_at,
        **_contact_flags(member),
    )


def _find_replay(
    session: Session, tenant_id: str, key: str, request_hash: str
) -> Outcome | None:
    """The outcome already saved under this key, if any."""
    saved = session.execute(
        select(OutcomeKey).where(
            OutcomeKey.tenant_id == tenant_id, OutcomeKey.key == key
        )
    ).scalar_one_or_none()
    if saved is None:
        return None
    if saved.request_hash != request_hash:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Idempotency-Key was already used for a different request",
        )
    return session.get(Outcome, saved.outcome_id)


@router.post(
    "/members/{mbr_id}/outcomes",
    response_model=RecordedOutcomeOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"description": "Retry of an outcome that was already saved"},
        409: {"description": "Idempotency-Key reused for a different request"},
    },
)
def record_outcome(
    mbr_id: str,
    body: OutcomeIn,
    response: Response,
    idempotency_key: str | None = Header(default=None, min_length=1, max_length=200),
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> RecordedOutcomeOut:
    """Save a contact outcome.

    Accepted for do-not-contact members too, because contact that already
    happened must be on record. The response flags them.

    Retries are safe when the request has an ``Idempotency-Key`` header or a
    ``contacted_at``. With neither, two identical calls can't be told apart
    from two real contacts, so both are saved.
    """
    member = _get_member(session, tenant_id, mbr_id)

    now = datetime.now(timezone.utc)
    contacted_at = body.contacted_at or now
    if contacted_at.tzinfo is None:
        contacted_at = contacted_at.replace(tzinfo=timezone.utc)
    # Store UTC: SQLite drops the offset.
    contacted_at = contacted_at.astimezone(timezone.utc)
    if contacted_at > now + MAX_CLOCK_SKEW:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="contacted_at is in the future",
        )

    request_hash = hashlib.sha256(
        f"{mbr_id}|{body.model_dump_json()}".encode()
    ).hexdigest()
    key = None
    if idempotency_key:
        key = f"client:{idempotency_key}"
    elif body.contacted_at:
        key = f"auto:{request_hash}"

    if key and (replay := _find_replay(session, tenant_id, key, request_hash)):
        response.status_code = status.HTTP_200_OK
        return _to_out(replay, member)

    outcome = Outcome(
        tenant_id=tenant_id,
        mbr_id=mbr_id,
        outcome=body.outcome,
        channel=body.channel,
        notes=body.notes,
        contacted_at=contacted_at,
    )
    session.add(outcome)
    session.flush()
    if key:
        session.add(OutcomeKey(
            tenant_id=tenant_id, key=key, request_hash=request_hash,
            outcome_id=outcome.id,
        ))
        try:
            session.flush()
        except IntegrityError:  # the same request won the race
            session.rollback()
            replay = _find_replay(session, tenant_id, key, request_hash)
            if replay is None:
                raise
            response.status_code = status.HTTP_200_OK
            return _to_out(replay, _get_member(session, tenant_id, mbr_id))

    # The flush took the write lock. Re-read, so an ingest that finished
    # meanwhile isn't judged on old data.
    session.refresh(member)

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
    if body.outcome in RECORDED_REASONS:
        refresh_contact_status(session, member)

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
    return _to_out(outcome, member)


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
