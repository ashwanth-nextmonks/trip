"""/v1 HTTP API: import, travelers, consent, versions, proposals, validation, approval, AI status."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema
from sqlalchemy import CursorResult, select
from sqlalchemy import delete as sa_delete
from sqlalchemy import update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import services as svc
from .ai import budget
from .ai.provider import LLMProvider, LLMTimeoutError
from .ai.registry import check_provider
from .auth import OIDC_USER_PREFIX, InvalidTokenError, TokenVerifier, VerifierUnavailableError
from .config import FIXTURE_PATH
from .engine.content import Itinerary, canonical_json, content_hash
from .engine.diff import diff_itineraries
from .engine.ops import EditOpList
from .engine.timezones import is_valid_zone
from .live_intel.contracts import LIVE_INTEL_MODELS, RoutingProvider
from .models import (
    AIConsent,
    AIUsage,
    AuditEvent,
    Booking,
    EditProposal,
    IdempotencyRecord,
    RawImport,
    TravelerProfile,
    Trip,
    TripTombstone,
    TripVersion,
    User,
    utcnow,
)
from .proposers import ai, rule_parser
from .retention import IDEMPOTENCY_TTL, TOMBSTONE_TTL

router = APIRouter(prefix="/v1")
AI_UNPARSED_MESSAGE = (
    "The assistant could not turn this into supported edits. Try rephrasing, or use one of the "
    "supported commands (GET /v1/meta/parser-commands)."
)


# --- dependencies -------------------------------------------------------------------------------
def get_db(request: Request) -> Iterator[Session]:
    yield from request.app.state.db.session()


def get_routing(request: Request) -> RoutingProvider:
    return request.app.state.routing  # type: ignore[no-any-return]


def _bearer_challenge(message: str, *, invalid: bool) -> HTTPException:
    """401 with an RFC 6750 challenge. Never echoes the token or any claim."""
    challenge = 'Bearer error="invalid_token"' if invalid else 'Bearer realm="trip-api"'
    return HTTPException(401, {"code": "UNAUTHENTICATED", "message": message}, headers={"WWW-Authenticate": challenge})


def _oidc_user(request: Request) -> str:
    verifier: TokenVerifier | None = getattr(request.app.state, "token_verifier", None)
    if verifier is None:
        raise svc.http(503, "AUTH_UNAVAILABLE", "Sign-in is not available right now")
    values = request.headers.getlist("authorization")
    if len(values) > 1:
        # Authorization is not list-valued (RFC 9110 s5.3): two credentials are ambiguous, never "use the first".
        raise _bearer_challenge("Send exactly one Authorization header", invalid=True)
    header = values[0] if values else ""
    if not header:
        raise _bearer_challenge("Sign in required (Authorization: Bearer token)", invalid=False)
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or " " in token:
        raise _bearer_challenge("Authorization header must be 'Bearer <token>'", invalid=True)
    try:
        return verifier.verify(token).user_id
    except InvalidTokenError as err:
        raise _bearer_challenge("The sign-in token is invalid or expired; sign in again", invalid=True) from err
    except VerifierUnavailableError as err:
        raise svc.http(503, "AUTH_UNAVAILABLE", "Sign-in cannot be verified right now; try again later") from err


DEV_USER_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def current_user(
    request: Request,
    x_dev_user: Annotated[
        str | None,
        # Publish the dev-header shape in the contract without validating it here: the check runs in the dev branch
        # below, so OIDC mode can ignore a malformed X-Dev-User instead of answering 422.
        WithJsonSchema({"anyOf": [{"pattern": DEV_USER_PATTERN.pattern, "type": "string"}, {"type": "null"}]}),
        Header(),
    ] = None,
) -> str:
    settings = request.app.state.settings
    if settings.auth_mode == "oidc":
        # X-Dev-User is ignored, even when malformed: only a verified bearer token identifies a user.
        return _oidc_user(request)
    if settings.auth_mode != "dev":
        raise svc.http(503, "AUTH_UNAVAILABLE", "Authentication is not configured")
    # Development-only authentication. Re-checked per request so no code path can enable it elsewhere.
    if not settings.dev_auth_allowed:
        raise svc.http(503, "AUTH_UNAVAILABLE", "Development authentication is disabled in this environment")
    if not x_dev_user:
        raise svc.http(401, "UNAUTHENTICATED", "X-Dev-User header required (development auth)")
    if not DEV_USER_PATTERN.fullmatch(x_dev_user):
        # Same shape as FastAPI's own header validation error, which this check replaced (kept for clients/tests).
        raise RequestValidationError(
            [
                {
                    "type": "string_pattern_mismatch",
                    "loc": ("header", "x-dev-user"),
                    "msg": f"String should match pattern '{DEV_USER_PATTERN.pattern}'",
                }
            ]
        )
    if x_dev_user.lower().startswith(OIDC_USER_PREFIX):
        # The oidc_ namespace belongs to verified sign-ins; a dev header must not impersonate one.
        raise svc.http(401, "UNAUTHENTICATED", "X-Dev-User values starting with 'oidc_' are reserved")
    return x_dev_user


def ai_provider(request: Request) -> LLMProvider | None:
    """The running AI provider (None = disabled). `app.state.model_client` may hold a full LLMProvider or a legacy
    text client (wrapped under the mock identity)."""
    client = request.app.state.model_client
    return None if client is None else ai.as_provider(client)


DB = Annotated[Session, Depends(get_db)]
UserId = Annotated[str, Depends(current_user)]
Routing = Annotated[RoutingProvider, Depends(get_routing)]
IdemKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=100)]


def idempotent(
    db: Session,
    user_id: str,
    key: str,
    endpoint: str,
    body: Any,
    fn: Callable[[], tuple[int, Any]],
    trip_id: str | None = None,
) -> JSONResponse:
    """Run a write once per (user, key) within IDEMPOTENCY_TTL. Same key + same body replays; a different
    body is rejected. Records are tied to the trip so deleting the trip deletes the stored responses."""
    now = utcnow()
    db.execute(sa_delete(IdempotencyRecord).where(IdempotencyRecord.created_at < now - IDEMPOTENCY_TTL))
    request_sha = hashlib.sha256(canonical_json({"endpoint": endpoint, "body": body}).encode()).hexdigest()
    prior = db.scalars(
        select(IdempotencyRecord).where(IdempotencyRecord.user_id == user_id, IdempotencyRecord.key == key)
    ).first()
    if prior is not None:
        if prior.request_sha256 != request_sha:
            raise svc.http(422, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key was used for a different request")
        return JSONResponse(prior.response, status_code=prior.status_code, headers={"Idempotent-Replay": "true"})
    svc.ensure_user(db, user_id)
    status, payload = fn()
    db.add(
        IdempotencyRecord(
            user_id=user_id,
            key=key,
            endpoint=endpoint,
            request_sha256=request_sha,
            status_code=status,
            response=payload,
            trip_id=trip_id or (payload.get("id") if endpoint.startswith("import") else None),
        )
    )
    try:
        db.commit()
    except IntegrityError as err:  # concurrent duplicate key
        db.rollback()
        raise svc.http(409, "IDEMPOTENCY_CONFLICT", "Concurrent request with the same Idempotency-Key") from err
    return JSONResponse(payload, status_code=status)


def iso(dt: datetime | None) -> str | None:
    """ISO 8601 with offset. Stored values are UTC; SQLite returns them naive."""
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).isoformat()


# --- serializers --------------------------------------------------------------------------------
def trip_json(db: Session, t: Trip) -> dict[str, Any]:
    versions = db.scalars(
        select(TripVersion).where(TripVersion.trip_id == t.id).order_by(TripVersion.version_number)
    ).all()
    drafts = [v.id for v in versions if v.status == "draft"]
    return {
        "id": t.id,
        "title": t.title,
        "start_date": t.start_date.isoformat(),
        "end_date": t.end_date.isoformat(),
        "published_version_id": t.published_version_id,
        "imported_version_id": versions[0].id if versions else None,
        "open_draft_ids": drafts,
        # True when fixed times changed after the user approved the published version. The published
        # version is then out of date and must be re-reviewed via a new draft; it is never auto-updated.
        "published_version_stale": svc.published_is_stale(db, t),
    }


def version_json(v: TripVersion, *, content: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": v.id,
        "trip_id": v.trip_id,
        "version_number": v.version_number,
        "status": v.status,
        "revision": v.revision,
        "origin": v.origin,
        "parent_version_id": v.parent_version_id,
        "content_sha256": v.content_sha256,
        "created_by": v.created_by,
        "created_at": iso(v.created_at),
        "published_at": iso(v.published_at),
        "approval": v.approval,
    }
    if content:
        out["content"] = v.content
    return out


def booking_json(b: Booking) -> dict[str, Any]:
    return {
        "id": b.id,
        "day_date": b.day_date.isoformat(),
        "kind": b.kind,
        "label": b.label,
        "raw_text": b.raw_text,
        "planned_local_time": b.planned_local_time,
        "time_qualifier": b.time_qualifier,
        "planned_tz": b.planned_tz,
        "tz_status": b.tz_status,
        "status": b.status,
        "is_hard": b.is_hard,
        "revision": b.revision,
        "time_provenance": "user_provided" if b.planned_local_time else "none",
    }


def profile_json(p: TravelerProfile) -> dict[str, Any]:
    return {
        "id": p.id,
        "label": p.label,
        "age_years": p.age_years,
        "is_pet": p.is_pet,
        "pet_species": p.pet_species,
        "mobility_needs": p.mobility_needs,
        "allergies": p.allergies,
        "diet": p.diet,
        "pace": p.pace,
        "revision": p.revision,
    }


def proposal_json(p: EditProposal) -> dict[str, Any]:
    return {
        "id": p.id,
        "version_id": p.version_id,
        "base_revision": p.base_revision,
        "proposer": p.proposer,
        "model_id": p.model_id,
        "input_text": p.input_text,
        "ops": p.ops,
        "parse_status": p.parse_status,
        "messages": p.parse_messages,
        "preview": p.preview,
        "status": p.status,
        "requires_user_approval": True,
    }


# --- import & trips -----------------------------------------------------------------------------
class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_label: str = Field(min_length=1, max_length=300)
    payload_text: str = Field(min_length=2, max_length=500_000, description="Exact original JSON text")


@router.post("/trips/import", status_code=201)
def import_trip(body: ImportRequest, db: DB, user: UserId, key: IdemKey) -> JSONResponse:
    def run() -> tuple[int, Any]:
        trip = svc.import_trip(db, user, body.payload_text, body.source_label, "screenshot_json")
        db.flush()
        return 201, trip_json(db, trip)

    return idempotent(db, user, key, "import", body.model_dump(), run)


@router.post("/trips/import-pilot-fixture", status_code=201)
def import_fixture(db: DB, user: UserId, key: IdemKey) -> JSONResponse:
    """Development helper: import fixtures/vegas_2026.json byte-for-byte."""
    text = FIXTURE_PATH.read_bytes().decode("utf-8")

    def run() -> tuple[int, Any]:
        trip = svc.import_trip(db, user, text, "fixtures/vegas_2026.json (user screenshots)", "screenshot_json")
        db.flush()
        return 201, trip_json(db, trip)

    return idempotent(db, user, key, "import-fixture", {}, run)


@router.get("/trips")
def list_trips(db: DB, user: UserId) -> list[dict[str, Any]]:
    trips = db.scalars(select(Trip).where(Trip.owner_id == user).order_by(Trip.created_at)).all()
    return [trip_json(db, t) for t in trips]


@router.get("/trips/{trip_id}")
def get_trip(trip_id: str, db: DB, user: UserId) -> dict[str, Any]:
    trip = svc.get_trip(db, user, trip_id)
    bookings = db.scalars(select(Booking).where(Booking.trip_id == trip.id).order_by(Booking.day_date)).all()
    return {**trip_json(db, trip), "bookings": [booking_json(b) for b in bookings]}


_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


class TripStatus(BaseModel):
    """Whether one of the caller's trips exists on this server or was deleted by them here. Never trip content."""

    model_config = ConfigDict(extra="forbid")
    trip_id: str
    state: Literal["active", "deleted"]
    deleted_at: str | None = Field(description="ISO 8601 UTC instant of the owner's delete; null while active")
    server_instance_id: str = Field(
        description=(
            "Random id of this server database. It changes when the database is rebuilt from scratch (a new "
            "migration run or create_all); a backup restore or clone keeps it"
        )
    )


