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

from . import normalize


@dataclass
class CanonicalMember:
    mbr_id: str
    fields: dict
    content_hash: str


class MergeError(ValueError):
    """Raised when a raw member record cannot be canonicalized."""


def canonicalize(raw: dict) -> CanonicalMember:
    mbr_id = (raw.get("mbr_id") or "").strip()
    if not mbr_id:
        raise MergeError("missing mbr_id")

    opted_out, opt_ambiguous = normalize.normalize_opt_out(
        raw.get("outreach_opt_out")
    )
    phone_norm, phone_valid = normalize.normalize_phone(raw.get("phone"))
    last_contact = normalize.parse_timestamp(raw.get("last_contact_at"))
    gaps = normalize.normalize_gaps(raw.get("open_gaps"))
    deceased = raw.get("deceased_date") or None

    do_not_contact = bool(deceased) or opted_out
    if deceased:
        dnc_reason = "deceased"
    elif opt_ambiguous:
        dnc_reason = "opt_out_unparseable"
    elif opted_out:
        dnc_reason = "opted_out"
    else:
        dnc_reason = None

    fields = {
        "first_name": raw.get("first_name"),
        "last_name": raw.get("last_name"),
        "sex": raw.get("sex"),
        "birth_year": raw.get("birth_year"),
        "preferred_language": raw.get("preferred_language"),
        "phone_raw": None if raw.get("phone") is None else str(raw.get("phone")),
        "phone_normalized": phone_norm,
        "phone_valid": phone_valid,
        "care_manager": raw.get("care_manager"),
        "risk_tier": raw.get("risk_tier"),
        "open_gaps": gaps,
        "last_contact_at": last_contact,
        "last_contact_outcome": raw.get("last_contact_outcome"),
        "outreach_opt_out_raw": (
            None
            if raw.get("outreach_opt_out") is None
            else str(raw.get("outreach_opt_out"))
        ),
        "opted_out": opted_out,
        "deceased_date": deceased,
        "do_not_contact": do_not_contact,
        "dnc_reason": dnc_reason,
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
