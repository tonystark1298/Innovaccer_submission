"""End-to-end API behavior: auth, tenant isolation, DNC handling, outcomes."""
from __future__ import annotations

import pytest

from .conftest import AUTH, AUTH2, member, page


def _ingest(client, members, headers=AUTH, **pagekw):
    return client.post(
        "/ingest", json={"member_pages": [page(members, **pagekw)]}, headers=headers
    )


def test_health_endpoints(client):
    assert client.get("/healthz").json()["status"] == "ok"
    assert client.get("/readyz").json()["status"] == "ready"


def test_auth_required(client):
    assert client.post("/ingest", json={"member_pages": []}).status_code == 401
    assert client.get("/worklist", params={"care_manager": "x"}).status_code == 401


def test_dnc_flagged_in_lookup_and_search(client):
    _ingest(
        client,
        [
            member(mbr_id="SYN-M-1", outreach_opt_out="N"),
            member(mbr_id="SYN-M-2", outreach_opt_out="yes"),
            member(mbr_id="SYN-M-3", deceased_date="2026-02-02"),
        ],
    )
    assert client.get("/members/SYN-M-2", headers=AUTH).json()["dnc_reason"] == "opted_out"
    assert client.get("/members/SYN-M-3", headers=AUTH).json()["dnc_reason"] == "deceased"

    all_members = client.get("/members", headers=AUTH).json()
    assert len(all_members) == 3  # flagged, not dropped
    contactable = client.get(
        "/members", params={"contactable_only": True}, headers=AUTH
    ).json()
    assert len(contactable) == 1


def test_worklist_excludes_do_not_contact(client):
    _ingest(
        client,
        [
            member(mbr_id="SYN-M-1", outreach_opt_out="N"),
            member(mbr_id="SYN-M-2", outreach_opt_out="yes"),
            member(mbr_id="SYN-M-3", deceased_date="2026-02-02"),
        ],
    )
    w = client.get("/worklist", params={"care_manager": "Dube N."}, headers=AUTH).json()
    ids = {i["mbr_id"] for i in w}
    assert ids == {"SYN-M-1"}


def test_worklist_sorted_by_priority(client):
    _ingest(
        client,
        [
            member(mbr_id="SYN-M-LOW", risk_tier=1, last_contact_outcome="reached",
                   last_contact_at="2026-12-19T10:00:00Z"),
            member(mbr_id="SYN-M-HIGH", risk_tier=4, open_gaps=["COL-E", "GSD"],
                   last_contact_at=None, last_contact_outcome=None),
        ],
    )
    w = client.get("/worklist", params={"care_manager": "Dube N."}, headers=AUTH).json()
    assert w[0]["mbr_id"] == "SYN-M-HIGH"
    assert w[0]["priority_score"] > w[1]["priority_score"]


def test_tenant_isolation(client):
    _ingest(client, [member(mbr_id="SYN-M-1")], headers=AUTH)
    # Second tenant cannot see first tenant's member.
    assert client.get("/members/SYN-M-1", headers=AUTH2).status_code == 404
    assert client.get("/members", headers=AUTH2).json() == []


def test_outcome_persisted_and_updates_contact(client):
    _ingest(client, [member(mbr_id="SYN-M-1", last_contact_at="2026-01-01T00:00:00Z")])
    r = client.post(
        "/members/SYN-M-1/outcomes",
        json={"outcome": "reached", "contacted_at": "2026-12-20T10:00:00Z"},
        headers=AUTH,
    )
    assert r.status_code == 201
    m = client.get("/members/SYN-M-1", headers=AUTH).json()
    assert m["last_contact_outcome"] == "reached"
    assert m["last_contact_at"].startswith("2026-12-20")
    hist = client.get("/members/SYN-M-1/outcomes", headers=AUTH).json()["outcomes"]
    assert len(hist) == 1


def test_outcome_on_missing_member_404(client):
    assert client.post(
        "/members/NOPE/outcomes", json={"outcome": "reached"}, headers=AUTH
    ).status_code == 404


def test_status_counts(client):
    _ingest(
        client,
        [
            member(mbr_id="SYN-M-1"),
            member(mbr_id="SYN-M-2", deceased_date="2026-02-02"),
        ],
    )
    st = client.get("/admin/status", headers=AUTH).json()
    assert st["member_count"] == 2
    assert st["do_not_contact_count"] == 1
    assert st["contactable_count"] == 1
    assert len(st["recent_runs"]) == 1


@pytest.mark.parametrize("overrides, reason", [
    ({}, None),
    ({"outreach_opt_out": "yes"}, "opted_out"),
    ({"deceased_date": "2026-12-01"}, "deceased"),
])
def test_outcome_responses_flag_do_not_contact(client, overrides, reason):
    client.post("/ingest", json={"member_pages": [page([member(**overrides)])]}, headers=AUTH)
    url = "/members/SYN-M-000001/outcomes"
    flags = {"contactable": reason is None, "do_not_contact": reason is not None,
             "dnc_reason": reason}

    empty = client.get(url, headers=AUTH).json()
    assert empty == {"mbr_id": "SYN-M-000001", **flags, "outcomes": []}

    saved = client.post(url, json={"outcome": "reached"}, headers=AUTH)
    assert saved.status_code == 201
    assert flags.items() <= saved.json().items()

    history = client.get(url, headers=AUTH).json()
    assert flags.items() <= history.items() and len(history["outcomes"]) == 1


def test_outcome_history_for_unknown_member_is_404(client):
    assert client.get("/members/NOPE/outcomes", headers=AUTH).status_code == 404
