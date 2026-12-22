"""Durable ingest queue, stored in the service's own database.

No broker to install: a job is a row in ``ingest_jobs`` and a worker thread
started by the app drains it. Because the row is committed before the client
gets its 202, an accepted job survives a crash or redeploy.

Delivery is at-least-once. A worker that dies mid-job leaves an expired lease
and the job is claimed again; that is safe because ``run_ingest`` is
idempotent for members and claims.

    queued -> running -> succeeded
       ^         |
       +- retry -+-> dead   (attempts exhausted; replay with requeue())
"""
from __future__ import annotations

import hashlib
import json
import random
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from .config import get_settings
from .ingest import run_ingest
from .logging_conf import get_logger
from .models import IngestJob
from .schemas import IngestRequest

log = get_logger()

QUEUED, RUNNING, SUCCEEDED, DEAD = "queued", "running", "succeeded", "dead"
ACTIVE = (QUEUED, RUNNING)


class QueueFull(Exception):
    """The tenant has too many unfinished jobs; the caller should back off."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def enqueue(session: Session, tenant_id: str, req: IngestRequest) -> tuple[IngestJob, bool]:
    """Persist a job and return ``(job, created)``.

    Re-sending a payload that is still unfinished returns the existing job, so
    a client retrying a dropped connection does not pile up duplicates.
    """
    payload = req.model_dump(mode="json")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    existing = session.execute(
        select(IngestJob).where(
            IngestJob.tenant_id == tenant_id,
            IngestJob.payload_hash == digest,
            IngestJob.status.in_(ACTIVE),
        ).limit(1)
    ).scalar_one_or_none()
    if existing:
        return existing, False

    # The limit is per tenant so one noisy plan cannot lock out the others.
    depth = session.execute(
        select(func.count()).select_from(IngestJob).where(
            IngestJob.tenant_id == tenant_id, IngestJob.status.in_(ACTIVE)
        )
    ).scalar_one()
    if depth >= get_settings().queue_max_depth:
        raise QueueFull

    job = IngestJob(
        tenant_id=tenant_id, status=QUEUED, attempts=0, payload=payload,
        payload_hash=digest, source=req.source, available_at=_now(),
    )
    session.add(job)
    session.commit()
    log.info("job_queued", tenant=tenant_id, job_id=job.id)
    return job, True


def requeue(session: Session, job: IngestJob) -> bool:
    """Replay a dead job with a fresh set of attempts."""
    done = session.execute(
        update(IngestJob)
        .where(IngestJob.id == job.id, IngestJob.status == DEAD)
        .values(status=QUEUED, attempts=0, available_at=_now(),
                last_error=None, finished_at=None)
    ).rowcount == 1
    session.commit()
    session.refresh(job)
    return done


def backoff_seconds(attempt: int) -> float:
    """Exponential backoff with jitter: ~2s, 4s, 8s ... capped."""
    s = get_settings()
    delay = min(s.queue_backoff_max_s, s.queue_backoff_base_s * 2 ** (attempt - 1))
    return delay * random.uniform(0.5, 1.0)


def _claim(session: Session) -> IngestJob | None:
    now = _now()
    claimable = or_(
        and_(IngestJob.status == QUEUED, IngestJob.available_at <= now),
        and_(IngestJob.status == RUNNING, IngestJob.lease_until < now),
    )
    job_id = session.execute(
        select(IngestJob.id).where(claimable).order_by(IngestJob.id).limit(1)
    ).scalar_one_or_none()
    if job_id is None:
        return None
    # Re-check the condition in the UPDATE: only one worker can win the row.
    won = session.execute(
        update(IngestJob).where(IngestJob.id == job_id, claimable).values(
            status=RUNNING,
            attempts=IngestJob.attempts + 1,
            lease_until=now + timedelta(seconds=get_settings().queue_lease_s),
        ).execution_options(synchronize_session=False)
    ).rowcount == 1
    session.commit()
    return session.get(IngestJob, job_id) if won else None


def _finish(session: Session, job_id: int, attempt: int, **values) -> bool:
    """Write a job's outcome unless another worker has since taken it over."""
    done = session.execute(
        update(IngestJob).where(
            IngestJob.id == job_id,
            IngestJob.status == RUNNING,
            IngestJob.attempts == attempt,
        ).values(lease_until=None, **values)
        .execution_options(synchronize_session=False)
    ).rowcount == 1
    session.commit()
    return done


def process_one(session_factory: sessionmaker) -> bool:
    """Claim and run one job. Returns False when nothing is ready."""
    with session_factory() as session:
        job = _claim(session)
        if job is None:
            return False
        job_id, tenant, attempt = job.id, job.tenant_id, job.attempts
        max_attempts = get_settings().queue_max_attempts

        # Only reachable when the process kept dying mid-job (e.g. OOM).
        if attempt > max_attempts:
            _finish(session, job_id, attempt, status=DEAD,
                    last_error="WorkerCrashed", finished_at=_now())
            log.error("job_dead", tenant=tenant, job_id=job_id, error="WorkerCrashed")
            return True

        try:
            result = run_ingest(
                session, tenant, IngestRequest.model_validate(job.payload)
            )
        except Exception as exc:
            session.rollback()
            # Class name only: DB errors embed row values, i.e. member data.
            error = type(exc).__name__
            if attempt >= max_attempts:
                _finish(session, job_id, attempt, status=DEAD,
                        last_error=error, finished_at=_now())
                log.error("job_dead", tenant=tenant, job_id=job_id,
                          attempts=attempt, error=error)
            else:
                delay = backoff_seconds(attempt)
                _finish(session, job_id, attempt, status=QUEUED, last_error=error,
                        available_at=_now() + timedelta(seconds=delay))
                log.warning("job_retry", tenant=tenant, job_id=job_id,
                            attempt=attempt, error=error, delay_s=round(delay, 1))
            return True

        # Drop the payload: no reason to keep a second copy of member data.
        _finish(session, job_id, attempt, status=SUCCEEDED, payload=None,
                last_error=None, result=result.model_dump(), finished_at=_now())
        log.info("job_succeeded", tenant=tenant, job_id=job_id,
                 run_id=result.run_id, attempts=attempt)
        return True


class Worker:
    """Single background thread. One is enough: SQLite has one writer."""

    def __init__(self, session_factory: sessionmaker):
        self._factory = session_factory
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name="ingest-worker", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 10) -> None:
        """Let the current job finish; if it can't, its lease expires."""
        self._stop.set()
        self._thread.join(timeout)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                busy = process_one(self._factory)
            except Exception as exc:  # e.g. DB briefly unavailable
                log.error("worker_error", error=type(exc).__name__)
                busy = False
            if not busy:
                self._stop.wait(get_settings().queue_poll_s)