SessionAuthMode = Literal["dev", "oidc"]  # config.AUTH_MODES


class SessionIdentity(BaseModel):
    """The caller's server-verified identity. A namespace discriminator for offline copies, not a credential."""

    model_config = ConfigDict(extra="forbid")
    owner_id: str = Field(
        description="Stable internal account id (users.id) of the verified caller; never an email or display name"
    )
    server_instance_id: str = Field(
        description="Random id of this server database; the same value GET /v1/trips/{trip_id}/status returns"
    )
    auth_mode: SessionAuthMode = Field(
        description=(
            "How the caller was authenticated: dev (development X-Dev-User) or oidc (verified bearer token). Clients "
            "must treat an unknown value as unverified; more modes may be added"
        )
    )


@router.get("/session", response_model=SessionIdentity)
def get_session(request: Request, db: DB, user: UserId, response: Response) -> SessionIdentity:
    """The identity the mobile app binds offline copies to: owner (the internal users.id) plus server instance.

    It is a namespace discriminator so copies saved under one account or one server database are never shown under
    another; it is not a credential and grants nothing. Under OIDC the owner is the internal users.id derived from
    the verified token's issuer + subject (app/auth.py oidc_user_id), never the raw subject, email or display name.
    Read-only: does not create the user."""
    instance = svc.server_instance_id(db)  # first: may insert (and commit) the singleton on a create_all database
    response.headers.update(_NO_STORE)
    return SessionIdentity(
        owner_id=user,
        server_instance_id=instance,
        auth_mode=cast(SessionAuthMode, request.app.state.settings.auth_mode),
    )


