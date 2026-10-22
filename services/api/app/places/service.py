"""Catalog operations. All writes to the shared catalog go through here (seed loader, curation,
enrichment). User actions only ever create private candidates or private reservation links."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..engine.content import Itinerary
from .matching import CatalogEntry, MatchResult, find_duplicates, normalize_name, rank
from .models import (
    ACCOMMODATION_PLACE_TYPES,
    Accommodation,
    DataProvider,
    NarrationScript,
    Place,
    PlaceAlias,
    PlaceCandidate,
    PlaceExternalId,
    PlaceFact,
    PlaceRelationship,
    PlaceStatusEvent,
    ReservationImport,
    ReservationMatch,
    Source,
)
from .search_index import index_place

CONTAINMENT = ("located_in", "part_of")
# Live, provider-licensed values that must never become permanent catalog attributes.
FORBIDDEN_FACT_KEYS = frozenset({"price", "rate", "nightly_rate", "availability", "room_availability", "live_status"})
NARRATABLE_CLAIMS = frozenset({"verified", "folklore", "disputed"})
MIN_NARRATION_CONFIDENCE = 0.7


def aware(dt: datetime) -> datetime:
    """Stored values are UTC; SQLite returns them without tzinfo."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class CatalogError(ValueError):
    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code, self.extra = code, extra


# --- read model -------------------------------------------------------------------------------------
def ancestors_map(db: Session) -> dict[str, set[str]]:
    """Transitive located_in/part_of ancestors. Disputed relationships are ignored."""
    parents: dict[str, set[str]] = defaultdict(set)
    for r in db.scalars(
        select(PlaceRelationship).where(
            PlaceRelationship.relation.in_(CONTAINMENT), PlaceRelationship.claim_status != "disputed"
        )
    ):
        parents[r.subject_id].add(r.object_id)
    out: dict[str, set[str]] = {}

    def walk(pid: str, seen: set[str]) -> set[str]:
        if pid in out:
            return out[pid]
        acc: set[str] = set()
        for p in parents.get(pid, ()):
            if p in seen:
                continue
            acc |= {p} | walk(p, seen | {p})
        out[pid] = acc
        return acc

    for pid in list(parents):
        walk(pid, {pid})
    return out


def load_catalog(db: Session) -> list[CatalogEntry]:
    aliases: dict[str, list[str]] = defaultdict(list)
    for a in db.scalars(select(PlaceAlias)):
        aliases[a.place_id].append(a.normalized_alias)
    ext: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for x in db.scalars(select(PlaceExternalId)):
        ext[x.place_id].add((x.provider_id, x.external_id))
    anc = ancestors_map(db)
    return [
        CatalogEntry(
            place_id=p.id,
            canonical_name=p.canonical_name,
            place_type=p.place_type,
            status=p.status,
            names=tuple({p.normalized_name, *aliases[p.id]}),
            ancestors=frozenset(anc.get(p.id, set())),
            external_ids=frozenset(ext[p.id]),
        )
        for p in db.scalars(select(Place))
    ]


# --- curation writes ----------------------------------------------------------------------------------
def create_place(
    db: Session,
    *,
    name: str,
    place_type: str,
    created_from: str,
    status: str = "candidate",
    verification_status: str = "unverified",
    slug: str | None = None,
    country_code: str | None = None,
    parent_ids: set[str] | None = None,
    allow_duplicate_of: str | None = None,
) -> Place:
    if not normalize_name(name):
        raise CatalogError("PLACE_NAME_EMPTY", "A place name must contain letters or digits")
    dups = find_duplicates(name, place_type, parent_ids or set(), load_catalog(db))
    if dups and allow_duplicate_of not in dups:
        raise CatalogError("DUPLICATE_PLACE", f"'{name}' duplicates an existing {place_type}", existing=dups)
    place = Place(
        slug=slug,
        place_type=place_type,
        canonical_name=name,
        normalized_name=normalize_name(name),
        country_code=country_code,
        status=status,
        verification_status=verification_status,
        created_from=created_from,
    )
    db.add(place)
    db.flush()
    index_place(db, place.id)
    return place


