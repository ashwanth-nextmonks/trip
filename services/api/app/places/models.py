"""CR-005 canonical place registry: shared, source-attributed destination knowledge.

Shared catalog tables (places, aliases, external ids, relationships, facts, accommodations, status
events, narration) never reference users, trips or reservations. Private tables (place_candidates,
reservation_imports, reservation_matches) reference the catalog, never the reverse.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, JSONType
from ..models import new_id, utcnow

PLACE_TYPES = (
    "country", "region", "tribal_nation", "city", "national_park", "state_park", "recreation_area",
    "tribal_park", "landmark", "attraction", "artwork", "natural_feature", "viewpoint", "trail",
    "trailhead", "parking", "airport", "transport_hub", "lodging", "hotel", "resort", "motel", "lodge", "restaurant",
)  # fmt: skip
ACCOMMODATION_PLACE_TYPES = ("lodging", "hotel", "resort", "motel", "lodge")
# "unknown" when no source states the property type; never guessed from the brand or name.
ACCOMMODATION_TYPES = ("hotel", "resort", "motel", "lodge", "unknown")
RELATIONS = ("located_in", "part_of", "near", "access_point_for", "parking_for", "serves")
CLAIM_STATUSES = ("verified", "disputed", "folklore", "unverified")
ALIAS_TYPES = ("official", "alternate", "abbreviation", "historical", "indigenous", "misspelling", "local", "code")


JSONNullable = JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


class DataProvider(Base):
    """Licensing terms for a source of place data. Enforced before anything is stored."""

    __tablename__ = "data_providers"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    license_terms: Mapped[str] = mapped_column(Text)
    storage_allowed: Mapped[bool] = mapped_column(Boolean)
    max_cache_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = no limit stated
    redistribution_allowed: Mapped[bool] = mapped_column(Boolean)
    attribution_required: Mapped[bool] = mapped_column(Boolean)
    attribution_text: Mapped[str | None] = mapped_column(String(300), nullable=True)


class Source(Base):
    """A specific document a fact was taken from (e.g. one official web page on one date)."""

    __tablename__ = "sources"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    provider_id: Mapped[str] = mapped_column(ForeignKey("data_providers.id"))
    source_type: Mapped[str] = mapped_column(String(40))
    url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    publisher: Mapped[str | None] = mapped_column(String(200), nullable=True)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # SHA-256 of the exact bytes retrieved, declared at registration. NULL for pilot seeds (no hash was kept).
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    registered_by: Mapped[str | None] = mapped_column(String(64), nullable=True)  # NULL = seed loader
    registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SourceSnapshot(Base):
    """Verbatim copy of a source document, stored only when the provider's licence allows storage and never
    beyond its cache limit. Its hash must equal the source's declared content_sha256."""

    __tablename__ = "source_snapshots"
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), primary_key=True)
    media_type: Mapped[str] = mapped_column(String(100))
    content_text: Mapped[str] = mapped_column(Text)
    content_sha256: Mapped[str] = mapped_column(String(64))
    byte_length: Mapped[int] = mapped_column(Integer)
    stored_by: Mapped[str] = mapped_column(String(64))
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # None = no cap


class Place(Base):
    __tablename__ = "places"
    __table_args__ = (
        CheckConstraint(_in("place_type", PLACE_TYPES), name="ck_place_type"),
        CheckConstraint(_in("status", ("active", "candidate", "merged", "retired")), name="ck_place_status"),
        CheckConstraint("(status = 'merged') = (merged_into_id IS NOT NULL)", name="ck_place_merged_target"),
        CheckConstraint("(lat IS NULL) = (lon IS NULL)", name="ck_place_latlon_pair"),
        CheckConstraint("lat IS NULL OR (lat BETWEEN -90 AND 90 AND lon BETWEEN -180 AND 180)", name="ck_latlon_range"),
        CheckConstraint("lat IS NULL OR coordinates_fact_id IS NOT NULL", name="ck_latlon_sourced"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    slug: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    place_type: Mapped[str] = mapped_column(String(30), index=True)
    canonical_name: Mapped[str] = mapped_column(String(300))
    normalized_name: Mapped[str] = mapped_column(Text, index=True)  # expansion can lengthen names
    country_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="candidate")
    verification_status: Mapped[str] = mapped_column(String(20), default="unverified")
    merged_into_id: Mapped[str | None] = mapped_column(ForeignKey("places.id"), nullable=True)
    # Coordinates only when backed by a sourced fact. PostGIS geography column follows in a Postgres migration.
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    coordinates_fact_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_from: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PlaceAlias(Base):
    __tablename__ = "place_aliases"
    __table_args__ = (
        UniqueConstraint("place_id", "normalized_alias", name="uq_place_alias"),
        CheckConstraint(_in("alias_type", ALIAS_TYPES), name="ck_alias_type"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True)
    alias: Mapped[str] = mapped_column(String(300))
    normalized_alias: Mapped[str] = mapped_column(Text, index=True)
    alias_type: Mapped[str] = mapped_column(String(20))
    language: Mapped[str | None] = mapped_column(String(20), nullable=True)
    source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id"), nullable=True)


class PlaceNameGram(Base):
    """Search prefilter: pg_trgm-style trigrams of every normalized canonical name and alias, in a plain btree
    table so the same SQL works on PostgreSQL (no extension needed) and SQLite. Derived data: rebuilt from
    places/aliases by `search.index_place` on every name write."""

    __tablename__ = "place_name_grams"
    place_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), primary_key=True)
    gram: Mapped[str] = mapped_column(String(3), primary_key=True)
    __table_args__ = (Index("ix_place_name_grams_gram", "gram", "place_id"),)