@router.get("/trips/{trip_id}/status", response_model=TripStatus)
def trip_status(trip_id: str, db: DB, user: UserId, response: Response) -> TripStatus:
    """Positive confirmation for offline copies. 200 active / 200 deleted (this owner deleted it on this server
    within the tombstone retention window); anything else, including another user's trip or tombstone, a tombstone
    older than the retention window and a database rebuilt from scratch, is the usual 404, so the answer never
    reveals whether someone else's trip exists. Read-only: does not create the user."""
    instance = svc.server_instance_id(db)  # first: may insert (and commit) the singleton on a create_all database
    trip = db.scalars(select(Trip.id).where(Trip.id == trip_id, Trip.owner_id == user)).first()
    # Same window as the purge job (which deletes deleted_at < now - TOMBSTONE_TTL), so the documented retention
    # holds even if the purge is not scheduled.
    tomb = (
        None
        if trip is not None
        else db.scalars(
            select(TripTombstone).where(
                TripTombstone.trip_id == trip_id,
                TripTombstone.owner_id == user,
                ~(TripTombstone.deleted_at < utcnow() - TOMBSTONE_TTL),
            )
        ).first()
    )
    if trip is None and tomb is None:
        err = svc.http(404, "TRIP_NOT_FOUND", "Trip not found")
        err.headers = dict(_NO_STORE)
        raise err
    response.headers.update(_NO_STORE)
    return TripStatus(
        trip_id=trip_id,
        state="active" if trip is not None else "deleted",
        deleted_at=iso(tomb.deleted_at) if tomb is not None else None,
        server_instance_id=instance,
    )


@router.delete("/trips/{trip_id}", status_code=204)
def delete_trip(trip_id: str, db: DB, user: UserId) -> Response:
    """Hard-delete a trip; FK cascades remove raw imports, versions, bookings, profiles and consents. A content-free
    tombstone is written in the same commit so the owner's other devices get positive confirmation via /status.
    Deleting an already-deleted trip stays 404 TRIP_NOT_FOUND (unchanged). Only the request whose DELETE actually
    removed the trip row writes the tombstone and the audit event: a concurrent delete that read the trip before the
    other committed removes nothing and gets the same 404, so `deleted_at` is never rewritten."""
    trip = svc.get_trip(db, user, trip_id, lock=True)
    db.execute(sa_delete(AuditEvent).where(AuditEvent.trip_id == trip.id))
    # Usage rows (counts only) are kept with the user so the rate limit and monthly budget survive the deletion.
    # Explicit (not just the FK's SET NULL) so behaviour does not depend on SQLite's foreign_keys pragma.
    db.execute(sa_update(AIUsage).where(AIUsage.trip_id == trip.id).values(trip_id=None))
    removed = cast("CursorResult[Any]", db.execute(sa_delete(Trip).where(Trip.id == trip.id, Trip.owner_id == user)))
    if removed.rowcount != 1:
        db.rollback()  # also undoes the usage detach above
        raise svc.http(404, "TRIP_NOT_FOUND", "Trip not found")
    db.add(TripTombstone(trip_id=trip.id, owner_id=user, deleted_at=utcnow()))
    svc.audit(db, user, None, "trip.deleted")
    db.commit()
    return Response(status_code=204)


@router.delete("/me", status_code=204)
def delete_me(db: DB, user: UserId) -> Response:
    """Erase the user and everything they own (trips, profiles, consents, audit and idempotency rows, and trip
    tombstones). No tombstones are written for the erased trips: the user's other devices then get 404 for them
    and must ask before removing an offline copy. AI usage rows (provider, model, status, token counts, timestamp;
    no content) are unlinked from your account (user and trip removed), not deleted, so the global monthly budget
    still counts their tokens; retention deletes them after 400 days."""
    db.execute(sa_delete(AuditEvent).where(AuditEvent.user_id == user))
    db.execute(sa_delete(IdempotencyRecord).where(IdempotencyRecord.user_id == user))
    db.execute(sa_delete(TripTombstone).where(TripTombstone.owner_id == user))
    db.execute(sa_update(AIUsage).where(AIUsage.user_id == user).values(user_id=None, trip_id=None))
    owned = select(Trip.id).where(Trip.owner_id == user)
    db.execute(sa_update(AIUsage).where(AIUsage.trip_id.in_(owned)).values(trip_id=None))  # any other caller's rows
    db.execute(sa_delete(Trip).where(Trip.owner_id == user))
    db.execute(sa_delete(User).where(User.id == user))
    db.commit()
    return Response(status_code=204)


