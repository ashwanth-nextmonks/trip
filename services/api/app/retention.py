"""Server-side retention policy (see docs/PRIVACY.md). Run `scripts/purge_expired.py` on a schedule.

- idempotency records (may contain full responses incl. traveler profiles and reservation property names,
  addresses and dates; confirmation numbers are only ever stored masked): 24 hours
- free text typed into change requests: redacted 30 days after the proposal is decided
- audit events: 400 days (covers one trip-planning cycle plus a dispute window)
Trips, versions, profiles and raw imports are kept until the user deletes them.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import AuditEvent, EditProposal, IdempotencyRecord

IDEMPOTENCY_TTL = timedelta(hours=24)
PROPOSAL_TEXT_TTL = timedelta(days=30)
AUDIT_TTL = timedelta(days=400)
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
    db.commit()
    return {
        "idempotency_deleted": idem.rowcount or 0,  # type: ignore[attr-defined]
        "proposal_text_redacted": redacted,
        "audit_deleted": audit.rowcount or 0,  # type: ignore[attr-defined]
    }