def add_alias(
    db: Session,
    place_id: str,
    alias: str,
    alias_type: str,
    *,
    language: str | None = None,
    source_id: str | None = None,
    allow_shared_name: bool = False,  # e.g. two real towns called Springdale in different states
) -> PlaceAlias:
    _licensed_expiry(db, source_id, None, None)
    norm = normalize_name(alias)
    if not norm:
        raise CatalogError("PLACE_NAME_EMPTY", "An alias must contain letters or digits")
    place = db.get(Place, place_id)
    if place is None:
        raise CatalogError("PLACE_NOT_FOUND", "Unknown place")
    clash = [
        e.place_id
        for e in load_catalog(db)
        if e.place_id != place_id
        and e.place_type == place.place_type
        and e.status not in ("merged", "retired")
        and norm in e.names
    ]
    if clash and not allow_shared_name:
        raise CatalogError("ALIAS_CONFLICT", f"'{alias}' already names another {place.place_type}", existing=clash)
    row = PlaceAlias(
        place_id=place_id,
        alias=alias,
        normalized_alias=normalize_name(alias),
        alias_type=alias_type,
        language=language,
        source_id=source_id,
    )
    db.add(row)
    db.flush()
    index_place(db, place_id)
    return row


def _licensed_expiry(
    db: Session, source_id: str | None, checked_at: datetime | None, expires_at: datetime | None
) -> datetime | None:
    """Every write citing a source goes through the provider's licence: storage must be allowed and the
    expiry is capped at the provider's maximum cache duration."""
    if source_id is None:
        return expires_at
    source = db.get(Source, source_id)
    provider = db.get(DataProvider, source.provider_id) if source else None
    if source is None or provider is None:
        raise CatalogError("SOURCE_UNKNOWN", "Catalog data must reference a registered source")
    if not provider.storage_allowed:
        raise CatalogError("LICENSE_FORBIDS_STORAGE", f"{provider.name} does not allow storing its data")
    if provider.max_cache_seconds is not None and checked_at is not None:
        cap = checked_at + timedelta(seconds=provider.max_cache_seconds)
        return cap if expires_at is None else min(expires_at, cap)
    return expires_at


licensed_expiry = _licensed_expiry


def add_external_id(
    db: Session,
    place_id: str,
    provider_id: str,
    external_id: str,
    *,
    source_id: str | None = None,
    evidence: str | None = None,
    refresh_due_at: datetime | None = None,
) -> PlaceExternalId:
    _licensed_expiry(db, source_id, None, None)
    existing = db.scalars(
        select(PlaceExternalId).where(
            PlaceExternalId.provider_id == provider_id, PlaceExternalId.external_id == external_id
        )
    ).first()
    if existing and existing.place_id != place_id:
        raise CatalogError(
            "PROVIDER_ID_CONFLICT",
            f"{provider_id}:{external_id} already identifies another place",
            existing=existing.place_id,
        )
    if existing:
        return existing
    row = PlaceExternalId(
        place_id=place_id,
        provider_id=provider_id,
        external_id=external_id,
        source_id=source_id,
        evidence=evidence,
        refresh_due_at=refresh_due_at,
    )
    db.add(row)
    db.flush()
    return row


def add_relationship(
    db: Session,
    subject_id: str,
    relation: str,
    object_id: str,
    *,
    claim_status: str,
    source_id: str | None = None,
    evidence: str | None = None,
    curator_note: str | None = None,
    confidence: float = 0.0,
    checked_at: datetime | None = None,
    expires_at: datetime | None = None,
) -> PlaceRelationship:
    if relation in CONTAINMENT and subject_id in ancestors_map(db).get(object_id, set()) | {object_id}:
        raise CatalogError("RELATIONSHIP_CYCLE", "A place cannot be inside one of its own descendants")
    expires_at = _licensed_expiry(db, source_id, checked_at, expires_at)
    row = PlaceRelationship(
        subject_id=subject_id,
        relation=relation,
        object_id=object_id,
        claim_status=claim_status,
        source_id=source_id,
        evidence=evidence,
        curator_note=curator_note,
        confidence=confidence,
        checked_at=checked_at,
        expires_at=expires_at,
    )
    db.add(row)
    db.flush()
    return row