@router.get("/trips/{trip_id}/raw-imports")
def list_raw_imports(trip_id: str, db: DB, user: UserId) -> list[dict[str, Any]]:
    trip = svc.get_trip(db, user, trip_id)
    rows = db.scalars(select(RawImport).where(RawImport.trip_id == trip.id)).all()
    return [
        {
            "id": r.id,
            "source_type": r.source_type,
            "source_label": r.source_label,
            "payload_sha256": r.payload_sha256,
            "imported_at": iso(r.imported_at),
            "intact": svc.sha256_text(r.payload_text) == r.payload_sha256,
            "payload_text": r.payload_text,
        }
        for r in rows
    ]


@router.get("/trips/{trip_id}/bookings")
def list_bookings(trip_id: str, db: DB, user: UserId) -> list[dict[str, Any]]:
    trip = svc.get_trip(db, user, trip_id)
    rows = db.scalars(select(Booking).where(Booking.trip_id == trip.id).order_by(Booking.day_date)).all()
    return [booking_json(b) for b in rows]


class BookingTimezoneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    iana_zone: str
    expected_revision: int
    confirm: Literal[True] = Field(description="User confirms the booking's own clock uses this zone")


@router.post("/trips/{trip_id}/bookings/{booking_id}/timezone")
def confirm_booking_timezone(
    trip_id: str, booking_id: str, body: BookingTimezoneRequest, db: DB, user: UserId, key: IdemKey
) -> JSONResponse:
    """Record which clock a user-provided booking time refers to. Time and date are never changed here."""

    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id, lock=True)
        b = db.get(Booking, booking_id)
        if b is None or b.trip_id != trip.id:
            raise svc.http(404, "BOOKING_NOT_FOUND", "Booking not found")
        if b.revision != body.expected_revision:
            raise svc.http(409, "REVISION_CONFLICT", "Booking changed", current_revision=b.revision)
        if b.tz_status == "user_confirmed":
            raise svc.http(
                409,
                "BOOKING_ALREADY_CONFIRMED",
                "This fixed time's clock is already confirmed and may be part of an approved plan. Changing a "
                "confirmed fixed time needs the booking-correction workflow (planned for M2).",
            )
        if not is_valid_zone(body.iana_zone):
            raise svc.http(422, "INVALID_TIMEZONE", f"{body.iana_zone!r} is not an IANA timezone")
        before = b.planned_tz
        b.planned_tz, b.tz_status = body.iana_zone, "user_confirmed"
        b.revision += 1
        b.updated_at = utcnow()
        svc.audit(db, user, trip.id, "booking.timezone_confirmed", booking_id=b.id, before=before, after=body.iana_zone)
        db.flush()
        return 200, {**booking_json(b), "published_version_stale": svc.published_is_stale(db, trip)}

    return idempotent(db, user, key, f"booking-tz:{booking_id}", body.model_dump(), run, trip_id=trip_id)


# --- travelers ----------------------------------------------------------------------------------
Pace = Literal["relaxed", "moderate", "packed", "unknown"]


class TravelerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=100)
    age_years: int | None = Field(default=None, ge=0, le=120)
    is_pet: bool = False
    pet_species: str | None = Field(default=None, max_length=50)
    mobility_needs: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=10)
    allergies: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=20)
    diet: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=10)
    pace: Pace = "unknown"


class TravelerPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int
    label: str | None = Field(default=None, min_length=1, max_length=100)
    age_years: int | None = Field(default=None, ge=0, le=120)
    is_pet: bool | None = None
    pet_species: str | None = Field(default=None, max_length=50)
    mobility_needs: list[Annotated[str, Field(max_length=100)]] | None = Field(default=None, max_length=10)
    allergies: list[Annotated[str, Field(max_length=100)]] | None = Field(default=None, max_length=20)
    diet: list[Annotated[str, Field(max_length=100)]] | None = Field(default=None, max_length=10)
    pace: Pace | None = None


@router.get("/trips/{trip_id}/travelers")
def list_travelers(trip_id: str, db: DB, user: UserId) -> list[dict[str, Any]]:
    trip = svc.get_trip(db, user, trip_id)
    rows = db.scalars(
        select(TravelerProfile).where(TravelerProfile.trip_id == trip.id).order_by(TravelerProfile.created_at)
    ).all()
    return [profile_json(p) for p in rows]


@router.post("/trips/{trip_id}/travelers", status_code=201)
def create_traveler(trip_id: str, body: TravelerIn, db: DB, user: UserId, key: IdemKey) -> JSONResponse:
    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id)
        p = TravelerProfile(trip_id=trip.id, **body.model_dump())
        db.add(p)
        db.flush()
        svc.audit(db, user, trip.id, "traveler.created", traveler_id=p.id)  # no PII in audit payloads
        return 201, profile_json(p)

    return idempotent(db, user, key, f"traveler-create:{trip_id}", body.model_dump(), run, trip_id=trip_id)


@router.patch("/trips/{trip_id}/travelers/{traveler_id}")
def update_traveler(
    trip_id: str, traveler_id: str, body: TravelerPatch, db: DB, user: UserId, key: IdemKey
) -> JSONResponse:
    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id)
        p = db.get(TravelerProfile, traveler_id)
        if p is None or p.trip_id != trip.id:
            raise svc.http(404, "TRAVELER_NOT_FOUND", "Traveler not found")
        if p.revision != body.expected_revision:
            raise svc.http(409, "REVISION_CONFLICT", "Traveler changed", current_revision=p.revision)
        changes = body.model_dump(exclude_unset=True, exclude={"expected_revision"})
        for field, value in changes.items():
            setattr(p, field, value)
        p.revision += 1
        p.updated_at = utcnow()
        svc.audit(db, user, trip.id, "traveler.updated", traveler_id=p.id, fields=sorted(changes))
        db.flush()
        return 200, profile_json(p)

    return idempotent(db, user, key, f"traveler-update:{traveler_id}", body.model_dump(), run, trip_id=trip_id)


