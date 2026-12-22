"""SQLAlchemy models. Every member-scoped row carries ``tenant_id`` and all
queries filter on it, so one service instance can host many health plans
without data bleeding across tenants.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Index,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class GoldenMember(Base):
    """The merged, normalized record for one member within one tenant."""

    __tablename__ = "golden_members"
    __table_args__ = (
        UniqueConstraint("tenant_id", "mbr_id", name="uq_member_tenant_mbr"),
        Index("ix_member_tenant_cm", "tenant_id", "care_manager"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    mbr_id: Mapped[str] = mapped_column(String(64), nullable=False)

    first_name: Mapped[str | None] = mapped_column(String(128))
    last_name: Mapped[str | None] = mapped_column(String(128))
    sex: Mapped[str | None] = mapped_column(String(16))
    birth_year: Mapped[int | None] = mapped_column(Integer)
    preferred_language: Mapped[str | None] = mapped_column(String(16))

    phone_raw: Mapped[str | None] = mapped_column(String(64))
    phone_normalized: Mapped[str | None] = mapped_column(String(32))
    phone_valid: Mapped[bool] = mapped_column(Boolean, default=False)

    care_manager: Mapped[str | None] = mapped_column(String(128))
    risk_tier: Mapped[int | None] = mapped_column(Integer)
    open_gaps: Mapped[list] = mapped_column(JSON, default=list)

    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_contact_outcome: Mapped[str | None] = mapped_column(String(32))

    # Normalized contactability (the messy opt-out field + deceased rule).
    outreach_opt_out_raw: Mapped[str | None] = mapped_column(String(32))
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False)
    deceased_date: Mapped[str | None] = mapped_column(String(32))
    do_not_contact: Mapped[bool] = mapped_column(Boolean, default=False)
    dnc_reason: Mapped[str | None] = mapped_column(String(64))

    # Provenance / idempotency.
    snapshot_date: Mapped[str | None] = mapped_column(String(32))
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class Claim(Base):
    """Recent claim feed rows, deduped per (tenant, member, code, service_date)."""

    __tablename__ = "claims"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "mbr_id",
            "code",
            "service_date",
            name="uq_claim_identity",
        ),
        Index("ix_claim_tenant_mbr", "tenant_id", "mbr_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    mbr_id: Mapped[str] = mapped_column(String(64), nullable=False)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    service_date: Mapped[str] = mapped_column(String(32), nullable=False)
    received_date: Mapped[str | None] = mapped_column(String(32))
    note: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )


class Outcome(Base):
    """A logged contact-attempt outcome. Append-only; survives restarts."""

    __tablename__ = "outcomes"
    __table_args__ = (Index("ix_outcome_tenant_mbr", "tenant_id", "mbr_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    mbr_id: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    channel: Mapped[str | None] = mapped_column(String(32))
    notes: Mapped[str | None] = mapped_column(Text)
    contacted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )


class OutcomeKey(Base):
    """Idempotency key of a recorded outcome. The constraint is the guarantee:
    of two concurrent retries, only one can commit."""

    __tablename__ = "outcome_keys"
    __table_args__ = (UniqueConstraint("tenant_id", "key", name="uq_outcome_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    key: Mapped[str] = mapped_column(String(256), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome_id: Mapped[int] = mapped_column(Integer, nullable=False)


class IngestRun(Base):
    """One ingest invocation, with counts for the admin/status view."""

    __tablename__ = "ingest_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str | None] = mapped_column(String(64))
    snapshot_date: Mapped[str | None] = mapped_column(String(32))
    members_received: Mapped[int] = mapped_column(Integer, default=0)
    members_created: Mapped[int] = mapped_column(Integer, default=0)
    members_updated: Mapped[int] = mapped_column(Integer, default=0)
    members_unchanged: Mapped[int] = mapped_column(Integer, default=0)
    claims_received: Mapped[int] = mapped_column(Integer, default=0)
    claims_new: Mapped[int] = mapped_column(Integer, default=0)
    claims_rejected: Mapped[int] = mapped_column(Integer, default=0)
    rejected: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IngestJob(Base):
    """A queued ingest. ``payload`` is cleared once the job succeeds."""

    __tablename__ = "ingest_jobs"
    __table_args__ = (
        Index("ix_job_status_available", "status", "available_at"),
        Index("ix_job_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    last_error: Mapped[str | None] = mapped_column(String(128))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeadLetter(Base):
    """Records that failed to parse/validate during ingest (stretch)."""

    __tablename__ = "dead_letters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(32))  # "member" | "claim"
    reason: Mapped[str] = mapped_column(Text)
    raw: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )


class AuditEvent(Base):
    """Audit trail of merges and outcome writes (stretch)."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_tenant_time", "tenant_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(32))  # member_created / updated / outcome_recorded
    mbr_ref: Mapped[str | None] = mapped_column(String(32))  # hashed, not raw id
    run_id: Mapped[int | None] = mapped_column(Integer)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