def add_fact(
    db: Session,
    place_id: str,
    fact_key: str,
    *,
    value: Any,
    claim_status: str,
    checked_at: datetime,
    confidence: float,
    source_id: str | None = None,
    expires_at: datetime | None = None,
    evidence: str | None = None,
    curator_note: str | None = None,
    language: str = "en",
    also_supersedes: list[PlaceFact] | None = None,
) -> PlaceFact:
    """Append a fact version. A newer fact from the same source supersedes the previous one; facts
    from different sources coexist (and are reported as conflicting when they disagree).
    `also_supersedes`: current facts from earlier retrievals of the same document (curation re-checks)."""
    if fact_key in FORBIDDEN_FACT_KEYS:
        raise CatalogError("FACT_KEY_FORBIDDEN", f"'{fact_key}' is live provider data and is never stored")
    expires_at = _licensed_expiry(db, source_id, checked_at, expires_at)
    if value is not None and expires_at is None:
        raise CatalogError("FACT_EXPIRY_REQUIRED", "Every known value needs an expiry, including folklore")
    prior = db.scalars(
        select(PlaceFact).where(
            PlaceFact.place_id == place_id,
            PlaceFact.fact_key == fact_key,
            PlaceFact.language == language,
            PlaceFact.is_current.is_(True),
            PlaceFact.source_id.is_(None) if source_id is None else PlaceFact.source_id == source_id,
        )
    ).first()
    priors = [p for p in [prior, *(also_supersedes or [])] if p is not None]
    if any((p.place_id, p.fact_key, p.language) != (place_id, fact_key, language) for p in priors):
        raise CatalogError("FACT_SUPERSEDE_INVALID", "Only a version of the same fact can be superseded")
    prior = max(priors, key=lambda p: p.version, default=None)
    version = (
        db.scalar(
            select(func.max(PlaceFact.version)).where(
                PlaceFact.place_id == place_id, PlaceFact.fact_key == fact_key, PlaceFact.language == language
            )
        )
        or 0
    ) + 1
    for p in priors:
        p.is_current = False
    if priors:
        db.flush()  # the partial unique index allows one current fact per (place, key, language, source)
    fact = PlaceFact(
        place_id=place_id,
        fact_key=fact_key,
        language=language,
        value=value,
        value_status="unknown" if value is None else "known",
        claim_status=claim_status,
        evidence=evidence,
        curator_note=curator_note,
        source_id=source_id,
        checked_at=checked_at,
        expires_at=expires_at,
        confidence=confidence,
        version=version,
        is_current=True,
        supersedes_id=prior.id if prior else None,
    )
    db.add(fact)
    db.flush()
    return fact


def merge_places(db: Session, duplicate_id: str, into_id: str) -> None:
    """Curator action. The duplicate stays (so references remain explainable) but is never suggested."""
    dup, target = db.get(Place, duplicate_id), db.get(Place, into_id)
    if dup is None or target is None or dup.id == target.id:
        raise CatalogError("MERGE_INVALID", "Both places must exist and differ")
    if dup.status in ("merged", "retired") or target.status != "active":
        raise CatalogError("MERGE_INVALID", "Only a current place can be merged, and only into an active place")
    dup.status, dup.merged_into_id = "merged", target.id
    db.flush()


# --- facts read model ------------------------------------------------------------------------------
def freshness(f: PlaceFact, now: datetime) -> str:
    if f.expires_at is None:
        return "no_expiry"
    return "fresh" if now < aware(f.expires_at) else "stale"


def source_json(src: Source, providers: dict[str, DataProvider]) -> dict[str, Any]:
    prov = providers.get(src.provider_id)
    return {
        "url": src.url, "title": src.title, "publisher": src.publisher,
        "retrieved_at": aware(src.retrieved_at).isoformat(), "content_sha256": src.content_sha256,
        "attribution": prov.attribution_text if prov and prov.attribution_required else None,
        "redistribution_allowed": bool(prov and prov.redistribution_allowed),
    }  # fmt: skip


def fact_json(
    f: PlaceFact, now: datetime, sources: dict[str, Source], providers: dict[str, DataProvider]
) -> dict[str, Any]:
    src = sources.get(f.source_id or "")
    stale = freshness(f, now) == "stale"
    return {
        "id": f.id, "key": f.fact_key, "language": f.language,
        # Stale facts are reported as unknown; their last value is kept only for audit.
        "value": None if stale else f.value,
        "value_status": "unknown" if stale else f.value_status,
        "claim_status": f.claim_status, "freshness": freshness(f, now), "confidence": f.confidence,
        "version": f.version, "checked_at": aware(f.checked_at).isoformat(),
        "expires_at": aware(f.expires_at).isoformat() if f.expires_at else None,
        "evidence": None if stale else f.evidence, "curator_note": f.curator_note,
        "source": source_json(src, providers) if src else None,
    }  # fmt: skip


def current_facts(db: Session, place_id: str, now: datetime) -> dict[str, Any]:
    facts = db.scalars(
        select(PlaceFact)
        .where(PlaceFact.place_id == place_id, PlaceFact.is_current.is_(True))
        .order_by(PlaceFact.fact_key, PlaceFact.version)
    ).all()
    sources = {
        s.id: s for s in db.scalars(select(Source).where(Source.id.in_({f.source_id for f in facts if f.source_id})))
    }
    providers = {p.id: p for p in db.scalars(select(DataProvider))}
    by_key: dict[str, list[PlaceFact]] = defaultdict(list)
    for f in facts:
        by_key[f.fact_key].append(f)
    out: dict[str, Any] = {}
    for key, group in by_key.items():
        rendered = [fact_json(f, now, sources, providers) for f in group]
        known = {repr(r["value"]) for r in rendered if r["value_status"] == "known"}
        status = "conflicting" if len(known) > 1 else ("known" if known else "unknown")
        out[key] = {"status": status, "facts": rendered}
    return out


