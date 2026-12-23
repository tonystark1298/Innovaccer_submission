"""Today's 20 endpoint."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import get_settings

from .conftest import AUTH, AUTH2, member, page

SAMPLE = Path(__file__).parent.parent / "sample_data"


@pytest.fixture()
def configure(monkeypatch):
    """Set QUILLON_* settings for one test."""
    def _set(**values):
        for key, value in values.items():
            monkeypatch.setenv(f"QUILLON_{key.upper()}", str(value))
        get_settings.cache_clear()

    _set(as_of_date="2026-12-16")
    yield _set
    monkeypatch.undo()
    get_settings.cache_clear()


def _ingest(client, *members):
    r = client.post("/ingest", json={"member_pages": [page(list(members))]}, headers=AUTH)
    assert r.status_code == 200, r.text


def _load_sample(client):
    pages = [
        json.loads((SAMPLE / f"members_page_{i}.json").read_text()) for i in (1, 2)
    ]
    r = client.post("/ingest", json={"member_pages": pages}, headers=AUTH)
    assert r.status_code == 200, r.text


def _today(client, headers=AUTH, **params):
    r = client.get("/worklist/today", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _ids(body):
    return [m["mbr_id"] for m in body["members"]]


def test_boost_adds_five_per_gap_and_can_reorder(client, configure):
    # Before the boost B leads by 5 (one risk tier up, one gap fewer). The
    # boost gives A 10 and B 5, so they tie and the higher id goes first.
    a = member(mbr_id="SYN-M-000002", risk_tier=1, open_gaps=["COL-E", "GSD"])
    b = member(mbr_id="SYN-M-000001", risk_tier=2, open_gaps=["COL-E"])
    _ingest(client, a, b)

    on = _today(client)
    assert (on["as_of"], on["days_left"]) == ("2026-12-16", 15)
    assert _ids(on) == ["SYN-M-000002", "SYN-M-000001"]
    assert [m["deadline_boost"] for m in on["members"]] == [10.0, 5.0]
    for m in on["members"]:
        assert m["priority_score"] == m["base_score"] + m["deadline_boost"]
        assert "deadline_15d_left" in m["reasons"]

    configure(deadline_boost_enabled="false")
    off = _today(client)
    assert off["deadline_boost_active"] is False
    assert _ids(off) == ["SYN-M-000001", "SYN-M-000002"]


def test_never_lists_do_not_contact_members(client, configure):
    _ingest(
        client,
        member(mbr_id="SYN-M-000001"),
        member(mbr_id="SYN-M-000002", outreach_opt_out="TRUE", risk_tier=4),
        member(mbr_id="SYN-M-000003", deceased_date="2026-12-01", risk_tier=4),
    )
    assert _ids(_today(client)) == ["SYN-M-000001"]


def test_blank_opt_out_is_held_until_opted_in_or_configured(client, configure):
    _ingest(client, member(outreach_opt_out=""))
    held = _today(client)
    assert held["members"] == [] and held["excluded"]["blank_opt_out"] == 1

    r = client.post(
        "/members/SYN-M-000001/outcomes",
        json={"outcome": "opted_in", "contacted_at": "2026-12-01T10:00:00Z"},
        headers=AUTH,
    )
    assert r.status_code == 201
    assert _ids(_today(client)) == ["SYN-M-000001"]


def test_blank_hold_can_be_switched_off(client, configure):
    configure(hold_blank_opt_out="false")
    _ingest(client, member(outreach_opt_out=""))
    assert _ids(_today(client)) == ["SYN-M-000001"]


def test_skips_members_without_a_valid_phone(client, configure):
    _ingest(client, member(phone="N/A"))
    body = _today(client)
    assert body["members"] == [] and body["excluded"]["invalid_phone"] == 1


def test_member_contacted_today_drops_off(client, configure):
    # 02:00 UTC on the 17th is still the 16th in Virginia.
    _ingest(
        client,
        member(mbr_id="SYN-M-000001", last_contact_at="2026-12-17T02:00:00Z"),
        member(mbr_id="SYN-M-000002", last_contact_at="2026-12-15T15:00:00Z"),
    )
    body = _today(client)
    assert _ids(body) == ["SYN-M-000002"]
    assert body["excluded"]["contacted_today"] == 1


def test_plan_wide_list_stops_at_twenty(client, configure):
    _load_sample(client)
    members = _today(client)["members"]
    assert [m["rank"] for m in members] == list(range(1, 21))
    scores = [m["priority_score"] for m in members]
    assert scores == sorted(scores, reverse=True)


def test_pinned_boosted_ranking_for_one_care_manager(client, configure):
    """Sample export, as of 2026-12-16. A change here changes who gets called."""
    _load_sample(client)
    body = _today(client, care_manager="Dube N.")
    assert {m["care_manager"] for m in body["members"]} == {"Dube N."}
    assert [(m["mbr_id"], m["priority_score"]) for m in body["members"][:7]] == [
        ("SYN-M-931064", 76.0),
        ("SYN-M-195949", 66.0),
        ("SYN-M-395228", 56.0),  # two gaps: the boost lifts these two...
        ("SYN-M-359254", 56.0),
        ("SYN-M-331848", 55.0),  # ...over these one-gap members
        ("SYN-M-757596", 53.0),
        ("SYN-M-870776", 50.0),
    ]


def test_tenant_isolation_and_auth(client, configure):
    _ingest(client, member())
    assert _today(client, headers=AUTH2)["members"] == []
    assert client.get("/worklist/today").status_code == 401


def test_existing_worklist_is_not_boosted(client, configure):
    _ingest(client, member(outreach_opt_out="", phone="N/A"))
    before = client.get("/worklist", params={"care_manager": "Dube N."}, headers=AUTH)
    configure(deadline_boost_enabled="false")
    after = client.get("/worklist", params={"care_manager": "Dube N."}, headers=AUTH)
    assert before.json() == after.json()
    assert len(before.json()) == 1  # blank opt-outs and bad phones still listed
    assert "deadline" not in " ".join(before.json()[0]["reasons"])
