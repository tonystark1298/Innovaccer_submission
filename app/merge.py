"""Golden-record construction and idempotent merge.

The merge is deterministic: a member export is reduced to a canonical,
normalized dict, hashed, and upserted by ``(tenant_id, mbr_id)``. Re-ingesting
the same export produces an identical hash, so nothing is written
("unchanged"). A newer snapshot with changed content updates in place; an
*older* snapshot is ignored, so replays in any order are safe.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone

from . import normalize


@dataclass
class CanonicalMember:
    mbr_id: str
    fields: dict
    content_hash: str


class MergeError(ValueError):
    """Raised when a raw member record cannot be canonicalized."""


# The export doesn't publish a tier range (1-4 observed). This only stops
# garbage such as 999 from jumping to the top of a worklist.
MAX_RISK_TIER = 10


# Error messages name the field, never the value: they are shown to operators.
def text_field(raw: dict, key: str) -> str | None:
    value = raw.get(key)
    if value is None or isinstance(value, str):
        return value
    raise MergeError(f"{key} must be text")


def _int_field(raw: dict, key: str, low: int, high: int) -> int | None:
    value = raw.get(key)
    if value is None or value == "":
        return None
    try:
        number = int(value)
        valid = not isinstance(value, bool) and (
            isinstance(value, str) or number == value
        )
    except (TypeError, ValueError, OverflowError):
        valid = False
    if not valid or not low <= number <= high:
        raise MergeError(f"{key} must be a whole number from {low} to {high}")
    return number


def _gaps_field(raw: dict) -> list[str]:
    value = raw.get("open_gaps")
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(g, str) for g in value):
        raise MergeError("open_gaps must be a list of codes")
    return normalize.normalize_gaps(value)


def _timestamp_field(raw: dict, key: str) -> datetime | None:
    value = raw.get(key)
    parsed = normalize.parse_timestamp(value)
    if parsed is None and value is not None and str(value).strip():
        raise MergeError(f"{key} is not a valid timestamp")
    return parsed


def dnc_reason(deceased, opted_out: bool, ambiguous: bool) -> str | None:
    """Why the export says a member must not be contacted, or None."""
    if deceased:
        return "deceased"
    if ambiguous:
        return "opt_out_unparseable"
    return "opted_out" if opted_out else None


def canonicalize(raw: dict) -> CanonicalMember:
    """Validate and normalize a record, or raise ``MergeError``."""
    mbr_id = (text_field(raw, "mbr_id") or "").strip()
    if not mbr_id:
        raise MergeError("missing mbr_id")

    opted_out, opt_ambiguous = normalize.normalize_opt_out(
        raw.get("outreach_opt_out")
    )
    phone_norm, phone_valid = normalize.normalize_phone(raw.get("phone"))
    last_contact = _timestamp_field(raw, "last_contact_at")
    gaps = _gaps_field(raw)
    # Any value counts as deceased, even one that isn't a date.
    deceased = str(raw["deceased_date"]) if raw.get("deceased_date") else None
    reason = dnc_reason(deceased, opted_out, opt_ambiguous)

    fields = {
        "first_name": text_field(raw, "first_name"),
        "last_name": text_field(raw, "last_name"),
        "sex": text_field(raw, "sex"),
        "birth_year": _int_field(
            raw, "birth_year", 1900, datetime.now(timezone.utc).year
        ),
        "preferred_language": text_field(raw, "preferred_language"),
        "phone_raw": None if raw.get("phone") is None else str(raw.get("phone")),
        "phone_normalized": phone_norm,
        "phone_valid": phone_valid,
        "care_manager": text_field(raw, "care_manager"),
        "risk_tier": _int_field(raw, "risk_tier", 0, MAX_RISK_TIER),
        "open_gaps": gaps,
        "last_contact_at": last_contact,
        "last_contact_outcome": text_field(raw, "last_contact_outcome"),
        "outreach_opt_out_raw": (
            None
            if raw.get("outreach_opt_out") is None
            else str(raw.get("outreach_opt_out"))
        ),
        "opted_out": opted_out,
        "deceased_date": deceased,
        "do_not_contact": reason is not None,
        "dnc_reason": reason,
    }

    return CanonicalMember(
        mbr_id=mbr_id, fields=fields, content_hash=_hash(fields)
    )


def _hash(fields: dict) -> str:
    def default(o):
        # datetimes -> ISO; everything else -> str
        if hasattr(o, "isoformat"):
            return o.isoformat()
        return str(o)

    payload = json.dumps(fields, sort_keys=True, default=default)
    return hashlib.sha256(payload.encode()).hexdigest()