def place_json(db: Session, p: Place, now: datetime, *, detail: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": p.id, "slug": p.slug, "name": p.canonical_name, "type": p.place_type, "record_status": p.status,
        "verification_status": p.verification_status, "merged_into_id": p.merged_into_id,
        "coordinates": {"lat": p.lat, "lon": p.lon} if p.lat is not None else None,
    }  # fmt: skip
    if detail:
        out["aliases"] = [
            {"alias": a.alias, "type": a.alias_type, "language": a.language}
            for a in db.scalars(
                select(PlaceAlias)
                .where(PlaceAlias.place_id == p.id)
                .order_by(PlaceAlias.normalized_alias, PlaceAlias.id)
            )
        ]
        out["external_ids"] = [
            {"provider": x.provider_id, "id": x.external_id}
            for x in db.scalars(
                select(PlaceExternalId)
                .where(PlaceExternalId.place_id == p.id)
                .order_by(PlaceExternalId.provider_id, PlaceExternalId.external_id)
            )
        ]
        names = {q.id: q.canonical_name for q in db.scalars(select(Place))}
        out["relationships"] = [
            {
                "relation": r.relation,
                "object_id": r.object_id,
                "object_name": names.get(r.object_id),
                "claim_status": r.claim_status,
                "freshness": "no_expiry"
                if r.expires_at is None
                else ("fresh" if now < aware(r.expires_at) else "stale"),
                "confidence": r.confidence,
                "evidence": r.evidence,
                "curator_note": r.curator_note,
            }
            for r in db.scalars(
                select(PlaceRelationship)
                .where(PlaceRelationship.subject_id == p.id)
                .order_by(PlaceRelationship.relation, PlaceRelationship.object_id, PlaceRelationship.id)
            )
        ]
        out["facts"] = current_facts(db, p.id, now)
        acc = db.get(Accommodation, p.id)
        out["accommodation"] = None if acc is None else {
            "property_type": acc.property_type, "brand": acc.brand, "street": acc.street, "locality": acc.locality,
            "region_code": acc.region_code, "postal_code": acc.postal_code, "country_code": acc.country_code,
            "official_website": acc.official_website, "verification_status": acc.verification_status,
        }  # fmt: skip
    return out


# --- itinerary integration -----------------------------------------------------------------------------
def suggestions_for_itinerary(db: Session, it: Itinerary) -> list[dict[str, Any]]:
    catalog = load_catalog(db)
    rows = []
    for d in it.days:
        for s in d.stops:
            if s.place_id:
                continue
            m = rank(s.place_name, catalog, include_candidates=True)
            rows.append({"stop_key": s.stop_key, "day": d.day_index, "place_name": s.place_name, **match_json(m)})
    return rows


def match_json(m: MatchResult) -> dict[str, Any]:
    return {
        "outcome": m.outcome,
        "reason": m.reason,
        "auto_link": False,
        "suggestions": [s.__dict__ for s in m.suggestions],
    }


@dataclass(frozen=True)
class PlaceRefView:
    status: str
    canonical_name: str
    merged_into_id: str | None


@dataclass(frozen=True)
class PlaceEventView:
    place_id: str
    event_type: str
    severity: str
    summary: str
    applies_to_descendants: bool
    starts_at: datetime | None
    ends_at: datetime | None
    verification_status: str
    checked_at: datetime
    expires_at: datetime
    event_id: str


def refs_for(db: Session, place_ids: set[str]) -> dict[str, PlaceRefView]:
    if not place_ids:
        return {}
    return {
        p.id: PlaceRefView(p.status, p.canonical_name, p.merged_into_id)
        for p in db.scalars(select(Place).where(Place.id.in_(place_ids)))
    }


def events_for(db: Session, place_ids: set[str], anc: dict[str, set[str]]) -> list[PlaceEventView]:
    relevant = set(place_ids)
    for pid in place_ids:
        relevant |= anc.get(pid, set())
    if not relevant:
        return []
    return [
        PlaceEventView(
            e.place_id,
            e.event_type,
            e.severity,
            e.summary,
            e.applies_to_descendants,
            aware(e.starts_at) if e.starts_at else None,
            aware(e.ends_at) if e.ends_at else None,
            e.verification_status,
            aware(e.checked_at),
            aware(e.expires_at),
            e.id,
        )
        for e in db.scalars(select(PlaceStatusEvent).where(PlaceStatusEvent.place_id.in_(relevant)))
    ]


