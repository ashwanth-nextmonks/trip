"""Provider adapters for destination enrichment. No real provider is connected in M1.

Pipeline: discover -> fetch authorized record -> normalize -> match -> store with provenance and the
provider's licensing limits -> schedule refresh. A record that matches an existing place only by name
is stored as a separate *candidate* flagged as a possible duplicate; a curator decides.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from .matching import rank
from .models import DataProvider, PlaceExternalId, Source
from .service import CatalogError, add_alias, add_external_id, add_fact, create_place, load_catalog


@dataclass(frozen=True)
class NormalizedFact:
    key: str
    value: Any
    claim_status: str
    confidence: float
    evidence: str | None = None
    ttl: timedelta = timedelta(days=30)


@dataclass(frozen=True)
class NormalizedPlaceRecord:
    provider_id: str
    external_id: str
    name: str
    place_type: str
    source_url: str
    retrieved_at: datetime
    aliases: tuple[str, ...] = ()
    facts: tuple[NormalizedFact, ...] = ()


class PlaceDataProvider(Protocol):
    provider_id: str

    def discover(self, query: str) -> list[str]:
        """Return provider external ids for a query. Must only use authorized endpoints."""
        ...

    def fetch(self, external_id: str) -> NormalizedPlaceRecord | None:
        """Return a normalized record, or None when unavailable (never a guessed record)."""
        ...


@dataclass
class IngestResult:
    place_id: str | None
    action: str  # updated_existing | created_candidate | not_stored
    possible_duplicates: list[str] = field(default_factory=list)
    refresh_due_at: datetime | None = None


def ingest(db: Session, record: NormalizedPlaceRecord, now: datetime) -> IngestResult:
    provider = db.get(DataProvider, record.provider_id)
    if provider is None:
        raise CatalogError("PROVIDER_UNKNOWN", f"Provider {record.provider_id} is not registered")
    if not provider.storage_allowed:
        return IngestResult(None, "not_stored")  # use transiently only; licence forbids storage
    src = Source(
        provider_id=provider.id,
        source_type="provider_record",
        url=record.source_url,
        title=f"{provider.name} record {record.external_id}",
        retrieved_at=record.retrieved_at,
    )
    db.add(src)
    db.flush()
    existing = db.scalars(
        select(PlaceExternalId).where(
            PlaceExternalId.provider_id == record.provider_id, PlaceExternalId.external_id == record.external_id
        )
    ).first()
    duplicates: list[str] = []
    if existing is not None:
        place_id, action = existing.place_id, "updated_existing"
    else:
        m = rank(record.name, load_catalog(db), allowed_types={record.place_type}, include_candidates=True)
        duplicates = [s.place_id for s in m.suggestions if s.score >= 0.95]
        place = create_place(
            db,
            name=record.name,
            place_type=record.place_type,
            created_from="provider",
            status="candidate",
            allow_duplicate_of=duplicates[0] if duplicates else None,
        )
        place_id, action = place.id, "created_candidate"
        for alias in record.aliases:
            add_alias(db, place_id, alias, "alternate", source_id=src.id)
    soonest: datetime | None = None
    for f in record.facts:
        fact = add_fact(
            db,
            place_id,
            f.key,
            value=f.value,
            claim_status=f.claim_status,
            checked_at=record.retrieved_at,
            expires_at=record.retrieved_at + f.ttl,
            confidence=f.confidence,
            source_id=src.id,
            evidence=f.evidence,
        )
        if fact.expires_at and (soonest is None or fact.expires_at < soonest):
            soonest = fact.expires_at
    ext = add_external_id(db, place_id, record.provider_id, record.external_id, source_id=src.id)
    ext.refresh_due_at = soonest
    db.flush()
    return IngestResult(place_id, action, duplicates, soonest)


def due_for_refresh(db: Session, now: datetime) -> list[tuple[str, str]]:
    """(provider_id, external_id) pairs whose cached facts expire before now."""
    rows = db.scalars(select(PlaceExternalId).where(PlaceExternalId.refresh_due_at.is_not(None)))
    out = []
    for r in rows:
        due = r.refresh_due_at
        assert due is not None
        if (due if due.tzinfo else due.replace(tzinfo=now.tzinfo)) <= now:
            out.append((r.provider_id, r.external_id))
    return out
