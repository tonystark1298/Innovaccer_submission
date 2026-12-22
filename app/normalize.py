"""Field normalization for the messy upstream export.

Data issues handled here (see README):
  * ``outreach_opt_out`` arrives as 8+ spellings (Y/yes/1/TRUE vs N/no/0/"")
  * ``phone`` includes blanks, "N/A", truncated and placeholder numbers
  * ``last_contact_at`` mixes UTC "Z" and offset timestamps, plus nulls
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from dateutil import parser as dtparser

_OPT_OUT_TRUE = {"y", "yes", "true", "t", "1"}
_OPT_OUT_FALSE = {"n", "no", "false", "f", "0", ""}

_PHONE_PLACEHOLDERS = {"", "n/a", "na", "none", "null", "unknown"}


def normalize_opt_out(raw) -> tuple[bool, bool]:
    """Return ``(opted_out, ambiguous)``.

    Unparseable values fail *safe*: we mark the member opted-out so they are
    not contacted, and flag ``ambiguous`` so the reason is surfaced.
    """
    if raw is None:
        return False, False
    token = str(raw).strip().lower()
    if token in _OPT_OUT_TRUE:
        return True, False
    if token in _OPT_OUT_FALSE:
        return False, False
    return True, True  # fail-safe: don't contact what we can't parse


def normalize_phone(raw) -> tuple[str | None, bool]:
    """Return ``(e164_or_none, is_valid)``.

    Valid = 10 US digits, or 11 digits starting with 1, and not an obvious
    placeholder (e.g. all zeros).
    """
    if raw is None:
        return None, False
    s = str(raw).strip()
    if s.lower() in _PHONE_PLACEHOLDERS:
        return None, False
    digits = re.sub(r"\D", "", s)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return (s or None), False
    if len(set(digits)) == 1 or digits == "0000000000":
        return None, False
    return f"+1{digits}", True


def parse_timestamp(raw) -> datetime | None:
    """Parse a mixed-timezone timestamp to an aware UTC datetime, or None."""
    if raw is None or str(raw).strip() == "":
        return None
    try:
        dt = dtparser.isoparse(str(raw))
    except (ValueError, OverflowError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_gaps(raw) -> list[str]:
    """De-dupe, upper-case and sort gap codes for a stable representation."""
    if not raw:
        return []
    seen = {str(g).strip().upper() for g in raw if str(g).strip()}
    return sorted(seen)
