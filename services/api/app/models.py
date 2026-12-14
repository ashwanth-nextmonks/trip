"""ORM models. Itinerary versions are immutable JSON snapshots once they leave `draft`."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    inspect,
    text,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import clock
from .db import Base, JSONType


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    """Current instant via app.clock (looked up at call time so column defaults and tests share one clock)."""
    return clock.utcnow()


class ImmutableRecordError(RuntimeError):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


ROLES = ("curator", "curation_admin")


class UserRole(Base):
    """Server-side roles. Granted only by an operator script (scripts/grant_role.py), never over HTTP."""

    __tablename__ = "user_roles"
    __table_args__ = (CheckConstraint("role IN ('curator', 'curation_admin')", name="ck_user_role"),)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(30), primary_key=True)
    granted_by: Mapped[str] = mapped_column(String(64))
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Trip(Base):
    __tablename__ = "trips"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    # No FK: avoids a circular constraint; integrity enforced in services.versions.
    published_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TripTombstone(Base):
    """Proof that the owner deleted this trip on this server (trips are hard-deleted, so a 404 alone proves
    nothing). Holds no trip content. Purged after retention.TOMBSTONE_TTL; erased with the user by DELETE /me."""

    __tablename__ = "trip_tombstones"
    trip_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


SERVER_INSTANCE_SINGLETON = 1


class ServerInstance(Base):
    """Exactly one row: a random id for this database, created once when the schema is built (migration 0006, or
    lazily for create_all databases). A database rebuilt from scratch, or a different one, has a different id, so a
    client can tell "deleted here" from "this is not the server my offline copy came from". A backup restore or a
    clone copies the row and keeps the id (see docs/adr/0003)."""

    __tablename__ = "server_instance"
    __table_args__ = (CheckConstraint("singleton = 1", name="ck_server_instance_singleton"),)
    singleton: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=False, default=SERVER_INSTANCE_SINGLETON
    )
    instance_id: Mapped[str] = mapped_column(String(36), default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RawImport(Base):
    """Exact bytes the user supplied. Never updated; removed only by the trip's FK cascade."""

    __tablename__ = "raw_imports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    source_type: Mapped[str] = mapped_column(String(40))
    source_label: Mapped[str] = mapped_column(String(300))
    payload_text: Mapped[str] = mapped_column(Text)
    payload_sha256: Mapped[str] = mapped_column(String(64))
    imported_by: Mapped[str] = mapped_column(String(64))
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Booking(Base):
    """Hard constraint (flight, booked tour, lodging, event). Never changed by edit ops or proposers."""

    __tablename__ = "bookings"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    day_date: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(20))
    label: Mapped[str] = mapped_column(String(300))
    raw_text: Mapped[str] = mapped_column(Text)
    planned_local_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    time_qualifier: Mapped[str] = mapped_column(String(10))
    planned_tz: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tz_status: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))  # user_declared | verified | unknown
    is_hard: Mapped[bool] = mapped_column(Boolean, default=True)
    source_pointer: Mapped[str] = mapped_column(String(200))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TravelerProfile(Base):
    __tablename__ = "traveler_profiles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(100))
    age_years: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_pet: Mapped[bool] = mapped_column(Boolean, default=False)
    pet_species: Mapped[str | None] = mapped_column(String(50), nullable=True)
    mobility_needs: Mapped[list[str]] = mapped_column(JSONType, default=list)
    allergies: Mapped[list[str]] = mapped_column(JSONType, default=list)
    diet: Mapped[list[str]] = mapped_column(JSONType, default=list)
    pace: Mapped[str] = mapped_column(String(20), default="unknown")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AIConsent(Base):
    __tablename__ = "ai_consents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    scope: Mapped[str] = mapped_column(String(40))
    policy_version: Mapped[str] = mapped_column(String(20))
    consent_text_sha256: Mapped[str] = mapped_column(String(64))
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Consent is to a named provider: a row only counts while it matches the running provider (NULL = pre-WP-ARCH).
    provider_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    consent_text_version: Mapped[str | None] = mapped_column(String(80), nullable=True)  # "<provider>:<policy>"


AI_USAGE_STATUSES = ("reserved", "ok", "error", "invalid")


