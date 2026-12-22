"""Bad records are dead-lettered and never break reads or lose an opt-out."""
from __future__ import annotations

import pytest

from app import merge
from app.ingest import run_ingest
from app.models import DeadLetter, GoldenMember
from app.schemas import IngestRequest

from .conftest import AUTH, member, page


def _run(db, *members, snapshot="2026-12-10"):
    return run_ingest(
        db, "quillon", IngestRequest(member_pages=[page(list(members), snapshot)])
    )


def _get(db):
    db.expire_all()
    return db.query(GoldenMember).one()


BAD = [
    ("mbr_id", 123), ("risk_tier", "high"), ("risk_tier", 999), ("risk_tier", 2.5),
    ("risk_tier", True), ("birth_year", "abc"), ("birth_year", 3000),
    ("open_gaps", "GSD"), ("open_gaps", [1]), ("last_contact_at", "garbage"),
    ("first_name", {"a": 1}), ("care_manager", ["x"]),
]


@pytest.mark.parametrize("field, value", BAD)
def test_bad_record_is_dead_lettered_and_the_worklist_still_works(client, db, field, value):
    good = member(mbr_id="GOOD")
    r = client.post("/ingest", headers=AUTH, json={
        "member_pages": [page([member(**{field: value}), good])]}).json()
    assert (r["members_created"], r["rejected"]) == (1, 1)
    work = client.get("/worklist", params={"care_manager": "Dube N."}, headers=AUTH)
    assert [m["mbr_id"] for m in work.json()] == ["GOOD"]
    reason = db.query(DeadLetter).one().reason
    assert field in reason and str(value) not in reason


def test_harmless_variations_are_accepted():
    f = merge.canonicalize(member(risk_tier="4", birth_year="1970", open_gaps=None)).fields
    assert (f["risk_tier"], f["birth_year"], f["open_gaps"]) == (4, 1970, [])


def test_deceased_date_that_is_not_a_date_still_blocks_contact():
    assert merge.canonicalize(member(deceased_date="unknown")).fields["do_not_contact"]


def test_bad_claim_is_dead_lettered(client):
    claim = {"mbr_id": "M", "code": {"x": 1}, "service_date": "2026-01-01"}
    r = client.post("/ingest", json={"claims": {"data": [claim]}}, headers=AUTH)
    assert r.json()["claims_rejected"] == 1


@pytest.mark.parametrize("signal, reason", [
    ({"outreach_opt_out": "Y"}, "opted_out"),
    ({"deceased_date": "2026-12-09"}, "deceased"),
])
def test_rejected_record_still_applies_its_do_not_contact(db, signal, reason):
    _run(db, member())
    bad = member(risk_tier="high", **signal)
    assert _run(db, bad, snapshot="2026-12-11").rejected == 1
    assert _get(db).dnc_reason == reason
    # An older export cannot undo it, but a newer valid one can.
    _run(db, member(), snapshot="2026-12-10")
    assert _get(db).do_not_contact
    assert _run(db, member(), snapshot="2026-12-12").members_updated == 1
    assert not _get(db).do_not_contact


def test_rejected_record_never_clears_do_not_contact(db):
    _run(db, member(outreach_opt_out="Y"))
    _run(db, member(risk_tier="high", outreach_opt_out="N"), snapshot="2026-12-11")
    assert _get(db).do_not_contact


def test_unchanged_newer_export_blocks_a_later_replay_of_an_older_one(db):
    _run(db, member(outreach_opt_out="Y"), snapshot="2026-12-01")
    _run(db, member(outreach_opt_out="Y"), snapshot="2026-12-10")
    _run(db, member(outreach_opt_out="N"), snapshot="2026-12-05")
    assert _get(db).do_not_contact
