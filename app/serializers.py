"""Helpers to turn ORM rows into API response models."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Claim, GoldenMember
from .schemas import MemberOut


def recent_claims_for(session: Session, tenant_id: str, mbr_id: str) -> list[dict]:
    rows = session.execute(
        select(Claim)
        .where(Claim.tenant_id == tenant_id, Claim.mbr_id == mbr_id)
        .order_by(Claim.service_date.desc())
    ).scalars().all()
    return [
        {
            "code": c.code,
            "service_date": c.service_date,
            "received_date": c.received_date,
            "note": c.note,
        }
        for c in rows
    ]


def member_to_out(
    session: Session, m: GoldenMember, *, with_claims: bool = True
) -> MemberOut:
    return MemberOut(
        mbr_id=m.mbr_id,
        first_name=m.first_name,
        last_name=m.last_name,
        sex=m.sex,
        birth_year=m.birth_year,
        preferred_language=m.preferred_language,
        phone=m.phone_normalized or m.phone_raw,
        phone_valid=m.phone_valid,
        care_manager=m.care_manager,
        risk_tier=m.risk_tier,
        open_gaps=m.open_gaps or [],
        last_contact_at=m.last_contact_at,
        last_contact_outcome=m.last_contact_outcome,
        recent_claims=(
            recent_claims_for(session, m.tenant_id, m.mbr_id) if with_claims else []
        ),
        contactable=not m.do_not_contact,
        do_not_contact=m.do_not_contact,
        dnc_reason=m.dnc_reason,
        snapshot_date=m.snapshot_date,
        updated_at=m.updated_at,
    )
