"""Ingest service: turn export pages + claims into golden records.

Replay safety: every member is canonicalized and compared by content hash.
Identical content -> no write ("unchanged"). An older snapshot never
overwrites a newer golden record. Claims are deduped by their natural key.
Malformed rows go to the dead-letter table instead of failing the run.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import merge, normalize
from .contact import refresh_contact_status
from .logging_conf import get_logger, mbr_ref
from .models import AuditEvent, Claim, DeadLetter, GoldenMember, IngestRun
from .schemas import IngestRequest, IngestResult

log = get_logger()

_MEMBER_COLUMNS = {
    "first_name", "last_name", "sex", "birth_year", "preferred_language",
    "phone_raw", "phone_normalized", "phone_valid", "care_manager",
    "risk_tier", "open_gaps", "last_contact_at", "last_contact_outcome",
    "outreach_opt_out_raw", "opted_out", "deceased_date", "do_not_contact",
    "dnc_reason",
}


def run_ingest(session: Session, tenant_id: str, req: IngestRequest) -> IngestResult:
    run = IngestRun(
        tenant_id=tenant_id,
        source=req.source,
        snapshot_date=next(
            (p.snapshot_date for p in req.member_pages if p.snapshot_date), None
        ),
    )
    session.add(run)
    session.flush()  # assign run.id

    created = updated = unchanged = received = rejected = 0

    for page in req.member_pages:
        snapshot = page.snapshot_date
        for raw in page.data:
            received += 1
            try:
                can = merge.canonicalize(raw)
            except merge.MergeError as exc:
                rejected += 1
                session.add(
                    DeadLetter(
                        tenant_id=tenant_id, run_id=run.id, kind="member",
                        reason=str(exc), raw=raw,
                    )
                )
                if _keep_dnc_from_rejected(session, tenant_id, raw, snapshot):
                    _audit(
                        session, tenant_id, "dnc_from_rejected",
                        raw["mbr_id"].strip(), run.id,
                    )
                continue

            status = _upsert_member(session, tenant_id, can, snapshot)
            if status == "created":
                created += 1
                _audit(session, tenant_id, "member_created", can.mbr_id, run.id)
            elif status == "updated":
                updated += 1
                _audit(session, tenant_id, "member_updated", can.mbr_id, run.id)
            else:
                unchanged += 1

    claims_received = claims_new = claims_rejected = 0
    if req.claims:
        for raw in req.claims.data:
            claims_received += 1
            result = _insert_claim(session, tenant_id, raw, run.id)
            if result == "new":
                claims_new += 1
            elif result == "rejected":
                claims_rejected += 1

    run.members_received = received
    run.members_created = created
    run.members_updated = updated
    run.members_unchanged = unchanged
    run.claims_received = claims_received
    run.claims_new = claims_new
    run.claims_rejected = claims_rejected
    run.rejected = rejected
    run.finished_at = datetime.now(timezone.utc)
    session.commit()

    log.info(
        "ingest_complete",
        tenant=tenant_id, run_id=run.id, snapshot=run.snapshot_date,
        received=received, created=created, updated=updated,
        unchanged=unchanged, claims_new=claims_new,
        claims_rejected=claims_rejected, rejected=rejected,
    )

    return IngestResult(
        run_id=run.id, tenant_id=tenant_id, snapshot_date=run.snapshot_date,
        members_received=received, members_created=created,
        members_updated=updated, members_unchanged=unchanged,
        claims_received=claims_received, claims_new=claims_new,
        claims_rejected=claims_rejected, rejected=rejected,
    )


def _find_member(session: Session, tenant_id: str, mbr_id: str) -> GoldenMember | None:
    return session.execute(
        select(GoldenMember).where(
            GoldenMember.tenant_id == tenant_id, GoldenMember.mbr_id == mbr_id
        )
    ).scalar_one_or_none()


def _is_stale(snapshot: str | None, existing: GoldenMember) -> bool:
    return bool(
        snapshot and existing.snapshot_date and snapshot < existing.snapshot_date
    )


def _keep_dnc_from_rejected(
    session: Session, tenant_id: str, raw: dict, snapshot: str | None
) -> bool:
    """Honour a do-not-contact signal in a record rejected for another reason.

    Otherwise a typo in, say, ``birth_year`` would leave a member who just
    opted out on the worklist. This only ever adds the restriction.
    """
    mbr_id = raw.get("mbr_id")
    deceased = raw.get("deceased_date")
    opted_out, _ = normalize.normalize_opt_out(raw.get("outreach_opt_out"))
    if not isinstance(mbr_id, str) or not (deceased or opted_out):
        return False
    member = _find_member(session, tenant_id, mbr_id.strip())
    if member is None or member.do_not_contact or _is_stale(snapshot, member):
        return False
    if deceased:
        member.deceased_date = str(deceased)
    if opted_out:
        member.opted_out = True
        member.outreach_opt_out_raw = str(raw["outreach_opt_out"])
    member.snapshot_date = snapshot or member.snapshot_date
    member.content_hash = ""  # the next valid record must be applied in full
    refresh_contact_status(session, member)
    session.flush()
    return True


def _upsert_member(
    session: Session, tenant_id: str, can: merge.CanonicalMember,
    snapshot: str | None,
) -> str:
    existing = _find_member(session, tenant_id, can.mbr_id)

    if existing is None:
        member = GoldenMember(
            tenant_id=tenant_id, mbr_id=can.mbr_id,
            content_hash=can.content_hash, snapshot_date=snapshot,
            **{k: can.fields[k] for k in _MEMBER_COLUMNS},
        )
        session.add(member)
        # Flush so the same member later in this payload is seen as existing.
        session.flush()
        return "created"

    # Ignore a strictly older snapshot (stale replay).
    if _is_stale(snapshot, existing):
        return "unchanged"

    if existing.content_hash == can.content_hash:
        # Remember the newer date, or an export from in between could later
        # overwrite this record.
        if snapshot and snapshot != existing.snapshot_date:
            existing.snapshot_date = snapshot
        return "unchanged"

    # Preserve a locally-recorded contact that is newer than the export's.
    # Recorded outcomes own last_contact once logged; a changed export must
    # not move it backward (which would also resurface the member on a
    # worklist).
    prior_contact = _as_utc(existing.last_contact_at)
    prior_outcome = existing.last_contact_outcome

    for k in _MEMBER_COLUMNS:
        setattr(existing, k, can.fields[k])
    existing.content_hash = can.content_hash
    existing.snapshot_date = snapshot or existing.snapshot_date
    refresh_contact_status(session, existing)  # keep what an agent recorded

    incoming_contact = _as_utc(existing.last_contact_at)
    if prior_contact is not None and (
        incoming_contact is None or prior_contact > incoming_contact
    ):
        existing.last_contact_at = prior_contact
        existing.last_contact_outcome = prior_outcome

    return "updated"


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _insert_claim(session: Session, tenant_id: str, raw: dict, run_id: int) -> str:
    """Return "new", "duplicate", or "rejected" (malformed -> dead-letter)."""
    try:
        mbr_id, code, service_date = (
            (merge.text_field(raw, k) or "").strip()
            for k in ("mbr_id", "code", "service_date")
        )
        received_date = merge.text_field(raw, "received_date")
        note = merge.text_field(raw, "note")
        if not (mbr_id and code and service_date):
            raise merge.MergeError("missing mbr_id/code/service_date")
    except merge.MergeError as exc:
        session.add(
            DeadLetter(
                tenant_id=tenant_id, run_id=run_id, kind="claim",
                reason=str(exc), raw=raw,
            )
        )
        return "rejected"
    exists = session.execute(
        select(Claim.id).where(
            Claim.tenant_id == tenant_id, Claim.mbr_id == mbr_id,
            Claim.code == code, Claim.service_date == service_date,
        )
    ).first()
    if exists:
        return "duplicate"
    session.add(
        Claim(
            tenant_id=tenant_id, mbr_id=mbr_id, code=code,
            service_date=service_date, received_date=received_date,
            note=note,
        )
    )
    # Flush so duplicates later in the same feed are detected by the lookup.
    session.flush()
    return "new"


def _audit(session: Session, tenant_id: str, action: str, mbr_id: str, run_id: int):
    session.add(
        AuditEvent(
            tenant_id=tenant_id, action=action,
            mbr_ref=mbr_ref(mbr_id), run_id=run_id,
        )
    )
