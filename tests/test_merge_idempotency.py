"""Merge semantics and replay-safety (idempotency)."""
from __future__ import annotations

from app import merge
from app.ingest import _as_utc, run_ingest
from app.schemas import IngestRequest

from .conftest import member, page


def test_canonical_hash_is_deterministic():
    raw = member()
    assert merge.canonicalize(raw).content_hash == merge.canonicalize(raw).content_hash


def test_hash_changes_when_content_changes():
    h1 = merge.canonicalize(member(risk_tier=2)).content_hash
    h2 = merge.canonicalize(member(risk_tier=4)).content_hash
    assert h1 != h2


def test_missing_mbr_id_rejected():
    import pytest

    with pytest.raises(merge.MergeError):
        merge.canonicalize(member(mbr_id=""))


def test_deceased_and_opt_out_set_do_not_contact():
    assert merge.canonicalize(member(deceased_date="2026-01-01")).fields["do_not_contact"]
    assert merge.canonicalize(member(outreach_opt_out="yes")).fields["do_not_contact"]
    assert not merge.canonicalize(member(outreach_opt_out="N")).fields["do_not_contact"]


def _ingest(db, members, snapshot="2026-12-10"):
    return run_ingest(db, "quillon", IngestRequest(member_pages=[page(members, snapshot)]))


def test_replay_same_export_is_noop(db):
    members = [member(mbr_id=f"SYN-M-{i:06d}") for i in range(10)]
    r1 = _ingest(db, members)
    assert (r1.members_created, r1.members_updated, r1.members_unchanged) == (10, 0, 0)
    r2 = _ingest(db, members)
    assert (r2.members_created, r2.members_updated, r2.members_unchanged) == (0, 0, 10)


def test_changed_field_updates(db):
    _ingest(db, [member(risk_tier=2)])
    r = _ingest(db, [member(risk_tier=4)])
    assert (r.members_created, r.members_updated, r.members_unchanged) == (0, 1, 0)


def test_older_snapshot_does_not_overwrite(db):
    _ingest(db, [member(risk_tier=4)], snapshot="2026-12-10")
    # An older snapshot with different content must be ignored.
    r = _ingest(db, [member(risk_tier=1)], snapshot="2026-11-01")
    assert r.members_unchanged == 1 and r.members_updated == 0


def test_claims_deduped(db):
    claim = {"mbr_id": "SYN-M-1", "code": "FLU", "service_date": "2026-10-12"}
    req = IngestRequest(member_pages=[], claims={"data": [claim, claim]})
    r = run_ingest(db, "quillon", req)
    assert r.claims_new == 1  # duplicate within the same feed collapsed


def test_malformed_member_goes_to_dead_letter(db):
    from app.models import DeadLetter

    req = IngestRequest(member_pages=[page([member(), {"no_id": True}])])
    r = run_ingest(db, "quillon", req)
    assert r.members_created == 1 and r.rejected == 1
    assert db.query(DeadLetter).count() == 1


def test_malformed_claim_counted_as_rejected(db):
    # Fix #2: a malformed claim is surfaced as claims_rejected (distinct from
    # a duplicate) and dead-lettered, not silently dropped.
    from app.models import DeadLetter

    good = {"mbr_id": "SYN-M-1", "code": "FLU", "service_date": "2026-10-12"}
    bad = {"mbr_id": "SYN-M-2", "code": "FLU"}  # missing service_date
    req = IngestRequest(member_pages=[], claims={"data": [good, bad]})
    r = run_ingest(db, "quillon", req)
    assert (r.claims_received, r.claims_new, r.claims_rejected) == (2, 1, 0 + 1)
    assert db.query(DeadLetter).filter_by(kind="claim").count() == 1


def test_changed_newer_export_does_not_rewind_recorded_contact(db):
    # Fix #1: a recorded outcome newer than a later export's last_contact must
    # survive when the export changes other fields (no backward rewind).
    from datetime import datetime, timezone

    from app.models import GoldenMember, Outcome

    _ingest(db, [member(risk_tier=2, last_contact_at="2026-10-01T00:00:00Z")],
            snapshot="2026-12-10")

    m = db.query(GoldenMember).filter_by(mbr_id="SYN-M-000001").one()
    m.last_contact_at = datetime(2026, 12, 20, tzinfo=timezone.utc)
    m.last_contact_outcome = "reached"
    db.add(Outcome(tenant_id="quillon", mbr_id="SYN-M-000001", outcome="reached",
                   contacted_at=datetime(2026, 12, 20, tzinfo=timezone.utc)))
    db.commit()

    # Newer snapshot, changed field, but an OLDER last_contact in the export.
    _ingest(db, [member(risk_tier=4, last_contact_at="2026-11-01T00:00:00Z")],
            snapshot="2026-12-15")

    m = db.query(GoldenMember).filter_by(mbr_id="SYN-M-000001").one()
    assert m.risk_tier == 4  # export change applied
    assert m.last_contact_outcome == "reached"  # outcome preserved
    assert _as_utc(m.last_contact_at) == datetime(2026, 12, 20, tzinfo=timezone.utc)


def test_newer_export_contact_is_adopted(db):
    # Complement to fix #1: when the export's contact IS newer, adopt it.
    from datetime import datetime, timezone

    from app.models import GoldenMember

    _ingest(db, [member(risk_tier=2, last_contact_at="2026-10-01T00:00:00Z")],
            snapshot="2026-12-10")
    _ingest(db, [member(risk_tier=2, last_contact_at="2026-12-09T00:00:00Z",
                        last_contact_outcome="no_answer")], snapshot="2026-12-11")
    m = db.query(GoldenMember).filter_by(mbr_id="SYN-M-000001").one()
    assert _as_utc(m.last_contact_at) == datetime(2026, 12, 9, tzinfo=timezone.utc)
    assert m.last_contact_outcome == "no_answer"


def test_same_member_twice_in_one_export(db):
    # Used to fail the whole run on the UNIQUE constraint.
    from app.ingest import run_ingest
    from app.schemas import IngestRequest

    req = IngestRequest(member_pages=[page([member()]), page([member()])])
    result = run_ingest(db, "quillon", req)
    assert (result.members_created, result.members_unchanged) == (1, 1)
