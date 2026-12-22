"""Minimal admin/status view: ingest runs and counts (no worklist UI)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import require_tenant
from ..db import get_session
from ..models import Claim, GoldenMember, IngestJob, IngestRun, Outcome
from ..schemas import IngestRunOut, StatusOut

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/status", response_model=StatusOut)
def status_view(
    runs: int = Query(default=10, le=100),
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> StatusOut:
    def count(model) -> int:
        return session.execute(
            select(func.count()).select_from(model).where(model.tenant_id == tenant_id)
        ).scalar_one()

    member_count = count(GoldenMember)
    dnc = session.execute(
        select(func.count()).select_from(GoldenMember).where(
            GoldenMember.tenant_id == tenant_id,
            GoldenMember.do_not_contact.is_(True),
        )
    ).scalar_one()

    recent = session.execute(
        select(IngestRun)
        .where(IngestRun.tenant_id == tenant_id)
        .order_by(IngestRun.started_at.desc())
        .limit(runs)
    ).scalars().all()

    return StatusOut(
        tenant_id=tenant_id,
        member_count=member_count,
        contactable_count=member_count - dnc,
        do_not_contact_count=dnc,
        claim_count=count(Claim),
        outcome_count=count(Outcome),
        ingest_jobs={
            status: n
            for status, n in session.execute(
                select(IngestJob.status, func.count())
                .where(IngestJob.tenant_id == tenant_id)
                .group_by(IngestJob.status)
            ).all()
        },
        recent_runs=[
            IngestRunOut(
                id=r.id, source=r.source, snapshot_date=r.snapshot_date,
                members_received=r.members_received,
                members_created=r.members_created,
                members_updated=r.members_updated,
                members_unchanged=r.members_unchanged,
                claims_received=r.claims_received, claims_new=r.claims_new,
                claims_rejected=r.claims_rejected,
                rejected=r.rejected, started_at=r.started_at,
                finished_at=r.finished_at,
            )
            for r in recent
        ],
    )
