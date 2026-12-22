"""Admin views and metrics: tenant-scoped, and free of member data."""
from __future__ import annotations

import pytest

from .conftest import AUTH, AUTH2, member, page


@pytest.fixture()
def seeded(client):
    body = {"member_pages": [page([member(), member(mbr_id="BAD-1", risk_tier="high")])]}
    client.post("/ingest", json=body, headers=AUTH)
    client.post("/members/SYN-M-000001/outcomes", json={"outcome": "reached"}, headers=AUTH)
    return client


def test_dead_letters_and_audit_show_what_happened(seeded):
    dead = seeded.get("/admin/dead-letters", headers=AUTH).json()
    assert [d["reason"] for d in dead] == ["risk_tier must be a whole number from 0 to 10"]
    audit = seeded.get("/admin/audit", headers=AUTH).json()
    assert [a["action"] for a in audit] == ["outcome_recorded", "member_created"]


@pytest.mark.parametrize("path", ["/admin/dead-letters", "/admin/audit", "/metrics"])
def test_views_are_private_and_hold_no_member_data(seeded, path):
    assert seeded.get(path).status_code == 401
    mine = seeded.get(path, headers=AUTH).text
    assert not any(s in mine for s in ("BAD-1", "SYN-M-000001", "Dube", "555"))
    other = seeded.get(path, headers=AUTH2).text
    assert "quillon\"" not in other and "risk_tier" not in other and "member_created" not in other


def test_metrics_count_only_the_callers_tenant(seeded):
    assert 'quillon_members_total{tenant="quillon"} 1' in seeded.get("/metrics", headers=AUTH).text
    assert 'quillon_members_total{tenant="prairie_star"} 0' in seeded.get("/metrics", headers=AUTH2).text
