"""Business logic. Every state change that matters is gated by deterministic validators."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from sqlalchemy import func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .engine.content import BookingView, Itinerary, bookings_hash, content_hash
from .engine.diff import diff_itineraries
from .engine.normalize import normalize
from .engine.ops import OpError, apply_ops, parse_ops
from .engine.validators import (
    ACK_RESOLUTIONS,
    VALIDATOR_SET_VERSION,
    Issue,
    ProfileView,
    ValidationContext,
    publish_blockers,
    travel_ready_blockers,
    validate,
)
from .live_intel.contracts import RoutingProvider
from .models import (
    SERVER_INSTANCE_SINGLETON,
    Acknowledgement,
    AIConsent,
    AuditEvent,
    Booking,
    RawImport,
    ServerInstance,
    TravelerProfile,
    Trip,
    TripVersion,
    User,
    new_id,
    utcnow,
)
from .places import service as place_service
from .proposers.ai import MOCK_DISPLAY_NAME

if TYPE_CHECKING:
    from .ai.provider import LLMProvider

PUBLISHED_STATUSES = ("published_unverified", "travel_ready")
# Bumped when consent became provider-specific (WP-ARCH): earlier grants named no provider and no longer count.
CONSENT_POLICY_VERSION = "2026-12-13.1"
CONSENT_SCOPES = ("ai_edit_proposals", "share_profiles_with_ai")


def consent_texts_for(display_name: str) -> dict[str, str]:
    """The exact consent texts for one AI provider. They name who processes the data, so a different provider has a
    different text (and sha256) and needs a fresh grant."""
    return {
        "ai_edit_proposals": (
            f"Allow the AI assistant to process this trip's dates, day numbers, place names and the change you type, "
            f"in order to propose itinerary edits. This data is processed by {display_name}. If the server switches "
            f"to a different AI provider you will be asked again. Proposals are never applied or published without "
            f"your explicit approval. You can revoke this at any time."
        ),
        "share_profiles_with_ai": (
            f"Also share each traveler's label, pet status, mobility needs and pace with the AI assistant, processed "
            f"by {display_name}. Ages, allergies and diet are never shared. Avoid putting other personal details in "
            f"traveler labels. You can revoke this at any time."
        ),
    }


# Texts for the default (mock) provider; kept as a module constant for callers and tests that grant under it.
CONSENT_TEXTS: dict[str, str] = consent_texts_for(MOCK_DISPLAY_NAME)


def consent_text_version(provider_id: str) -> str:
    return f"{provider_id}:{CONSENT_POLICY_VERSION}"


def http(status: int, code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def audit(db: Session, user_id: str, trip_id: str | None, action: str, **payload: Any) -> None:
    db.add(AuditEvent(user_id=user_id, trip_id=trip_id, action=action, payload=payload))


def ensure_user(db: Session, user_id: str) -> User:
    user = db.get(User, user_id)
    if user is None:
        user = User(id=user_id)
        db.add(user)
        db.flush()
    return user


def server_instance_id(db: Session) -> str:
    """This database's random instance id (one row in `server_instance`, inserted by migration 0006).

    The id is created once per database: by migration 0006 when the schema is built by migrations, or lazily here on
    first use when it was built with create_all (tests). It therefore changes when the database is rebuilt from
    scratch, and is kept by a backup restore or a clone (the row is copied with the data).

    The lazy insert runs in the caller's session as `INSERT ... ON CONFLICT DO NOTHING` (a SAVEPOINT on other
    dialects), so a concurrent request that wins the insert is simply read back. When this call did insert the row
    it commits the session at once, so a read-only route that never commits cannot roll the id back and every
    caller sees the same id. Call it before the request writes anything, as that commit would include those
    writes."""
    row = db.get(ServerInstance, SERVER_INSTANCE_SINGLETON)
    if row is not None:
        return row.instance_id
    values = {"singleton": SERVER_INSTANCE_SINGLETON, "instance_id": new_id(), "created_at": utcnow()}
    dialect = db.get_bind().dialect.name
    if dialect in ("postgresql", "sqlite"):
        upsert = pg_insert if dialect == "postgresql" else sqlite_insert
        stmt = (
            upsert(ServerInstance)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["singleton"])
            .returning(ServerInstance.instance_id)
        )
        # RETURNING, not rowcount: psycopg reports rowcount -1 for this statement, which left the row uncommitted
        # (a new id on every request, and a second session blocked on the first one's uncommitted insert).
        inserted = db.execute(stmt).first() is not None
    else:
        try:
            with db.begin_nested():
                db.execute(insert(ServerInstance).values(**values))
            inserted = True
        except IntegrityError:
            inserted = False  # another request created it first; use theirs
    if inserted:
        db.commit()
    # Under READ COMMITTED (the default; nothing changes it) a session that lost the race sees the winner's row here.
    instance = db.scalar(
        select(ServerInstance.instance_id).where(ServerInstance.singleton == SERVER_INSTANCE_SINGLETON)
    )
    if instance is None:
        raise RuntimeError("server_instance row could not be created")
    return instance


def get_trip(db: Session, user_id: str, trip_id: str, *, lock: bool = False) -> Trip:
    stmt = select(Trip).where(Trip.id == trip_id, Trip.owner_id == user_id)
    if lock:
        stmt = stmt.with_for_update()
    trip = db.scalars(stmt).first()
    if trip is None:  # 404 for both missing and not-owned: do not leak existence
        raise http(404, "TRIP_NOT_FOUND", "Trip not found")
    return trip


def get_version(db: Session, trip: Trip, version_id: str) -> TripVersion:
    v = db.get(TripVersion, version_id)
    if v is None or v.trip_id != trip.id:
        raise http(404, "VERSION_NOT_FOUND", "Version not found")
    return v


def booking_views(db: Session, trip_id: str) -> list[BookingView]:
    rows = db.scalars(select(Booking).where(Booking.trip_id == trip_id).order_by(Booking.day_date, Booking.id))
    return [
        BookingView(
            id=b.id,
            day_date=b.day_date,
            kind=b.kind,
            label=b.label,
            raw_text=b.raw_text,
            planned_local_time=b.planned_local_time,
            time_qualifier=b.time_qualifier,
            planned_tz=b.planned_tz,
            tz_status=b.tz_status,
            status=b.status,
            is_hard=b.is_hard,
        )
        for b in rows
    ]


def profile_views(db: Session, trip_id: str) -> list[ProfileView]:
    rows = db.scalars(select(TravelerProfile).where(TravelerProfile.trip_id == trip_id))
    return [
        ProfileView(
            id=p.id,
            label=p.label,
            is_pet=p.is_pet,
            mobility_needs=tuple(p.mobility_needs),
            allergies=tuple(p.allergies),
            diet=tuple(p.diet),
        )
        for p in rows
    ]


def raw_imports_intact(db: Session, trip_id: str) -> bool:
    rows = db.scalars(select(RawImport).where(RawImport.trip_id == trip_id)).all()
    return bool(rows) and all(sha256_text(r.payload_text) == r.payload_sha256 for r in rows)


def acked_fingerprints(db: Session, trip_id: str) -> set[str]:
    return set(db.scalars(select(Acknowledgement.fingerprint).where(Acknowledgement.trip_id == trip_id)))


# --- import -------------------------------------------------------------------------------------
def import_trip(db: Session, user_id: str, payload_text: str, source_label: str, source_type: str) -> Trip:
    try:
        raw = json.loads(payload_text)
    except json.JSONDecodeError as err:
        raise http(422, "IMPORT_NOT_JSON", f"Import payload is not valid JSON: {err.msg}") from err
    sha = sha256_text(payload_text)
    trip_id = new_id()
    try:
        normalized = normalize(raw, trip_id)
    except ValueError as err:
        raise http(
            422, "IMPORT_SCHEMA_INVALID", "Import does not match the supported trip schema", errors=str(err)[:2000]
        ) from err
    it = normalized.itinerary
    trip = Trip(id=trip_id, owner_id=user_id, title=normalized.title, start_date=it.start_date, end_date=it.end_date)
    db.add(trip)
    db.flush()
    db.add(
        RawImport(
            trip_id=trip.id,
            source_type=source_type,
            source_label=source_label,
            payload_text=payload_text,
            payload_sha256=sha,
            imported_by=user_id,
        )
    )
    for b in normalized.bookings:
        db.add(
            Booking(
                id=b.id,
                trip_id=trip.id,
                day_date=b.day_date,
                kind=b.kind,
                label=b.label,
                raw_text=b.raw_text,
                planned_local_time=b.planned_local_time,
                time_qualifier=b.time_qualifier,
                planned_tz=None,
                tz_status="unknown",
                status="user_declared",
                is_hard=True,
                source_pointer=f"raw:{sha[:12]}",
            )
        )
    db.add(
        TripVersion(
            trip_id=trip.id,
            version_number=1,
            status="imported",
            origin="import",
            content=it.model_dump(mode="json"),
            content_sha256=content_hash(it),
            created_by=user_id,
        )
    )
    audit(db, user_id, trip.id, "trip.imported", raw_sha256=sha, unparsed=normalized.unparsed)
    return trip


# --- validation ---------------------------------------------------------------------------------
@dataclass
class ValidationReport:
    issues: list[Issue]
    acked: set[str]
    publish_blockers: list[Issue]
    travel_ready_blockers: list[Issue]

    def as_json(self, version_id: str, revision: int, sha: str) -> dict[str, Any]:
        return {
            "version_id": version_id,
            "revision": revision,
            "content_sha256": sha,
            "validator_set_version": VALIDATOR_SET_VERSION,
            "issues": [{**i.model_dump(), "acknowledged": i.fingerprint in self.acked} for i in self.issues],
            "publishable": not self.publish_blockers,
            "publish_blockers": [i.fingerprint for i in self.publish_blockers],
            "travel_ready": not self.travel_ready_blockers,
            "travel_ready_blocker_count": len(self.travel_ready_blockers),
        }


def run_validation(
    db: Session, trip: Trip, version: TripVersion, routing: RoutingProvider, now: datetime
) -> ValidationReport:
    return validate_itinerary(db, trip, Itinerary.model_validate(version.content), routing, now)


def validate_itinerary(
    db: Session, trip: Trip, it: Itinerary, routing: RoutingProvider, now: datetime
) -> ValidationReport:
    place_ids = {s.place_id for d in it.days for s in d.stops if s.place_id}
    anc = place_service.ancestors_map(db) if place_ids else {}
    ctx = ValidationContext(
        bookings=booking_views(db, trip.id),
        now=now,
        profiles=profile_views(db, trip.id),
        routing=routing,
        raw_import_intact=raw_imports_intact(db, trip.id),
        places=place_service.refs_for(db, place_ids),
        place_ancestors={pid: anc.get(pid, set()) for pid in place_ids},
        place_events=place_service.events_for(db, place_ids, anc),
    )
    issues = validate(it, ctx)
    acked = acked_fingerprints(db, trip.id)
    return ValidationReport(issues, acked, publish_blockers(issues, acked), travel_ready_blockers(issues, acked))


# --- versions -----------------------------------------------------------------------------------
def next_version_number(db: Session, trip_id: str) -> int:
    current = db.scalar(select(func.max(TripVersion.version_number)).where(TripVersion.trip_id == trip_id))
    return int(current or 0) + 1


def create_draft(db: Session, user_id: str, trip: Trip, base: TripVersion) -> TripVersion:
    v = TripVersion(
        trip_id=trip.id,
        version_number=next_version_number(db, trip.id),
        parent_version_id=base.id,
        status="draft",
        origin="manual",
        content=copy.deepcopy(base.content),
        content_sha256=base.content_sha256,
        created_by=user_id,
    )
    db.add(v)
    db.flush()
    audit(db, user_id, trip.id, "version.draft_created", version_id=v.id, base_version_id=base.id)
    return v


def require_draft(v: TripVersion, expected_revision: int) -> None:
    if v.status != "draft":
        raise http(409, "VERSION_NOT_EDITABLE", f"Version is {v.status}; create a new draft to edit it")
    if v.revision != expected_revision:
        raise http(409, "REVISION_CONFLICT", "Version changed since you loaded it", current_revision=v.revision)


def apply_to_draft(db: Session, user_id: str, v: TripVersion, raw_ops: Any, origin: str) -> Itinerary:
    try:
        ops = parse_ops(raw_ops)
        check_place_links(db, ops)
        new = apply_ops(Itinerary.model_validate(v.content), ops, origin)  # type: ignore[arg-type]
    except OpError as err:
        raise http(422, err.code, str(err), op_index=err.index) from err
    except ValueError as err:
        raise http(
            422, "OPS_SCHEMA_INVALID", "Edit operations failed schema validation", errors=str(err)[:2000]
        ) from err
    v.content = new.model_dump(mode="json")
    v.content_sha256 = content_hash(new)
    v.revision += 1
    v.origin = origin if v.origin in ("manual", origin) else "mixed"
    audit(
        db,
        user_id,
        v.trip_id,
        "version.ops_applied",
        version_id=v.id,
        origin=origin,
        ops=[o.op for o in ops],
        revision=v.revision,
    )
    return new


def check_place_links(db: Session, ops: list[Any]) -> None:
    for op in ops:
        if getattr(op, "op", None) == "resolve_place" and op.place_id is not None:
            ref = place_service.refs_for(db, {op.place_id}).get(op.place_id)
            if ref is None or ref.status in ("merged", "retired"):
                raise OpError("PLACE_NOT_LINKABLE", "Choose an existing, current catalog place")


def preview_ops(v: TripVersion, raw_ops: Any, origin: str) -> tuple[Itinerary | None, str | None, str | None]:
    """Apply ops to a copy. Returns (itinerary, error_code, error_message); never mutates."""
    try:
        ops = parse_ops(raw_ops)
        return apply_ops(Itinerary.model_validate(v.content), ops, origin), None, None  # type: ignore[arg-type]
    except OpError as err:
        return None, err.code, str(err)
    except ValueError as err:
        return None, "OPS_SCHEMA_INVALID", str(err)[:500]


def diff_versions(db: Session, trip: Trip, before: TripVersion, after: TripVersion) -> dict[str, Any]:
    return diff_itineraries(
        Itinerary.model_validate(before.content), Itinerary.model_validate(after.content), booking_views(db, trip.id)
    )


def publish(
    db: Session,
    user_id: str,
    trip: Trip,
    v: TripVersion,
    expected_revision: int,
    content_sha256: str,
    routing: RoutingProvider,
) -> dict[str, Any]:
    require_draft(v, expected_revision)
    if v.content_sha256 != content_sha256:
        raise http(409, "CONTENT_MISMATCH", "You approved different content than the server holds")
    parent_ok = (v.parent_version_id == trip.published_version_id) if trip.published_version_id else True
    if not parent_ok:
        raise http(
            409,
            "STALE_BASE",
            "Another version was published after this draft was created; "
            "create a new draft from the current published version",
        )
    now = utcnow()
    report = run_validation(db, trip, v, routing, now)
    if report.publish_blockers:
        raise http(
            409,
            "VALIDATION_BLOCKED",
            "This version has unresolved blocking issues",
            blockers=[
                {
                    "code": i.code,
                    "subject": i.subject,
                    "message": i.message,
                    "fingerprint": i.fingerprint,
                    "ackable": i.ackable,
                }
                for i in report.publish_blockers
            ],
        )
    status = "travel_ready" if not report.travel_ready_blockers else "published_unverified"
    approved_bookings = booking_views(db, trip.id)
    if trip.published_version_id:
        prev = db.get(TripVersion, trip.published_version_id)
        if prev is not None:
            prev.status = "superseded"
            prev.superseded_at = now
            # Flush now: the one-published-version unique index is checked per row, and UPDATE order
            # within a single flush is by primary key, not by statement order.
            db.flush()
    v.status = status
    v.published_by = user_id
    v.published_at = now
    v.approval = {
        "approved_by": user_id,
        "approved_at": now.isoformat(),
        "revision": v.revision,
        "content_sha256": v.content_sha256,
        "validator_set_version": VALIDATOR_SET_VERSION,
        "bookings_sha256": bookings_hash(approved_bookings),
        "bookings_snapshot": [b.model_dump(mode="json") for b in approved_bookings],
        "acknowledged": sorted(i.fingerprint for i in report.issues if i.fingerprint in report.acked),
        "travel_ready_blocker_count": len(report.travel_ready_blockers),
    }
    trip.published_version_id = v.id
    audit(db, user_id, trip.id, "version.published", version_id=v.id, status=status)
    return report.as_json(v.id, v.revision, v.content_sha256)


def acknowledge(
    db: Session, user_id: str, trip: Trip, v: TripVersion, fingerprint: str, resolution: str, routing: RoutingProvider
) -> Acknowledgement:
    report = run_validation(db, trip, v, routing, utcnow())
    issue = next((i for i in report.issues if i.fingerprint == fingerprint), None)
    if issue is None:
        raise http(404, "ISSUE_NOT_FOUND", "No current issue with that fingerprint on this version")
    if not issue.ackable:
        raise http(422, "ISSUE_NOT_ACKABLE", f"{issue.code} must be fixed, not acknowledged")
    allowed = ACK_RESOLUTIONS.get(issue.code, frozenset())
    if resolution not in allowed:
        raise http(422, "ACK_RESOLUTION_INVALID", f"{issue.code} accepts: {sorted(allowed)}")
    existing = db.scalars(
        select(Acknowledgement).where(Acknowledgement.trip_id == trip.id, Acknowledgement.fingerprint == fingerprint)
    ).first()
    if existing:
        return existing
    ack = Acknowledgement(
        trip_id=trip.id, fingerprint=fingerprint, code=issue.code, resolution=resolution, acknowledged_by=user_id
    )
    db.add(ack)
    audit(
        db,
        user_id,
        trip.id,
        "issue.acknowledged",
        code=issue.code,
        fingerprint=fingerprint,
        resolution=resolution,
        version_id=v.id,
    )
    return ack


def version_is_stale(db: Session, trip: Trip, v: TripVersion) -> bool:
    """A published version whose fixed times (bookings) changed after approval."""
    if v.status not in PUBLISHED_STATUSES or not v.approval:
        return False
    return bool(v.approval.get("bookings_sha256") != bookings_hash(booking_views(db, trip.id)))


def published_is_stale(db: Session, trip: Trip) -> bool:
    if not trip.published_version_id:
        return False
    v = db.get(TripVersion, trip.published_version_id)
    return v is not None and version_is_stale(db, trip, v)


# --- consent ------------------------------------------------------------------------------------
def current_consent_sha256(provider: LLMProvider, scope: str) -> str:
    """sha256 of the exact text a grant for `scope` must reference under `provider` right now."""
    return sha256_text(consent_texts_for(provider.display_name)[scope])


def consent_is_current(row: AIConsent, provider: LLMProvider | None) -> bool:
    """True when this (unrevoked) grant would satisfy `has_consent` now: same provider id, current policy and the
    exact text the running provider shows for that scope. No provider (AI off): nothing is current."""
    if provider is None or row.revoked_at is not None or row.scope not in CONSENT_SCOPES:
        return False
    return (
        row.provider_id == provider.provider_id
        and row.policy_version == CONSENT_POLICY_VERSION
        and row.consent_text_sha256 == current_consent_sha256(provider, row.scope)
    )


def active_consents(db: Session, user_id: str, trip_id: str) -> list[AIConsent]:
    """Every unrevoked grant of this user for this trip, whichever provider, policy or text it was given under."""
    return list(
        db.scalars(
            select(AIConsent)
            .where(AIConsent.user_id == user_id, AIConsent.trip_id == trip_id, AIConsent.revoked_at.is_(None))
            .order_by(AIConsent.granted_at, AIConsent.id)
        )
    )


def has_consent(db: Session, user_id: str, trip_id: str, scope: str, provider: LLMProvider | None) -> bool:
    """Active consent for this scope, given under the current policy, to the provider now running, for the exact text
    it shows now (so a changed display name needs a fresh grant). Rows from another provider, an older policy, another
    text or before consent named a provider (NULL) do not count. No provider: never consented."""
    if provider is None:
        return False
    return (
        db.scalars(
            select(AIConsent).where(
                AIConsent.user_id == user_id,
                AIConsent.trip_id == trip_id,
                AIConsent.scope == scope,
                AIConsent.revoked_at.is_(None),
                AIConsent.policy_version == CONSENT_POLICY_VERSION,
                AIConsent.provider_id == provider.provider_id,
                AIConsent.consent_text_sha256 == current_consent_sha256(provider, scope),
            )
        ).first()
        is not None
    )


def revoke_superseded_consents(
    db: Session, user_id: str, trip_id: str, provider: LLMProvider, now: datetime
) -> list[AIConsent]:
    """Revoke this user's active grants for the trip that are not current for `provider` (another provider, an older
    policy or text, legacy rows without a provider). Called when a grant is given, so switching A -> B -> A can never
    revive A's old grant. Returns the revoked rows (the caller audits them)."""
    stale = [row for row in active_consents(db, user_id, trip_id) if not consent_is_current(row, provider)]
    for row in stale:
        row.revoked_at = now
    return stale
