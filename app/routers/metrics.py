"""Prometheus-style /metrics endpoint (stretch).

Aggregate counts only, no member-identifying data. It needs a tenant token
and returns that tenant's numbers, so plans can't see each other's volumes.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import require_tenant
from ..db import get_session
from ..models import Claim, DeadLetter, GoldenMember, IngestJob, IngestRun, Outcome

router = APIRouter(tags=["metrics"])


@router.get("/metrics")
def metrics(
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> Response:
    lines: list[str] = []

    def gauge(name: str, help_: str, value: int):
        lines.append(f"# HELP {name} {help_}")
        lines.append(f"# TYPE {name} gauge")
        lines.append(f'{name}{{tenant="{tenant_id}"}} {value}')

    def count(model, *where) -> int:
        return session.execute(
            select(func.count()).select_from(model)
            .where(model.tenant_id == tenant_id, *where)
        ).scalar_one()

    gauge("quillon_members_total", "Golden members", count(GoldenMember))
    gauge(
        "quillon_members_do_not_contact", "Do-not-contact members",
        count(GoldenMember, GoldenMember.do_not_contact.is_(True)),
    )
    gauge("quillon_claims_total", "Claims", count(Claim))
    gauge("quillon_outcomes_total", "Recorded outcomes", count(Outcome))
    gauge("quillon_ingest_runs_total", "Ingest runs", count(IngestRun))
    gauge("quillon_dead_letters_total", "Dead-letter rows", count(DeadLetter))

    name = "quillon_ingest_jobs"
    lines.append(f"# HELP {name} Queued ingest jobs by status")
    lines.append(f"# TYPE {name} gauge")
    for status, n in session.execute(
        select(IngestJob.status, func.count())
        .where(IngestJob.tenant_id == tenant_id)
        .group_by(IngestJob.status)
    ).all():
        lines.append(f'{name}{{tenant="{tenant_id}",status="{status}"}} {n}')

    return Response(content="\n".join(lines) + "\n", media_type="text/plain")