@router.delete("/trips/{trip_id}/travelers/{traveler_id}", status_code=204)
def delete_traveler(trip_id: str, traveler_id: str, db: DB, user: UserId) -> Response:
    trip = svc.get_trip(db, user, trip_id)
    p = db.get(TravelerProfile, traveler_id)
    if p is None or p.trip_id != trip.id:
        raise svc.http(404, "TRAVELER_NOT_FOUND", "Traveler not found")
    db.delete(p)  # hard delete, including stored write responses that contained the profile
    for rec in db.scalars(
        select(IdempotencyRecord).where(
            IdempotencyRecord.trip_id == trip.id, IdempotencyRecord.endpoint.startswith("traveler-")
        )
    ):
        if rec.endpoint == f"traveler-update:{traveler_id}" or (
            isinstance(rec.response, dict) and rec.response.get("id") == traveler_id
        ):
            db.delete(rec)
    svc.audit(db, user, trip.id, "traveler.deleted", traveler_id=traveler_id)
    db.commit()
    return Response(status_code=204)


# --- consent ------------------------------------------------------------------------------------
ConsentScope = Literal["ai_edit_proposals", "share_profiles_with_ai"]


class ConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: ConsentScope
    policy_version: str
    consent_text_sha256: str = Field(description="sha256 of the exact text shown to the user")


def _ai_disabled_error() -> HTTPException:
    return svc.http(503, "AI_PROPOSER_UNAVAILABLE", budget.DISABLED_MESSAGE, reason="disabled")


@router.get("/meta/consent-texts")
def consent_texts(request: Request) -> dict[str, Any]:
    """Exact consent texts for the AI provider this server runs; their sha256 is what a grant must reference."""
    provider = ai_provider(request)
    if provider is None:
        return {
            "policy_version": svc.CONSENT_POLICY_VERSION,
            "provider": None,
            "available": False,
            "message": budget.DISABLED_MESSAGE,
            "scopes": {k: {"text": None, "sha256": None, "available": False} for k in svc.CONSENT_SCOPES},
        }
    texts = svc.consent_texts_for(provider.display_name)
    return {
        "policy_version": svc.CONSENT_POLICY_VERSION,
        "provider": {"id": provider.provider_id, "display_name": provider.display_name},
        "available": True,
        "message": None,
        "scopes": {k: {"text": v, "sha256": svc.sha256_text(v), "available": True} for k, v in texts.items()},
    }


@router.get("/trips/{trip_id}/consents")
def list_consents(trip_id: str, request: Request, db: DB, user: UserId) -> dict[str, Any]:
    """Consent to the provider running now. After a provider switch every scope reads false until re-granted."""
    trip = svc.get_trip(db, user, trip_id)
    provider = ai_provider(request)
    return {scope: svc.has_consent(db, user, trip.id, scope, provider) for scope in svc.CONSENT_SCOPES}


@router.get("/trips/{trip_id}/consents/grants")
def list_consent_grants(trip_id: str, request: Request, db: DB, user: UserId) -> list[dict[str, Any]]:
    """Every active (unrevoked) grant this user gave for the trip, under any provider. `current` is true when the grant
    counts now (running provider, current policy, exact current text). Grants that are not current are never used but
    stay listed until revoked (DELETE /consents/ai_edit_proposals revokes them all), also while AI is off."""
    trip = svc.get_trip(db, user, trip_id)
    provider = ai_provider(request)
    return [
        {
            "scope": row.scope,
            "provider_id": row.provider_id,
            "policy_version": row.policy_version,
            "granted_at": iso(row.granted_at),
            "current": svc.consent_is_current(row, provider),
        }
        for row in svc.active_consents(db, user, trip.id)
    ]


@router.post("/trips/{trip_id}/consents", status_code=201)
def grant_consent(
    trip_id: str, body: ConsentRequest, request: Request, db: DB, user: UserId, key: IdemKey
) -> JSONResponse:
    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id)
        provider = ai_provider(request)
        if provider is None:
            raise _ai_disabled_error()
        pid = provider.provider_id
        if body.policy_version != svc.CONSENT_POLICY_VERSION:
            raise svc.http(409, "CONSENT_POLICY_OUTDATED", "Consent text has changed; show the current text")
        if body.consent_text_sha256 != svc.current_consent_sha256(provider, body.scope):
            raise svc.http(422, "CONSENT_TEXT_MISMATCH", "Consent must reference the exact text shown")
        if body.scope == "share_profiles_with_ai" and not svc.has_consent(
            db, user, trip.id, "ai_edit_proposals", provider
        ):
            raise svc.http(409, "CONSENT_PREREQUISITE", "Grant ai_edit_proposals first")
        # Granting under this provider retires grants given to any other provider (or an older text), so a later
        # switch back can never silently revive them.
        superseded = svc.revoke_superseded_consents(db, user, trip.id, provider, utcnow())
        if superseded:
            svc.audit(
                db,
                user,
                trip.id,
                "consent.superseded",
                scopes=sorted({row.scope for row in superseded}),
                provider_ids=sorted({row.provider_id or "" for row in superseded}),
                by_provider_id=pid,
            )
        if not svc.has_consent(db, user, trip.id, body.scope, provider):
            db.add(
                AIConsent(
                    user_id=user,
                    trip_id=trip.id,
                    scope=body.scope,
                    policy_version=body.policy_version,
                    consent_text_sha256=body.consent_text_sha256,
                    provider_id=pid,
                    consent_text_version=svc.consent_text_version(pid),
                )
            )
            svc.audit(
                db,
                user,
                trip.id,
                "consent.granted",
                scope=body.scope,
                policy_version=body.policy_version,
                provider_id=pid,
            )
        db.flush()
        return 201, {"scope": body.scope, "granted": True}

    return idempotent(db, user, key, f"consent:{trip_id}", body.model_dump(), run, trip_id=trip_id)


