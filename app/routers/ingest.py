"""Ingest endpoint."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..auth import require_tenant
from ..db import get_session
from ..ingest import run_ingest
from ..schemas import IngestRequest, IngestResult

router = APIRouter(prefix="/ingest", tags=["ingest"])


@router.post("", response_model=IngestResult)
def ingest(
    req: IngestRequest,
    tenant_id: str = Depends(require_tenant),
    session: Session = Depends(get_session),
) -> IngestResult:
    """Ingest member export pages and/or a claims feed.

    Replaying the same payload leaves golden records unchanged.
    """
    return run_ingest(session, tenant_id, req)
