"""Server-side retention policy (see docs/PRIVACY.md). Run `scripts/purge_expired.py` on a schedule.

- idempotency records (may contain full responses incl. traveler profiles and reservation property names,
  addresses and dates; confirmation numbers are only ever stored masked): 24 hours
- free text typed into change requests: redacted 30 days after the proposal is decided
- audit events (trip and curation): 400 days (covers one trip-planning cycle plus a dispute window)
- AI usage rows (counts only, no text; feed rate limits and the monthly budget): 400 days, same window as audit;
  trip deletion only detaches them (trip_id NULL) and account deletion anonymises them (user_id NULL)
- source snapshots: deleted once the provider's current licence no longer allows keeping them (storage revoked or
  cache period over)
Trips, versions, profiles and raw imports are kept until the user deletes them.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import AIUsage, AuditEvent, EditProposal, IdempotencyRecord
from .places.curation import snapshot_allowed
from .places.models import CurationAuditEvent, SourceSnapshot

IDEMPOTENCY_TTL = timedelta(hours=24)
PROPOSAL_TEXT_TTL = timedelta(days=30)
AUDIT_TTL = timedelta(days=400)
AI_USAGE_TTL = AUDIT_TTL
REDACTED = "[redacted by retention policy]"


def purge_expired(db: Session, now: datetime) -> dict[str, int]:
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
    ai_usage = db.execute(delete(AIUsage).where(AIUsage.created_at < now - AI_USAGE_TTL))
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
        "ai_usage_deleted": ai_usage.rowcount or 0,  # type: ignore[attr-defined]
        "snapshots_deleted": len(snapshots),
    }
