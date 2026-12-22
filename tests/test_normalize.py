"""Normalization of the messy upstream fields."""
from __future__ import annotations

import pytest

from app import normalize


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Y", True), ("yes", True), ("1", True), ("TRUE", True),
        ("N", False), ("no", False), ("0", False), ("", False), (None, False),
    ],
)
def test_opt_out_known_spellings(raw, expected):
    opted, ambiguous = normalize.normalize_opt_out(raw)
    assert opted is expected
    assert ambiguous is False


def test_opt_out_unparseable_fails_safe():
    # Unknown value -> treat as opted-out (do not contact) and flag ambiguous.
    opted, ambiguous = normalize.normalize_opt_out("maybe")
    assert opted is True and ambiguous is True


@pytest.mark.parametrize(
    "raw,valid",
    [
        ("(585) 555-0101", True),
        ("585-555-0101", True),
        ("15855550101", True),
        ("", False),
        ("N/A", False),
        ("(585) 555-01", False),   # truncated
        ("5550100", False),        # too short
        ("000-000-0000", False),   # placeholder
    ],
)
def test_phone_validity(raw, valid):
    _, is_valid = normalize.normalize_phone(raw)
    assert is_valid is valid


def test_phone_e164_format():
    norm, valid = normalize.normalize_phone("(585) 555-0101")
    assert valid and norm == "+15855550101"


def test_timestamp_mixed_tz_to_utc():
    a = normalize.parse_timestamp("2026-11-05T13:40:00-05:00")
    b = normalize.parse_timestamp("2026-11-05T18:40:00Z")
    assert a == b  # same instant
    assert a.tzinfo is not None


def test_timestamp_null_and_blank():
    assert normalize.parse_timestamp(None) is None
    assert normalize.parse_timestamp("") is None


def test_gaps_dedup_and_sort():
    assert normalize.normalize_gaps(["GSD", "col-e", "COL-E"]) == ["COL-E", "GSD"]