@router.delete("/trips/{trip_id}/consents/{scope}")
def revoke_consent(trip_id: str, scope: ConsentScope, db: DB, user: UserId) -> dict[str, Any]:
    trip = svc.get_trip(db, user, trip_id)
    scopes = [scope] + (["share_profiles_with_ai"] if scope == "ai_edit_proposals" else [])
    # Revokes matching grants for every provider (and legacy rows without one), not only the current provider's.
    now = utcnow()
    for row in db.scalars(
        select(AIConsent).where(
            AIConsent.user_id == user,
            AIConsent.trip_id == trip.id,
            AIConsent.scope.in_(scopes),
            AIConsent.revoked_at.is_(None),
        )
    ):
        row.revoked_at = now
    # Revoking either scope voids pending AI proposals: they were produced under the old permission.
    for prop in db.scalars(
        select(EditProposal).where(
            EditProposal.trip_id == trip.id,
            EditProposal.proposer != "rule_parser",
            EditProposal.status == "pending",
        )
    ):
        prop.status, prop.decided_at = "rejected", now
    svc.audit(db, user, trip.id, "consent.revoked", scopes=scopes)
    db.commit()
    return {"revoked": scopes}


# --- versions -----------------------------------------------------------------------------------
@router.get("/trips/{trip_id}/versions")
def list_versions(trip_id: str, db: DB, user: UserId) -> list[dict[str, Any]]:
    trip = svc.get_trip(db, user, trip_id)
    rows = db.scalars(
        select(TripVersion).where(TripVersion.trip_id == trip.id).order_by(TripVersion.version_number)
    ).all()
    return [version_json(v, content=False) for v in rows]


@router.get("/trips/{trip_id}/versions/{version_id}")
def get_version(trip_id: str, version_id: str, db: DB, user: UserId) -> dict[str, Any]:
    trip = svc.get_trip(db, user, trip_id)
    v = svc.get_version(db, trip, version_id)
    return {**version_json(v), "stale_since_approval": svc.version_is_stale(db, trip, v)}


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version_id: str


@router.post("/trips/{trip_id}/versions", status_code=201)
def create_draft(trip_id: str, body: DraftRequest, db: DB, user: UserId, key: IdemKey) -> JSONResponse:
    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id, lock=True)
        base = svc.get_version(db, trip, body.base_version_id)
        return 201, version_json(svc.create_draft(db, user, trip, base))

    return idempotent(db, user, key, f"draft:{trip_id}", body.model_dump(), run, trip_id=trip_id)


class OpsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int
    ops: list[dict[str, Any]] = Field(min_length=1, max_length=50)


@router.post("/trips/{trip_id}/versions/{version_id}/ops")
def manual_ops(
    trip_id: str, version_id: str, body: OpsRequest, db: DB, user: UserId, routing: Routing, key: IdemKey
) -> JSONResponse:
    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id, lock=True)
        v = svc.get_version(db, trip, version_id)
        svc.require_draft(v, body.expected_revision)
        svc.apply_to_draft(db, user, v, body.ops, "manual")
        db.flush()
        report = svc.run_validation(db, trip, v, routing, utcnow())
        parent = svc.get_version(db, trip, v.parent_version_id) if v.parent_version_id else v
        return 200, {
            "version": version_json(v),
            "diff": svc.diff_versions(db, trip, parent, v),
            "validation": report.as_json(v.id, v.revision, v.content_sha256),
        }

    return idempotent(db, user, key, f"ops:{version_id}", body.model_dump(), run, trip_id=trip_id)


@router.get("/trips/{trip_id}/versions/{version_id}/diff")
def version_diff(trip_id: str, version_id: str, db: DB, user: UserId, against: str | None = None) -> dict[str, Any]:
    trip = svc.get_trip(db, user, trip_id)
    v = svc.get_version(db, trip, version_id)
    other_id = against or v.parent_version_id or v.id
    other = svc.get_version(db, trip, other_id)
    return {"before_version_id": other.id, "after_version_id": v.id, **svc.diff_versions(db, trip, other, v)}


@router.get("/trips/{trip_id}/versions/{version_id}/validation")
def version_validation(trip_id: str, version_id: str, db: DB, user: UserId, routing: Routing) -> dict[str, Any]:
    trip = svc.get_trip(db, user, trip_id)
    v = svc.get_version(db, trip, version_id)
    return svc.run_validation(db, trip, v, routing, utcnow()).as_json(v.id, v.revision, v.content_sha256)


class AckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fingerprints: list[str] = Field(min_length=1, max_length=200)
    resolution: str


@router.post("/trips/{trip_id}/versions/{version_id}/acknowledgements")
def acknowledge(
    trip_id: str, version_id: str, body: AckRequest, db: DB, user: UserId, routing: Routing, key: IdemKey
) -> JSONResponse:
    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id, lock=True)
        v = svc.get_version(db, trip, version_id)
        for fp in body.fingerprints:
            svc.acknowledge(db, user, trip, v, fp, body.resolution, routing)
            db.flush()
        return 200, svc.run_validation(db, trip, v, routing, utcnow()).as_json(v.id, v.revision, v.content_sha256)

    return idempotent(db, user, key, f"ack:{version_id}", body.model_dump(), run, trip_id=trip_id)


class PublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: Literal[True]
    expected_revision: int
    content_sha256: str


@router.post("/trips/{trip_id}/versions/{version_id}/publish")
def publish(
    trip_id: str, version_id: str, body: PublishRequest, db: DB, user: UserId, routing: Routing, key: IdemKey
) -> JSONResponse:
    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id, lock=True)
        v = svc.get_version(db, trip, version_id)
        validation = svc.publish(db, user, trip, v, body.expected_revision, body.content_sha256, routing)
        db.flush()
        return 200, {"version": version_json(v, content=False), "validation": validation}

    return idempotent(db, user, key, f"publish:{version_id}", body.model_dump(), run, trip_id=trip_id)


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int


@router.post("/trips/{trip_id}/versions/{version_id}/reject")
def reject_version(
    trip_id: str, version_id: str, body: RevisionRequest, db: DB, user: UserId, key: IdemKey
) -> JSONResponse:
    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id, lock=True)
        v = svc.get_version(db, trip, version_id)
        svc.require_draft(v, body.expected_revision)
        v.status = "rejected"
        svc.audit(db, user, trip.id, "version.rejected", version_id=v.id)
        db.flush()
        return 200, version_json(v, content=False)

    return idempotent(db, user, key, f"reject:{version_id}", body.model_dump(), run, trip_id=trip_id)