class AIUsage(Base):
    """One row per AI provider call, for per-user rate limits and the monthly token budget (app/ai/budget.py).
    Holds counts only: never prompt or response text."""

    __tablename__ = "ai_usage"
    __table_args__ = (
        CheckConstraint("status IN ('reserved', 'ok', 'error', 'invalid')", name="ck_ai_usage_status"),
        Index("ix_ai_usage_user_created", "user_id", "created_at"),
        Index("ix_ai_usage_created", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    # Both FKs are SET NULL: rows outlive their trip (per-user rate limit still applies) and their user (unlinked from
    # the account, still counted in the global monthly budget). The delete handlers also null them explicitly, and
    # retention unlinks every row after 24 hours (app/retention.py).
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    trip_id: Mapped[str | None] = mapped_column(ForeignKey("trips.id", ondelete="SET NULL"), nullable=True, index=True)
    provider_id: Mapped[str] = mapped_column(String(40))
    model_id: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(10))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    usage_source: Mapped[str | None] = mapped_column(String(10), nullable=True)  # reported | estimated
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


PUBLISHED_WHERE = "status IN ('published_unverified','travel_ready')"


class TripVersion(Base):
    __tablename__ = "trip_versions"
    __table_args__ = (
        UniqueConstraint("trip_id", "version_number", name="uq_trip_version_number"),
        Index(
            "uq_one_published_version",
            "trip_id",
            unique=True,
            sqlite_where=text(PUBLISHED_WHERE),
            postgresql_where=text(PUBLISHED_WHERE),
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    version_number: Mapped[int] = mapped_column(Integer)
    parent_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # imported | draft | published_unverified | travel_ready | rejected | superseded
    status: Mapped[str] = mapped_column(String(30))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    origin: Mapped[str] = mapped_column(String(20))
    content: Mapped[dict[str, Any]] = mapped_column(JSONType)
    content_sha256: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    published_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approval: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EditProposal(Base):
    __tablename__ = "edit_proposals"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("trip_versions.id", ondelete="CASCADE"))
    base_revision: Mapped[int] = mapped_column(Integer)
    proposer: Mapped[str] = mapped_column(String(20))
    model_id: Mapped[str] = mapped_column(String(80))
    input_text: Mapped[str] = mapped_column(Text)
    ops: Mapped[list[dict[str, Any]]] = mapped_column(JSONType)
    parse_status: Mapped[str] = mapped_column(String(20))
    parse_messages: Mapped[list[str]] = mapped_column(JSONType)
    preview: Mapped[dict[str, Any]] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(String(20))  # pending | applied | rejected | invalid
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Acknowledgement(Base):
    """User acknowledgement of a non-critical validation issue, keyed by stable fingerprint."""

    __tablename__ = "acknowledgements"
    __table_args__ = (UniqueConstraint("trip_id", "fingerprint", name="uq_ack_fingerprint"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    code: Mapped[str] = mapped_column(String(60))
    resolution: Mapped[str] = mapped_column(String(60))
    acknowledged_by: Mapped[str] = mapped_column(String(64))
    acknowledged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    trip_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("user_id", "key", name="uq_idempotency_user_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(100))
    endpoint: Mapped[str] = mapped_column(String(200))
    request_sha256: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int] = mapped_column(Integer)
    trip_id: Mapped[str | None] = mapped_column(
        ForeignKey("trips.id", ondelete="CASCADE", name="fk_idempotency_records_trip_id_trips"),
        nullable=True,
        index=True,
    )
    response: Mapped[Any] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- immutability guards (application level; Postgres triggers are a follow-up) -------------
FROZEN_VERSION_FIELDS = ("content", "content_sha256", "version_number", "trip_id", "parent_version_id")


@event.listens_for(Session, "before_flush")
def _guard_immutables(session: Session, _ctx: Any, _instances: Any) -> None:
    for obj in session.dirty:
        if isinstance(obj, RawImport) and session.is_modified(obj):
            raise ImmutableRecordError("raw_imports rows are immutable")
        if isinstance(obj, TripVersion):
            state = inspect(obj)
            status_hist = state.attrs.status.history
            prior_status = status_hist.deleted[0] if status_hist.deleted else obj.status
            for name in FROZEN_VERSION_FIELDS:
                if state.attrs[name].history.has_changes() and prior_status != "draft":
                    raise ImmutableRecordError(f"version {obj.id} is {prior_status}; '{name}' is frozen")
    for obj in session.deleted:
        if isinstance(obj, RawImport):
            raise ImmutableRecordError("raw_imports rows can only be removed by deleting the trip")


# CR-005 catalog tables share this metadata.
from .places import models as _place_models  # noqa: E402, F401