class PlaceExternalId(Base):
    """Provider identifiers. One provider id maps to exactly one canonical place."""

    __tablename__ = "place_external_ids"
    __table_args__ = (UniqueConstraint("provider_id", "external_id", name="uq_provider_external_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True)
    provider_id: Mapped[str] = mapped_column(ForeignKey("data_providers.id"))
    external_id: Mapped[str] = mapped_column(String(200))
    source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id"), nullable=True)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    refresh_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PlaceRelationship(Base):
    __tablename__ = "place_relationships"
    __table_args__ = (
        UniqueConstraint("subject_id", "relation", "object_id", name="uq_place_relationship"),
        CheckConstraint("subject_id <> object_id", name="ck_relationship_not_self"),
        CheckConstraint(_in("relation", RELATIONS), name="ck_relation"),
        CheckConstraint(_in("claim_status", CLAIM_STATUSES), name="ck_relationship_claim"),
        CheckConstraint("claim_status = 'unverified' OR source_id IS NOT NULL", name="ck_relationship_sourced"),
        CheckConstraint(
            "claim_status <> 'verified' OR (evidence IS NOT NULL AND expires_at IS NOT NULL)",
            name="ck_relationship_verified_evidence",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    subject_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True)
    relation: Mapped[str] = mapped_column(String(30))
    object_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True)
    claim_status: Mapped[str] = mapped_column(String(20))
    source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id"), nullable=True)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)  # verbatim text from the source only
    curator_note: Mapped[str | None] = mapped_column(Text, nullable=True)  # context; never shown as a quote
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PlaceFact(Base):
    """Versioned, source-attributed knowledge. Never updated in place: a new version supersedes."""

    __tablename__ = "place_facts"
    __table_args__ = (
        UniqueConstraint("place_id", "fact_key", "language", "version", name="uq_place_fact_version"),
        CheckConstraint(_in("claim_status", CLAIM_STATUSES), name="ck_fact_claim"),
        CheckConstraint(_in("value_status", ("known", "unknown")), name="ck_fact_value_status"),
        CheckConstraint("value_status = 'known' OR value IS NULL", name="ck_fact_unknown_has_no_value"),
        CheckConstraint("claim_status = 'unverified' OR source_id IS NOT NULL", name="ck_fact_sourced"),
        CheckConstraint("claim_status <> 'verified' OR expires_at IS NOT NULL", name="ck_fact_verified_expires"),
        CheckConstraint("claim_status <> 'verified' OR evidence IS NOT NULL", name="ck_fact_verified_evidence"),
        CheckConstraint("expires_at IS NULL OR expires_at > checked_at", name="ck_fact_expiry_order"),
        Index(
            "uq_place_fact_current_per_source",
            # coalesce: NULLs are distinct in unique indexes, which would allow several current unsourced facts.
            "place_id", "fact_key", "language", text("coalesce(source_id, '')"),
            unique=True, sqlite_where=text("is_current"), postgresql_where=text("is_current"),
        ),
    )  # fmt: skip
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True)
    fact_key: Mapped[str] = mapped_column(String(60))
    language: Mapped[str] = mapped_column(String(20), default="en")
    # none_as_null: an unknown value is SQL NULL (enforced by ck_fact_unknown_has_no_value), not JSON null.
    value: Mapped[Any] = mapped_column(JSONNullable, nullable=True)
    value_status: Mapped[str] = mapped_column(String(10))
    claim_status: Mapped[str] = mapped_column(String(20))
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)  # verbatim text from the source only
    curator_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id"), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confidence: Mapped[float] = mapped_column(Float)
    version: Mapped[int] = mapped_column(Integer)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    supersedes_id: Mapped[str | None] = mapped_column(ForeignKey("place_facts.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


PROPOSAL_STATUSES = ("pending", "approved", "rejected")
EVIDENCE_CHECKS = ("matched_snapshot", "no_snapshot", "no_evidence")


class FactProposal(Base):
    """A curator's proposed fact version. Nothing reaches place_facts until a different curation admin
    approves it; the same constraints as place_facts apply here so a bad proposal cannot even be queued."""

    __tablename__ = "place_fact_proposals"
    __table_args__ = (
        CheckConstraint(_in("status", PROPOSAL_STATUSES), name="ck_proposal_status"),
        CheckConstraint(_in("claim_status", CLAIM_STATUSES), name="ck_proposal_claim"),
        CheckConstraint(_in("value_status", ("known", "unknown")), name="ck_proposal_value_status"),
        CheckConstraint("value_status = 'known' OR value IS NULL", name="ck_proposal_unknown_has_no_value"),
        CheckConstraint("claim_status = 'unverified' OR source_id IS NOT NULL", name="ck_proposal_sourced"),
        CheckConstraint("claim_status <> 'verified' OR evidence IS NOT NULL", name="ck_proposal_verified_evidence"),
        CheckConstraint("expires_at IS NULL OR expires_at > checked_at", name="ck_proposal_expiry_order"),
        CheckConstraint(_in("evidence_check", EVIDENCE_CHECKS), name="ck_proposal_evidence_check"),
        CheckConstraint("(status = 'pending') = (decided_by IS NULL)", name="ck_proposal_decided"),
        CheckConstraint("(status = 'approved') = (published_fact_id IS NOT NULL)", name="ck_proposal_published"),
        CheckConstraint("decided_by IS NULL OR decided_by <> proposed_by", name="ck_proposal_four_eyes"),
        # One pending proposal per fact and source; closes the race in the application-level duplicate check.
        Index(
            "uq_pending_fact_proposal",
            "place_id", "fact_key", "language", text("coalesce(source_id, '')"),
            unique=True, sqlite_where=text("status = 'pending'"), postgresql_where=text("status = 'pending'"),
        ),
    )  # fmt: skip
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True)
    fact_key: Mapped[str] = mapped_column(String(60))
    language: Mapped[str] = mapped_column(String(20), default="en")
    value: Mapped[Any] = mapped_column(JSONNullable, nullable=True)
    value_status: Mapped[str] = mapped_column(String(10))
    claim_status: Mapped[str] = mapped_column(String(20))
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    curator_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id"), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # server-derived, never client-set
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confidence: Mapped[float] = mapped_column(Float)
    evidence_check: Mapped[str] = mapped_column(String(20))
    conflicts: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    proposed_by: Mapped[str] = mapped_column(String(64))
    # Authentication mode the proposer and approver used. "dev" (header) identities are not attributable people.
    auth_mode: Mapped[str] = mapped_column(String(20))
    proposed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    conflicts_acknowledged: Mapped[bool] = mapped_column(Boolean, default=False)
    published_fact_id: Mapped[str | None] = mapped_column(ForeignKey("place_facts.id"), nullable=True)


class CurationAuditEvent(Base):
    """Append-only record of every curation write (staff actions on shared catalog data). Kept apart from
    per-user trip audit so that a curator deleting their own account does not erase who published a fact."""

    __tablename__ = "curation_audit_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    actor: Mapped[str] = mapped_column(String(64), index=True)
    action: Mapped[str] = mapped_column(String(60))
    entity_type: Mapped[str] = mapped_column(String(30))
    entity_id: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Accommodation(Base):
    """Stable property identity. Amenities, parking, accessibility and policies are place_facts.
    Prices and availability are never stored here (they are live, provider-licensed data)."""

    __tablename__ = "accommodations"
    __table_args__ = (CheckConstraint(_in("property_type", ACCOMMODATION_TYPES), name="ck_property_type"),)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), primary_key=True)
    property_type: Mapped[str] = mapped_column(String(20))
    brand: Mapped[str | None] = mapped_column(String(120), nullable=True)
    street: Mapped[str | None] = mapped_column(String(300), nullable=True)
    locality: Mapped[str | None] = mapped_column(String(120), nullable=True)
    region_code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    country_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    official_website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    verification_status: Mapped[str] = mapped_column(String(20), default="unverified")
    source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id"), nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PlaceStatusEvent(Base):
    """CR-003 compatibility: closures, hazards and status changes with geographic relevance."""

    __tablename__ = "place_status_events"
    __table_args__ = (
        CheckConstraint(
            _in("event_type", ("closure", "partial_closure", "hazard", "advisory", "reopening")), name="ck_event_type"
        ),
        CheckConstraint(_in("severity", ("info", "warning", "critical")), name="ck_event_severity"),
        CheckConstraint("expires_at > checked_at", name="ck_event_expiry"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True)
    event_type: Mapped[str] = mapped_column(String(30))
    severity: Mapped[str] = mapped_column(String(10))
    summary: Mapped[str] = mapped_column(Text)
    applies_to_descendants: Mapped[bool] = mapped_column(Boolean, default=True)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_status: Mapped[str] = mapped_column(String(20))
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NarrationScript(Base):
    """Reusable destination content. Must cite facts; only approved scripts are ever played."""

    __tablename__ = "narration_scripts"
    __table_args__ = (
        CheckConstraint(
            _in("variant", ("short", "detailed", "family", "cultural", "geology", "audio_guide")),
            name="ck_narration_variant",
        ),
        CheckConstraint(_in("status", ("draft", "approved", "retired")), name="ck_narration_status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True)
    variant: Mapped[str] = mapped_column(String(20))
    language: Mapped[str] = mapped_column(String(20), default="en")
    text: Mapped[str] = mapped_column(Text)
    cited_fact_ids: Mapped[list[str]] = mapped_column(JSONType)
    labels: Mapped[list[str]] = mapped_column(JSONType, default=list)  # e.g. ["folklore"], ["disputed"]
    origin: Mapped[str] = mapped_column(String(20))  # authored | generated
    status: Mapped[str] = mapped_column(String(20), default="draft")
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- private (per user / per trip) ----------------------------------------------------------------
class PlaceCandidate(Base):
    """A user-submitted or extracted place that is NOT in the shared catalog. Never auto-published."""

    __tablename__ = "place_candidates"
    __table_args__ = (
        CheckConstraint(_in("status", ("pending", "linked", "rejected", "promoted")), name="ck_candidate_status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(300))
    normalized_name: Mapped[str] = mapped_column(Text)
    place_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    locality_hint: Mapped[str | None] = mapped_column(String(200), nullable=True)
    origin: Mapped[str] = mapped_column(String(30))  # reservation_import | trip_stop
    status: Mapped[str] = mapped_column(String(20), default="pending")
    promoted_place_id: Mapped[str | None] = mapped_column(ForeignKey("places.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReservationImport(Base):
    """Private reservation data. Lives with the trip; deleted with it; never copied to the catalog."""

    __tablename__ = "reservation_imports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # lodging (M1); transport later (CR-004)
    property_name: Mapped[str] = mapped_column(String(300))
    street: Mapped[str | None] = mapped_column(String(300), nullable=True)
    locality: Mapped[str | None] = mapped_column(String(120), nullable=True)
    region_code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    provider_ref: Mapped[dict[str, str] | None] = mapped_column(JSONType, nullable=True)
    check_in_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    check_out_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    confirmation_masked: Mapped[str | None] = mapped_column(String(20), nullable=True)  # e.g. ****1234
    status: Mapped[str] = mapped_column(String(20), default="unmatched")  # unmatched|linked|candidate
    linked_place_id: Mapped[str | None] = mapped_column(ForeignKey("places.id", ondelete="SET NULL"), nullable=True)
    candidate_id: Mapped[str | None] = mapped_column(
        ForeignKey("place_candidates.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReservationMatch(Base):
    __tablename__ = "reservation_matches"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    reservation_id: Mapped[str] = mapped_column(ForeignKey("reservation_imports.id", ondelete="CASCADE"), index=True)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"))
    rank: Mapped[int] = mapped_column(Integer)
    score: Mapped[float] = mapped_column(Float)
    reasons: Mapped[list[str]] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(String(20), default="proposed")  # proposed|confirmed|rejected
