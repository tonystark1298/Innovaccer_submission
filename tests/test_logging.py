"""Logs must never contain member-identifying data."""
from __future__ import annotations

import logging

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import GoldenMember

from .conftest import AUTH, member, page


def test_request_logs_use_the_route_not_the_member_id(client, capfd):
    client.post("/ingest", json={"member_pages": [page([member()])]}, headers=AUTH)
    client.get("/members/SYN-M-000001", headers=AUTH)
    client.get("/nope/SYN-M-000001", headers=AUTH)
    out = capfd.readouterr().out
    assert '"route": "/members/{mbr_id}"' in out
    assert '"route": "unmatched"' in out
    assert "SYN-M-000001" not in out
    assert logging.getLogger("uvicorn.access").disabled


def test_db_errors_do_not_expose_row_values(db):
    for _ in range(2):
        db.add(GoldenMember(tenant_id="quillon", mbr_id="SYN-M-000001",
                            content_hash="x"))
    with pytest.raises(IntegrityError) as exc:
        db.flush()
    assert "SYN-M-000001" not in str(exc.value)
