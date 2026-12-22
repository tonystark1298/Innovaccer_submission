"""Ingest queue: retries, dead jobs, crash recovery, backpressure."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from app import jobs
from app.config import get_settings
from app.db import SessionLocal
from app.models import GoldenMember, IngestJob
from app.schemas import IngestRequest

from .conftest import AUTH, AUTH2, member, page

PAYLOAD = {"member_pages": [page([member()])]}


@pytest.fixture()
def no_backoff(monkeypatch):
    monkeypatch.setattr(get_settings(), "queue_backoff_base_s", 0)


def _enqueue(db, **kw):
    return jobs.enqueue(db, "quillon", IngestRequest(**(kw or PAYLOAD)))[0]


def _boom(*_args, **_kw):
    raise RuntimeError("secret Test Member data")


def test_job_runs_and_drops_its_payload(db):
    job = _enqueue(db)
    assert db.query(GoldenMember).count() == 0  # nothing ingested yet
    assert jobs.process_one(SessionLocal) is True
    db.refresh(job)
    assert job.status == "succeeded" and job.result["members_created"] == 1
    assert job.payload is None
    assert jobs.process_one(SessionLocal) is False


def test_replaying_a_finished_export_changes_nothing(db):
    _enqueue(db)
    jobs.process_one(SessionLocal)
    replay = _enqueue(db)
    jobs.process_one(SessionLocal)
    db.refresh(replay)
    assert replay.result["members_unchanged"] == 1
    assert replay.result["members_created"] == replay.result["members_updated"] == 0


def test_transient_failure_is_retried(db, monkeypatch, no_backoff):
    job = _enqueue(db)
    with monkeypatch.context() as m:
        m.setattr(jobs, "run_ingest", _boom)
        jobs.process_one(SessionLocal)
    db.refresh(job)
    assert (job.status, job.attempts) == ("queued", 1)
    jobs.process_one(SessionLocal)
    db.refresh(job)
    assert (job.status, job.attempts) == ("succeeded", 2)


def test_failed_job_waits_for_its_backoff(db, monkeypatch):
    _enqueue(db)
    monkeypatch.setattr(jobs, "run_ingest", _boom)
    assert jobs.process_one(SessionLocal) is True
    assert jobs.process_one(SessionLocal) is False


def test_backoff_grows_and_is_capped(monkeypatch):
    monkeypatch.setattr(jobs.random, "uniform", lambda _a, b: b)
    assert [jobs.backoff_seconds(n) for n in (1, 2, 3)] == [2, 4, 8]
    assert jobs.backoff_seconds(50) == get_settings().queue_backoff_max_s


def test_poison_job_goes_dead_without_blocking_and_can_be_replayed(
    client, monkeypatch, no_backoff
):
    real = jobs.run_ingest

    def poison(session, tenant, req):
        return _boom() if req.source == "poison" else real(session, tenant, req)

    monkeypatch.setattr(jobs, "run_ingest", poison)
    bad = client.post("/ingest/jobs", json={**PAYLOAD, "source": "poison"}, headers=AUTH).json()
    good = client.post("/ingest/jobs", json=PAYLOAD, headers=AUTH).json()
    while jobs.process_one(SessionLocal):
        pass

    get = lambda j: client.get(f"/ingest/jobs/{j['id']}", headers=AUTH).json()  # noqa: E731
    assert get(good)["status"] == "succeeded"
    assert get(bad)["status"] == "dead"
    assert get(bad)["attempts"] == get_settings().queue_max_attempts
    assert get(bad)["last_error"] == "RuntimeError"  # never the message

    monkeypatch.setattr(jobs, "run_ingest", real)
    url = f"/ingest/jobs/{bad['id']}/retry"
    assert client.post(url, headers=AUTH).status_code == 202
    jobs.process_one(SessionLocal)
    assert get(bad)["status"] == "succeeded"
    assert client.post(url, headers=AUTH).status_code == 409


def _crash(db, job, attempts=1, lease=-1):
    """State left behind by a process that died while running the job."""
    job.status, job.attempts = "running", attempts
    job.lease_until = datetime.now(timezone.utc) + timedelta(seconds=lease)
    db.commit()


def test_crashed_job_is_recovered_only_after_its_lease(db):
    job = _enqueue(db)
    _crash(db, job, lease=60)
    assert jobs.process_one(SessionLocal) is False
    _crash(db, job, lease=-1)
    assert jobs.process_one(SessionLocal) is True
    db.refresh(job)
    assert (job.status, job.attempts) == ("succeeded", 2)


def test_job_that_keeps_crashing_the_process_goes_dead(db):
    job = _enqueue(db)
    _crash(db, job, attempts=get_settings().queue_max_attempts)
    jobs.process_one(SessionLocal)
    db.refresh(job)
    assert (job.status, job.last_error) == ("dead", "WorkerCrashed")


def test_resending_an_unfinished_payload_returns_the_same_job(client):
    first = client.post("/ingest/jobs", json=PAYLOAD, headers=AUTH)
    again = client.post("/ingest/jobs", json=PAYLOAD, headers=AUTH)
    assert first.status_code == 202
    assert first.headers["Location"] == f"/ingest/jobs/{first.json()['id']}"
    assert again.json()["id"] == first.json()["id"]


def test_backpressure_is_per_tenant(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "queue_max_depth", 1)
    send = lambda src, auth: client.post(  # noqa: E731
        "/ingest/jobs", json={**PAYLOAD, "source": src}, headers=auth)
    assert send("a", AUTH).status_code == 202
    full = send("b", AUTH)
    assert full.status_code == 429 and full.headers["Retry-After"]
    assert send("a", AUTH2).status_code == 202


def test_jobs_are_tenant_isolated(client):
    job = client.post("/ingest/jobs", json=PAYLOAD, headers=AUTH).json()
    url = f"/ingest/jobs/{job['id']}"
    assert client.get(url, headers=AUTH2).status_code == 404
    assert client.post(f"{url}/retry", headers=AUTH2).status_code == 404
    assert client.get("/ingest/jobs", headers=AUTH2).json() == []
    assert client.get(url).status_code == 401


def test_queue_is_visible_in_status_and_metrics(client):
    client.post("/ingest/jobs", json=PAYLOAD, headers=AUTH)
    assert client.get("/admin/status", headers=AUTH).json()["ingest_jobs"] == {"queued": 1}
    assert 'quillon_ingest_jobs{tenant="quillon",status="queued"} 1' in client.get("/metrics", headers=AUTH).text


def test_worker_thread_drains_the_queue(db):
    job = _enqueue(db)
    worker = jobs.Worker(SessionLocal)
    worker.start()
    try:
        deadline = time.monotonic() + 5
        while job.status != "succeeded" and time.monotonic() < deadline:
            time.sleep(0.02)
            db.rollback()
            db.refresh(job)
    finally:
        worker.stop()
    assert job.status == "succeeded"