# --- natural-language proposals -----------------------------------------------------------------
class ProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=2, max_length=2000)
    proposer: Literal["rule", "ai"] = "rule"
    expected_revision: int


UNAVAILABLE_MESSAGE = "The AI assistant is unavailable. Try again or use the rule parser."


def _rate_limited(retry_after_s: int) -> HTTPException:
    return HTTPException(
        429,
        {"code": "AI_RATE_LIMITED", "message": budget.RATE_LIMITED_MESSAGE, "retry_after_s": retry_after_s},
        headers={"Retry-After": str(retry_after_s)},
    )


def _ai_ops(
    db: Session, request: Request, user: str, trip: Trip, current: Itinerary, text: str
) -> tuple[list[dict[str, Any]], str, str, str, list[str]]:
    """Gate and run one AI call: provider configured -> consent -> rate/budget reservation -> call -> settle.

    Transactions (app/ai/budget.py): everything the request session has written so far (idempotency clean-up, the user
    row) is committed first, so it holds no write lock while the reservation commits on its own session and while the
    provider is called. The reservation is committed before the call; the outcome (ok, invalid or error) is settled
    in its own committed transaction right after it, so every provider call is counted even if the request later
    errors or the process dies mid-call. Refusals (503/429) reserve nothing and, being raised, are never stored as
    idempotent responses. Returns (ops, origin, model_id, parse_status, messages)."""
    provider = ai_provider(request)
    if provider is None:
        raise _ai_disabled_error()
    try:
        check_provider(provider)  # also guards a provider swapped in after startup
    except RuntimeError as err:
        raise svc.http(503, "AI_PROPOSER_UNAVAILABLE", UNAVAILABLE_MESSAGE, reason="provider_unavailable") from err
    if not svc.has_consent(db, user, trip.id, "ai_edit_proposals", provider):
        raise svc.http(
            403,
            "CONSENT_REQUIRED",
            "Grant 'ai_edit_proposals' before using AI proposals",
            scope="ai_edit_proposals",
        )
    settings = request.app.state.settings
    share = svc.has_consent(db, user, trip.id, "share_profiles_with_ai", provider)
    profiles = (
        [
            ai.ProfileSummary(label=p.label, is_pet=p.is_pet, mobility_needs=tuple(p.mobility_needs), pace=p.pace)
            for p in db.scalars(select(TravelerProfile).where(TravelerProfile.trip_id == trip.id))
        ]
        if share
        else None
    )
    req = ai.build_request(current, text, profiles, timeout_s=settings.ai_timeout_s)
    db.commit()  # release the request session's write lock/transaction before reserving and calling out
    database = request.app.state.db
    try:
        usage_id = budget.reserve(database, user, trip.id, provider, settings, utcnow(), budget.call_maximum(req))
    except budget.AIUnavailable as refusal:
        if refusal.reason == "rate_limited":
            raise _rate_limited(refusal.retry_after_s or 60) from refusal
        if refusal.reason == "budget_exhausted":
            raise svc.http(
                503, "AI_PROPOSER_UNAVAILABLE", budget.BUDGET_EXHAUSTED_MESSAGE, reason="budget_exhausted"
            ) from refusal
        raise _ai_disabled_error() from refusal
    origin = provider.op_origin
    try:
        response = ai.call_model(provider, req)
    except Exception as err:  # noqa: BLE001 - provider outage must not become a 500 or a guess
        budget.settle(database, usage_id, err)
        timed_out = isinstance(err, LLMTimeoutError) or isinstance(err.__cause__, TimeoutError)
        reason = "provider_timeout" if timed_out else "provider_unavailable"
        raise svc.http(503, "AI_PROPOSER_UNAVAILABLE", UNAVAILABLE_MESSAGE, reason=reason) from err
    model_id = response.model_id
    try:
        result = ai.parse_output(response.text)
    except ValueError as err:
        budget.settle(database, usage_id, response, output_valid=False)
        return [], origin, model_id, "invalid", [f"Model output rejected: {err}"]
    budget.settle(database, usage_id, response)
    if not result.ops:
        # Never relay model free text to the user: it is unverified and may contain claims.
        return [], origin, model_id, "unparsed", [AI_UNPARSED_MESSAGE]
    return result.ops, origin, model_id, "parsed", []


def build_proposal(
    db: Session,
    request: Request,
    routing: RoutingProvider,
    user: str,
    trip_id: str,
    version_id: str,
    body: ProposalRequest,
) -> tuple[int, Any]:
    """Parse text into typed edit ops and store a pending proposal with diff and validation preview. Never applies
    anything: applying and publishing stay separate, explicitly approved steps. Shared by /proposals and /assist."""
    trip = svc.get_trip(db, user, trip_id)
    v = svc.get_version(db, trip, version_id)
    svc.require_draft(v, body.expected_revision)
    current = Itinerary.model_validate(v.content)
    if body.proposer == "ai":
        raw_ops, origin, model_id, parse_status, messages = _ai_ops(db, request, user, trip, current, body.text)
    else:
        parsed = rule_parser.parse(current, body.text)
        raw_ops, origin, model_id = parsed.ops, "rule_parser", rule_parser.PARSER_VERSION
        parse_status, messages = parsed.status, parsed.messages

    preview: dict[str, Any] = {"diff": None, "validation": None, "error": None}
    status = "pending"
    if raw_ops:
        new, code, msg = svc.preview_ops(v, raw_ops, origin)
        if new is None:
            status, parse_status = "invalid", "invalid"
            preview["error"] = {"code": code, "message": msg}
        else:
            report = svc.validate_itinerary(db, trip, new, routing, utcnow())
            preview["diff"] = diff_itineraries(current, new, svc.booking_views(db, trip.id))
            preview["validation"] = report.as_json(v.id, v.revision, content_hash(new))
    else:
        status = "invalid" if parse_status == "invalid" else "no_changes"
    p = EditProposal(
        trip_id=trip.id,
        version_id=v.id,
        base_revision=v.revision,
        proposer=origin,
        model_id=model_id,
        input_text=body.text,
        ops=raw_ops if status == "pending" else [],
        parse_status=parse_status,
        parse_messages=messages,
        preview=preview,
        status=status,
        created_by=user,
    )
    db.add(p)
    db.flush()
    svc.audit(db, user, trip.id, "proposal.created", proposal_id=p.id, proposer=origin, status=status)
    return 201, proposal_json(p)


