"""Test fixtures. A fresh temp SQLite DB is created per test for isolation."""
from __future__ import annotations

import os
import tempfile

import pytest

# Point the app at a temp DB *before* importing anything that builds the engine.
_tmp = tempfile.mkdtemp(prefix="quillon-tests-")
os.environ["QUILLON_DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
# Tests drive the queue by hand; test_jobs.py starts a real worker itself.
os.environ["QUILLON_QUEUE_WORKER_ENABLED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

AUTH = {"Authorization": "Bearer quillon-dev-token"}
AUTH2 = {"Authorization": "Bearer prairie-star-token"}


@pytest.fixture()
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with TestClient(app) as c:
        yield c


def member(**overrides) -> dict:
    base = {
        "mbr_id": "SYN-M-000001",
        "first_name": "Test",
        "last_name": "Member",
        "sex": "F",
        "birth_year": 1970,
        "preferred_language": "en",
        "phone": "(585) 555-0101",
        "care_manager": "Dube N.",
        "risk_tier": 2,
        "open_gaps": ["COL-E"],
        "last_contact_at": "2026-10-01T10:00:00Z",
        "last_contact_outcome": "voicemail",
        "outreach_opt_out": "N",
        "deceased_date": None,
    }
    base.update(overrides)
    return base


def page(members: list[dict], snapshot="2026-12-10") -> dict:
    return {"snapshot_date": snapshot, "page": 1, "data": members}
