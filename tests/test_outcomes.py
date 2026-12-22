"""Outcomes: recorded opt-outs, safe retries, validation."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from app.models import Outcome

from .conftest import AUTH, AUTH2, member, page

URL = "/members/SYN-M-000001/outcomes"


def _ingest(client, snapshot="2026-12-10", headers=AUTH, **overrides):
    body = {"member_pages": [page([member(**overrides)], snapshot)]}
    assert client.post("/ingest", json=body, headers=headers).status_code == 200


def _post(client, outcome="reached", key=None, headers=AUTH, **body):
    h = {**headers, **({"Idempotency-Key": key} if key else {})}
    return client.post(URL, json={"outcome": outcome, **body}, headers=h)


def _dnc(client):
    m = client.get("/members/SYN-M-000001", headers=AUTH).json()
    work = client.get("/worklist", params={"care_manager": "Dube N."}, headers=AUTH)
    assert bool(work.json()) is m["contactable"]  # worklist always agrees
    return m["dnc_reason"]


@pytest.mark.parametrize("outcome, reason", [
    ("opted_out", "opted_out_recorded"), ("deceased", "deceased_recorded")])
def test_recorded_stop_is_immediate_and_survives_exports(client, outcome, reason):
    _ingest(client)
    assert _post(client, outcome).json()["dnc_reason"] == reason
    assert _dnc(client) == reason
    _ingest(client)  # replay
    _ingest(client, "2026-12-15", risk_tier=4)  # newer export, still says "N"
    assert _dnc(client) == reason


def test_opted_in_reverses_an_agent_but_never_the_export(client):
    _ingest(client)
    _post(client, "opted_out")
    assert _post(client, "opted_in").json()["contactable"] is True
    assert _dnc(client) is None
    _ingest(client, "2026-12-15", outreach_opt_out="Y")
    assert _post(client, "opted_in").json()["dnc_reason"] == "opted_out"


def test_late_entry_of_an_older_opt_in_does_not_undo_an_opt_out(client):
    _ingest(client)
    _post(client, "opted_out", contacted_at="2026-12-20T10:00:00Z")
    _post(client, "opted_in", contacted_at="2026-12-19T10:00:00Z")
    assert _dnc(client) == "opted_out_recorded"


@pytest.mark.parametrize("kwargs", [
    {"key": "call-1"}, {"contacted_at": "2026-12-20T10:00:00Z"}])
def test_retry_returns_the_saved_outcome(client, db, kwargs):
    _ingest(client)
    first, again = _post(client, **kwargs), _post(client, **kwargs)
    assert (first.status_code, again.status_code) == (201, 200)
    assert first.json() == again.json()
    assert db.query(Outcome).count() == 1


def test_key_reused_for_a_different_request_is_rejected(client):
    _ingest(client)
    _post(client, "reached", key="k")
    assert _post(client, "voicemail", key="k").status_code == 409


def test_keys_are_tenant_scoped(client):
    _ingest(client)
    _ingest(client, headers=AUTH2)
    assert _post(client, key="k").status_code == 201
    assert _post(client, key="k", headers=AUTH2).status_code == 201


def test_without_key_or_time_both_contacts_are_kept(client, db):
    _ingest(client)
    _post(client), _post(client)
    assert db.query(Outcome).count() == 2


def test_concurrent_retries_save_one_outcome(client, db):
    _ingest(client)
    with ThreadPoolExecutor(8) as pool:
        codes = [r.status_code for r in pool.map(lambda _: _post(client, key="k"), range(16))]
    assert sorted(codes) == [200] * 15 + [201]
    assert db.query(Outcome).count() == 1


def test_invalid_outcomes_are_rejected(client):
    _ingest(client)
    assert _post(client, "zzz").status_code == 422
    assert _post(client, contacted_at="2099-01-01T00:00:00Z").status_code == 422
    soon = datetime.now(timezone.utc) + timedelta(minutes=1)
    assert _post(client, contacted_at=soon.isoformat()).status_code == 201


def test_contact_time_is_stored_in_utc(client):
    _ingest(client)
    r = _post(client, contacted_at="2026-12-20T10:00:00-05:00")
    assert r.json()["contacted_at"].startswith("2026-12-20T15:00:00")