@router.post("/trips/{trip_id}/versions/{version_id}/proposals", status_code=201)
def create_proposal(
    trip_id: str,
    version_id: str,
    body: ProposalRequest,
    request: Request,
    db: DB,
    user: UserId,
    routing: Routing,
    key: IdemKey,
) -> JSONResponse:
    def run() -> tuple[int, Any]:
        return build_proposal(db, request, routing, user, trip_id, version_id, body)

    return idempotent(db, user, key, f"proposal:{version_id}", body.model_dump(), run, trip_id=trip_id)


def _load_proposal(db: Session, trip: Trip, proposal_id: str) -> EditProposal:
    p = db.get(EditProposal, proposal_id)
    if p is None or p.trip_id != trip.id:
        raise svc.http(404, "PROPOSAL_NOT_FOUND", "Proposal not found")
    return p


NON_AI_PROPOSERS = frozenset({"rule_parser", "manual"})
AI_PROPOSAL_STALE_MESSAGE = (
    "This suggestion was made by an AI assistant that is no longer active; ask again or edit manually."
)


def _check_ai_proposal_still_allowed(db: Session, request: Request, user: str, trip: Trip, p: EditProposal) -> None:
    """An AI proposal may only be applied while the AI that made it is still the one running and still consented to.
    AI off -> 409 AI_PROPOSAL_STALE; consent missing for the running provider -> 403 CONSENT_REQUIRED; consented but a
    different model made it -> 409 AI_PROPOSAL_STALE. The proposal's status is never changed here."""
    if p.proposer in NON_AI_PROPOSERS:
        return
    provider = ai_provider(request)
    if provider is None:
        raise svc.http(409, "AI_PROPOSAL_STALE", AI_PROPOSAL_STALE_MESSAGE)
    if not svc.has_consent(db, user, trip.id, "ai_edit_proposals", provider):
        raise svc.http(
            403,
            "CONSENT_REQUIRED",
            "Grant 'ai_edit_proposals' before applying AI proposals",
            scope="ai_edit_proposals",
        )
    if p.model_id != provider.model_id[:80]:
        raise svc.http(409, "AI_PROPOSAL_STALE", AI_PROPOSAL_STALE_MESSAGE)


@router.post("/trips/{trip_id}/proposals/{proposal_id}/apply")
def apply_proposal(
    trip_id: str,
    proposal_id: str,
    body: RevisionRequest,
    request: Request,
    db: DB,
    user: UserId,
    routing: Routing,
    key: IdemKey,
) -> JSONResponse:
    """User accepts a proposal into the draft. The draft still needs explicit publish approval. An AI proposal needs
    the running provider's consent and must come from the model running now (403 CONSENT_REQUIRED / 409
    AI_PROPOSAL_STALE otherwise)."""

    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id, lock=True)
        p = _load_proposal(db, trip, proposal_id)
        if p.status != "pending":
            raise svc.http(409, "PROPOSAL_NOT_PENDING", f"Proposal is {p.status}")
        _check_ai_proposal_still_allowed(db, request, user, trip, p)
        v = svc.get_version(db, trip, p.version_id)
        svc.require_draft(v, body.expected_revision)
        if v.revision != p.base_revision:
            raise svc.http(409, "PROPOSAL_STALE", "The draft changed after this proposal was made; ask again")
        svc.apply_to_draft(db, user, v, p.ops, p.proposer)
        p.status, p.decided_at = "applied", utcnow()
        svc.audit(db, user, trip.id, "proposal.applied", proposal_id=p.id, version_id=v.id)
        db.flush()
        return 200, {
            "proposal": proposal_json(p),
            "version": version_json(v),
            "validation": svc.run_validation(db, trip, v, routing, utcnow()).as_json(
                v.id, v.revision, v.content_sha256
            ),
        }

    return idempotent(db, user, key, f"apply:{proposal_id}", body.model_dump(), run, trip_id=trip_id)


@router.post("/trips/{trip_id}/proposals/{proposal_id}/reject")
def reject_proposal(trip_id: str, proposal_id: str, db: DB, user: UserId) -> dict[str, Any]:
    trip = svc.get_trip(db, user, trip_id)
    p = _load_proposal(db, trip, proposal_id)
    if p.status != "pending":
        raise svc.http(409, "PROPOSAL_NOT_PENDING", f"Proposal is {p.status}")
    p.status, p.decided_at = "rejected", utcnow()
    svc.audit(db, user, trip.id, "proposal.rejected", proposal_id=p.id)
    db.commit()
    return proposal_json(p)


@router.get("/trips/{trip_id}/audit")
def audit_log(trip_id: str, db: DB, user: UserId) -> list[dict[str, Any]]:
    trip = svc.get_trip(db, user, trip_id)
    rows = db.scalars(select(AuditEvent).where(AuditEvent.trip_id == trip.id).order_by(AuditEvent.at)).all()
    return [{"action": r.action, "at": iso(r.at), "user_id": r.user_id, "payload": r.payload} for r in rows]


# --- meta ---------------------------------------------------------------------------------------
@router.get("/meta/ai")
def ai_meta(request: Request, db: DB) -> dict[str, Any]:
    """Public AI availability: available | disabled | budget_exhausted, and which provider (never keys or URLs).
    Per-user rate limits are not reported here."""
    return budget.ai_status(db, ai_provider(request), request.app.state.settings, utcnow())


@router.get("/meta/edit-ops-schema")
def edit_ops_schema() -> dict[str, Any]:
    return EditOpList.json_schema()


@router.get("/meta/parser-commands")
def parser_commands() -> dict[str, Any]:
    return {"version": rule_parser.PARSER_VERSION, "commands": rule_parser.COMMANDS}


@router.get("/meta/live-intel-schema")
def live_intel_schema() -> dict[str, Any]:
    return {
        "cr": "CR-003",
        "status": "contracts_only_no_integrations",
        "models": {name: m.model_json_schema() for name, m in LIVE_INTEL_MODELS.items()},
    }
