"""Pydantic request/response models."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


# ---- Ingest -----------------------------------------------------------------

class MemberPage(BaseModel):
    """A single page of the paginated member export (as the upstream API
    returns it). Extra fields are tolerated."""

    snapshot_date: str | None = None
    page: int | None = None
    page_size: int | None = None
    total_pages: int | None = None
    next_page: str | None = None
    data: list[dict[str, Any]] = Field(default_factory=list)


class ClaimsFeed(BaseModel):
    data: list[dict[str, Any]] = Field(default_factory=list)


class IngestRequest(BaseModel):
    """Ingest one or more member pages and/or a claims feed in a single,
    replay-safe call."""

    member_pages: list[MemberPage] = Field(default_factory=list)
    claims: ClaimsFeed | None = None
    source: str | None = None


class IngestResult(BaseModel):
    run_id: int
    tenant_id: str
    snapshot_date: str | None
    members_received: int
    members_created: int
    members_updated: int
    members_unchanged: int
    claims_received: int
    claims_new: int
    claims_rejected: int
    rejected: int


class JobOut(BaseModel):
    """A queued ingest. The payload is never returned: it is member data."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    attempts: int
    source: str | None
    last_error: str | None
    result: IngestResult | None
    created_at: datetime
    available_at: datetime
    finished_at: datetime | None


# ---- Members ----------------------------------------------------------------

class MemberOut(BaseModel):
    mbr_id: str
    first_name: str | None
    last_name: str | None
    sex: str | None
    birth_year: int | None
    preferred_language: str | None
    phone: str | None
    phone_valid: bool
    care_manager: str | None
    risk_tier: int | None
    open_gaps: list[str]
    last_contact_at: datetime | None
    last_contact_outcome: str | None
    recent_claims: list[dict[str, Any]] = Field(default_factory=list)
    # Contactability — present in every member response.
    contactable: bool
    do_not_contact: bool
    dnc_reason: str | None
    snapshot_date: str | None
    updated_at: datetime


class WorklistItem(BaseModel):
    mbr_id: str
    care_manager: str | None
    risk_tier: int | None
    open_gaps: list[str]
    open_gap_count: int
    last_contact_at: datetime | None
    last_contact_outcome: str | None
    days_since_contact: int | None
    priority_score: float
    reasons: list[str]


# ---- Outcomes ---------------------------------------------------------------

class OutcomeIn(BaseModel):
    # opted_out and deceased stop further contact; opted_in reverses them.
    outcome: Literal[
        "reached", "voicemail", "no_answer", "wrong_number",
        "opted_out", "opted_in", "deceased",
    ]
    channel: str | None = Field(default=None, examples=["phone", "sms"])
    notes: str | None = None
    contacted_at: datetime | None = None


class OutcomeOut(BaseModel):
    id: int
    mbr_id: str
    outcome: str
    channel: str | None
    notes: str | None
    contacted_at: datetime
    recorded_at: datetime


class RecordedOutcomeOut(OutcomeOut):
    """A saved outcome plus whether the member may be contacted again."""

    contactable: bool
    do_not_contact: bool
    dnc_reason: str | None


class OutcomeHistoryOut(BaseModel):
    # Flags sit beside the list so they show even when there is no history.
    mbr_id: str
    contactable: bool
    do_not_contact: bool
    dnc_reason: str | None
    outcomes: list[OutcomeOut]


# ---- Admin ------------------------------------------------------------------

class IngestRunOut(BaseModel):
    id: int
    source: str | None
    snapshot_date: str | None
    members_received: int
    members_created: int
    members_updated: int
    members_unchanged: int
    claims_received: int
    claims_new: int
    claims_rejected: int
    rejected: int
    started_at: datetime
    finished_at: datetime | None


class DeadLetterOut(BaseModel):
    """Why a record was rejected. The record itself stays in the database."""

    id: int
    run_id: int | None
    kind: str
    reason: str
    mbr_ref: str | None  # hashed member id, as in the logs and audit trail
    created_at: datetime


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    action: str
    mbr_ref: str | None
    run_id: int | None
    detail: dict[str, Any] | None
    created_at: datetime


class StatusOut(BaseModel):
    tenant_id: str
    member_count: int
    contactable_count: int
    do_not_contact_count: int
    claim_count: int
    outcome_count: int
    ingest_jobs: dict[str, int]  # queue: job count by status
    recent_runs: list[IngestRunOut]


# ---- Today's 20 -------------------------------------------------------------

class TodayItem(WorklistItem):
    """A worklist item whose ``priority_score`` includes the deadline boost."""

    rank: int
    base_score: float
    deadline_boost: float


class TodayExcluded(BaseModel):
    """Contactable members left out of the ranking, by reason. Each member is
    counted once, under the first reason that applies."""

    blank_opt_out: int
    invalid_phone: int
    contacted_today: int


class TodayOut(BaseModel):
    as_of: date
    measure_year_end: date
    days_left: int
    deadline_boost_active: bool
    care_manager: str | None
    excluded: TodayExcluded
    members: list[TodayItem]
