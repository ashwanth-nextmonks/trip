"""Server-side retention policy (see docs/PRIVACY.md). Run `scripts/purge_expired.py` on a schedule.

- idempotency records (may contain full responses incl. traveler profiles and reservation property names,
  addresses and dates; confirmation numbers are only ever stored masked): 24 hours
- free text typed into change requests: redacted 30 days after the proposal is decided
- audit events (trip and curation): 400 days (covers one trip-planning cycle plus a dispute window)
- trip tombstones (trip id, owner id, deletion time; no trip content): 400 days after the delete, the same as audit
  events, so a device that was offline for a whole trip cycle still gets a positive "deleted" answer. After that the
  status endpoint answers 404 and the device must ask the user. DELETE /me erases them at once. TTL pending owner
  confirmation.
- AI usage rows (counts only, no text; feed rate limits and the monthly budget): unlinked from the account and the
  trip (user_id and trip_id NULL) after 24 hours, deleted after 400 days (same window as audit). The rate limit only
  looks back 60 s and the monthly budget needs no user, so nothing needs the link longer. Trip deletion detaches rows
  at once (trip_id NULL) and account deletion unlinks them at once (user_id NULL). A "reserved" row older than an hour
  is a call that never settled (crash mid-call) and is marked "error"; it keeps counting at the maximum it reserved,
  since its real usage is unknown
- source snapshots: deleted once the provider's current licence no longer allows keeping them (storage revoked or
  cache period over)
Trips, versions, profiles and raw imports are kept until the user deletes them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from .models import AIUsage, AuditEvent, EditProposal, IdempotencyRecord, TripTombstone
from .places.curation import snapshot_allowed
from .places.models import CurationAuditEvent, SourceSnapshot

IDEMPOTENCY_TTL = timedelta(hours=24)
PROPOSAL_TEXT_TTL = timedelta(days=30)
AUDIT_TTL = timedelta(days=400)
TOMBSTONE_TTL = AUDIT_TTL
AI_USAGE_TTL = AUDIT_TTL
AI_USAGE_LINK_TTL = timedelta(hours=24)
AI_RESERVATION_TTL = timedelta(hours=1)
REDACTED = "[redacted by retention policy]"


def purge_expired(db: Session, now: datetime) -> dict[str, int]:
    if now.tzinfo is None or now.utcoffset() is None:
        # PostgreSQL reads a naive value in the session's TimeZone, which would shift every retention window.
        raise ValueError("purge_expired needs a timezone-aware now")
    now = now.astimezone(UTC)  # SQLite compares stored UTC text: another offset would shift every window
    idem = db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.created_at < now - IDEMPOTENCY_TTL))
    redacted = 0
    for p in db.scalars(
        select(EditProposal).where(
            EditProposal.decided_at.is_not(None),
            EditProposal.decided_at < now - PROPOSAL_TEXT_TTL,
            EditProposal.input_text != REDACTED,
        )
    ):
        p.input_text = REDACTED
        redacted += 1
    audit = db.execute(delete(AuditEvent).where(AuditEvent.at < now - AUDIT_TTL))
    curation_audit = db.execute(delete(CurationAuditEvent).where(CurationAuditEvent.at < now - AUDIT_TTL))
    tombstones = db.execute(delete(TripTombstone).where(TripTombstone.deleted_at < now - TOMBSTONE_TTL))
    ai_usage = db.execute(delete(AIUsage).where(AIUsage.created_at < now - AI_USAGE_TTL))
    ai_unlinked = db.execute(
        update(AIUsage)
        .where(
            AIUsage.created_at < now - AI_USAGE_LINK_TTL,
            (AIUsage.user_id.is_not(None)) | (AIUsage.trip_id.is_not(None)),
        )
        .values(user_id=None, trip_id=None)
    )
    ai_stale = db.execute(
        update(AIUsage)
        .where(AIUsage.status == "reserved", AIUsage.created_at < now - AI_RESERVATION_TTL)
        .values(status="error")
    )
    # Judged against each provider's current licence: revoked storage or a newly added cap applies at once.
    snapshots = [snap for snap in db.scalars(select(SourceSnapshot)) if not snapshot_allowed(db, snap, now)]
    for snap in snapshots:
        db.delete(snap)
    db.commit()
    return {
        "idempotency_deleted": idem.rowcount or 0,  # type: ignore[attr-defined]
        "proposal_text_redacted": redacted,
        "audit_deleted": audit.rowcount or 0,  # type: ignore[attr-defined]
        "curation_audit_deleted": curation_audit.rowcount or 0,  # type: ignore[attr-defined]
        "tombstones_deleted": tombstones.rowcount or 0,  # type: ignore[attr-defined]
        "ai_usage_deleted": ai_usage.rowcount or 0,  # type: ignore[attr-defined]
        "ai_usage_unlinked": ai_unlinked.rowcount or 0,  # type: ignore[attr-defined]
        "ai_usage_reservations_expired": ai_stale.rowcount or 0,  # type: ignore[attr-defined]
        "snapshots_deleted": len(snapshots),
    }
