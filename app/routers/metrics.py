"""Prometheus-style /metrics endpoint (stretch).

Exposes operational counters only — aggregate counts and per-tenant gauges
with the tenant as a label. No member-identifying data is emitted.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_session
from ..models import Claim, DeadLetter, GoldenMember, IngestJob, IngestRun, Outcome

router = APIRouter(tags=["metrics"])


@router.get("/metrics")
def metrics(session: Session = Depends(get_session)) -> Response:
    lines: list[str] = []

    def gauge(name: str, help_: str, rows: list[tuple[str, int]]):
        lines.append(f"# HELP {name} {help_}")
        lines.append(f"# TYPE {name} gauge")
        for tenant, value in rows:
            lines.append(f'{name}{{tenant="{tenant}"}} {value}')

    def per_tenant(model) -> list[tuple[str, int]]:
        return [
            (t, c)
            for t, c in session.execute(
                select(model.tenant_id, func.count()).group_by(model.tenant_id)
            ).all()
        ]

    gauge("quillon_members_total", "Golden members per tenant", per_tenant(GoldenMember))
    gauge(
        "quillon_members_do_not_contact",
        "Do-not-contact members per tenant",
        [
            (t, c)
            for t, c in session.execute(
                select(GoldenMember.tenant_id, func.count())
                .where(GoldenMember.do_not_contact.is_(True))
                .group_by(GoldenMember.tenant_id)
            ).all()
        ],
    )
    gauge("quillon_claims_total", "Claims per tenant", per_tenant(Claim))
    gauge("quillon_outcomes_total", "Recorded outcomes per tenant", per_tenant(Outcome))
    gauge("quillon_ingest_runs_total", "Ingest runs per tenant", per_tenant(IngestRun))
    gauge("quillon_dead_letters_total", "Dead-letter rows per tenant", per_tenant(DeadLetter))

    name = "quillon_ingest_jobs"
    lines.append(f"# HELP {name} Queued ingest jobs per tenant and status")
    lines.append(f"# TYPE {name} gauge")
    for tenant, status, n in session.execute(
        select(IngestJob.tenant_id, IngestJob.status, func.count())
        .group_by(IngestJob.tenant_id, IngestJob.status)
    ).all():
        lines.append(f'{name}{{tenant="{tenant}",status="{status}"}} {n}')

    return Response(content="\n".join(lines) + "\n", media_type="text/plain")
