"""Ingest endpoint."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import jobs
from ..auth import require_tenant
from ..db import get_session
from ..ingest import run_ingest
from ..models import IngestJob
from ..schemas import IngestRequest, IngestResult, JobOut

router = APIRouter(prefix="/ingest", tags=["ingest"])


@router.post("", response_model=IngestResult)
def ingest(
    req: IngestRequest,
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> IngestResult:
    """Ingest member export pages and/or a claims feed, synchronously.

    Replaying the same payload leaves golden records unchanged.
    """
    return run_ingest(session, tenant_id, req)


@router.post("/jobs", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
def enqueue_ingest(
    req: IngestRequest,
    response: Response,
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> IngestJob:
    """Queue the same payload ``POST /ingest`` takes and return immediately.

    Poll the ``Location`` URL for the result. Returns 429 with ``Retry-After``
    when the tenant already has too many unfinished jobs.
    """
    try:
        job, _ = jobs.enqueue(session, tenant_id, req)
    except jobs.QueueFull:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail="ingest queue is full",
            headers={"Retry-After": "30"},
        )
    response.headers["Location"] = f"/ingest/jobs/{job.id}"
    return job


@router.get("/jobs", response_model=list[JobOut])
def list_jobs(
    job_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> list[IngestJob]:
    """Newest first. ``?status=dead`` lists jobs that need attention."""
    stmt = select(IngestJob).where(IngestJob.tenant_id == tenant_id)
    if job_status:
        stmt = stmt.where(IngestJob.status == job_status)
    return list(session.scalars(stmt.order_by(IngestJob.id.desc()).limit(limit)))


def _get_job(session: Session, tenant_id: str, job_id: int) -> IngestJob:
    job = session.scalar(
        select(IngestJob).where(
            IngestJob.tenant_id == tenant_id, IngestJob.id == job_id
        )
    )
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="job not found")
    return job


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(
    job_id: int,
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> IngestJob:
    return _get_job(session, tenant_id, job_id)


@router.post(
    "/jobs/{job_id}/retry",
    response_model=JobOut,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_job(
    job_id: int,
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> IngestJob:
    """Replay a dead job after its cause has been fixed."""
    job = _get_job(session, tenant_id, job_id)
    if not jobs.requeue(session, job):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="job is not dead")
    return job