# --- reservation matching (CR-004 compatible) ----------------------------------------------------------------
def resolve_locality(db: Session, locality: str | None, region_code: str | None) -> str | None:
    if not locality:
        return None
    m = rank(locality, load_catalog(db), allowed_types={"city"})
    return m.suggestions[0].place_id if m.outcome == "exact" else None


def match_reservation(db: Session, res: ReservationImport) -> MatchResult:
    within = resolve_locality(db, res.locality, res.region_code)
    provider_ref = None
    if res.provider_ref and res.provider_ref.get("provider") and res.provider_ref.get("id"):
        provider_ref = (res.provider_ref["provider"], res.provider_ref["id"])
    return rank(
        res.property_name,
        load_catalog(db),
        within=within,
        allowed_types=set(ACCOMMODATION_PLACE_TYPES),
        provider_ref=provider_ref,
        include_candidates=True,
    )


# --- narration ----------------------------------------------------------------------------------------
def approve_narration(db: Session, script: NarrationScript, approver: str, now: datetime) -> NarrationScript:
    """Human approval gate. Every cited fact must be current, fresh, known and narratable; folklore and
    disputed claims must be labelled as such so playback can say so."""
    if not script.cited_fact_ids:
        raise CatalogError("NARRATION_UNGROUNDED", "Narration must cite at least one fact")
    facts = {f.id: f for f in db.scalars(select(PlaceFact).where(PlaceFact.id.in_(script.cited_fact_ids)))}
    for fid in script.cited_fact_ids:
        f = facts.get(fid)
        if f is None or f.place_id != script.place_id:
            raise CatalogError("NARRATION_FACT_INVALID", f"Fact {fid} does not belong to this place")
        if not f.is_current or f.value_status != "known" or freshness(f, now) == "stale":
            raise CatalogError("NARRATION_FACT_UNUSABLE", f"Fact {fid} is superseded, unknown or stale")
        if f.confidence < MIN_NARRATION_CONFIDENCE:
            raise CatalogError("NARRATION_FACT_LOW_CONFIDENCE", f"Fact {fid} confidence {f.confidence} is too low")
        if f.claim_status not in NARRATABLE_CLAIMS:
            raise CatalogError("NARRATION_FACT_UNVERIFIED", f"Fact {fid} is {f.claim_status}")
        if f.claim_status in ("folklore", "disputed") and f.claim_status not in script.labels:
            raise CatalogError("NARRATION_LABEL_MISSING", f"Script cites {f.claim_status}; label it as such")
    script.status, script.approved_by, script.approved_at = "approved", approver, now
    db.flush()
    return script


def _narratable(f: PlaceFact, script: NarrationScript, now: datetime) -> bool:
    """The same rules as approval, re-applied every time a script would be played."""
    return (
        f.place_id == script.place_id
        and f.is_current
        and f.value_status == "known"
        and freshness(f, now) != "stale"
        and f.confidence >= MIN_NARRATION_CONFIDENCE
        and f.claim_status in NARRATABLE_CLAIMS
        and (f.claim_status not in ("folklore", "disputed") or f.claim_status in script.labels)
    )


def playable_narration(db: Session, place_id: str, now: datetime) -> list[NarrationScript]:
    """Approved scripts whose cited facts are all still current and fresh (re-checked at play time)."""
    out = []
    for s in db.scalars(
        select(NarrationScript).where(NarrationScript.place_id == place_id, NarrationScript.status == "approved")
    ):
        facts = db.scalars(select(PlaceFact).where(PlaceFact.id.in_(s.cited_fact_ids))).all()
        if len(facts) == len(s.cited_fact_ids) and all(_narratable(f, s, now) for f in facts):
            out.append(s)
    return out


def create_candidate(
    db: Session, *, owner_id: str, trip_id: str, name: str, place_type: str | None, locality: str | None, origin: str
) -> PlaceCandidate:
    c = PlaceCandidate(
        owner_id=owner_id,
        trip_id=trip_id,
        name=name,
        normalized_name=normalize_name(name),
        place_type=place_type,
        locality_hint=locality,
        origin=origin,
    )
    db.add(c)
    db.flush()
    return c


__all__ = [
    "CatalogError", "ReservationMatch", "add_alias", "add_external_id", "add_fact", "add_relationship",
    "approve_narration", "create_candidate", "create_place", "current_facts", "load_catalog",
    "match_reservation", "merge_places", "place_json", "playable_narration", "suggestions_for_itinerary",
]  # fmt: skip
