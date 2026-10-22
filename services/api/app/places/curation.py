"""T-CR005-C1 minimal curation: source registration with content hashes, licence-gated snapshots, fact
proposals, an admin review queue and explicit approval. Facts reach `place_facts` only through `approve`,
which calls the same `add_fact` the seed loader uses, so licensing, evidence, expiry and versioning rules are
enforced once. Curation never reads or writes trips, reservations, profiles or private place candidates."""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (
    CurationAuditEvent,
    DataProvider,
    FactProposal,
    Place,
    PlaceFact,
    PlaceRelationship,
    Source,
    SourceSnapshot,
)
from .service import (
    FORBIDDEN_FACT_KEYS,
    CatalogError,
    add_fact,
    aware,
    freshness,
    licensed_expiry,
)

CLOCK_SKEW = timedelta(minutes=5)
SOON_STALE = timedelta(days=7)
SNAPSHOT_MAX_CHARS = 400_000
MIN_EVIDENCE_CHARS = 8  # non-space characters; a single letter "matches" any page
# Curation policy on top of any licence cap, measured from the retrieval: access, safety and opening facts
# change quickly, so they must be re-checked within a week; everything else within 30 days.
VOLATILE_KEY_PARTS = ("access", "closure", "closed", "permit", "hazard", "safety", "trail", "road", "hours",
                      "status", "difficulty", "guide", "fee", "open")  # fmt: skip
VOLATILE_TTL = timedelta(days=7)
DEFAULT_TTL = timedelta(days=30)
_TRACKING = re.compile(r"^(utm_[a-z]+|fbclid|gclid|mc_[a-z]+)$", re.I)


def audit(
    db: Session, actor: str, action: str, entity_type: str, entity_id: str, now: datetime, **payload: Any
) -> None:
    db.add(
        CurationAuditEvent(
            actor=actor, action=action, entity_type=entity_type, entity_id=entity_id, payload=payload, at=now
        )
    )


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def utc(dt: datetime) -> datetime:
    """Store UTC only: SQLite keeps wall-clock time and drops the offset, so a +09:00 value would otherwise be
    read back nine hours late (future-dated checks, stretched licence caps)."""
    return aware(dt).astimezone(UTC)


def max_ttl(fact_key: str) -> timedelta:
    return VOLATILE_TTL if any(part in fact_key for part in VOLATILE_KEY_PARTS) else DEFAULT_TTL


def normalize_url(url: str | None) -> str | None:
    """One document, one URL: lower-case scheme and host, no fragment, no tracking parameters, no trailing slash
    on non-root paths."""
    if url is None:
        return None
    parts = urlsplit(url.strip())
    query = urlencode(
        sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING.match(k))
    )
    path = parts.path.rstrip("/") if parts.path not in ("", "/") else "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


def _norm_value(value: Any) -> Any:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _norm_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_norm_value(v) for v in value]
    return value


def _canonical(value: Any) -> str:
    return json.dumps(_norm_value(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _squash(text: str) -> str:
    return " ".join(text.split())


def _visible_text(snap: SourceSnapshot) -> str:
    if snap.media_type != "text/html":
        return snap.content_text
    body = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", snap.content_text)
    return html.unescape(re.sub(r"(?s)<[^>]+>", " ", body))


# --- sources ------------------------------------------------------------------------------------------
def register_source(
    db: Session,
    *,
    user: str,
    now: datetime,
    provider_id: str,
    source_type: str,
    url: str | None,
    title: str | None,
    publisher: str | None,
    retrieved_at: datetime,
    content_sha256: str,
    notes: str | None = None,
    snapshot_text: str | None = None,
    snapshot_media_type: str = "text/plain",
) -> Source:
    provider = db.get(DataProvider, provider_id)
    if provider is None:
        raise CatalogError("PROVIDER_UNKNOWN", "Register sources only for a provider with recorded licence terms")
    retrieved_at = utc(retrieved_at)
    if retrieved_at > now + CLOCK_SKEW:
        raise CatalogError("RETRIEVED_IN_FUTURE", "retrieved_at is in the future")
    same_time = [s for s in _document_sources(db, provider_id, url) if aware(s.retrieved_at) == retrieved_at]
    if any(s.content_sha256 == content_sha256 for s in same_time):
        raise CatalogError("SOURCE_EXISTS", "This retrieval is already registered", existing=same_time[0].id)
    if url is not None and same_time:
        # Two different contents for one URL at one instant cannot be ordered; refuse rather than guess.
        raise CatalogError("RETRIEVAL_TIME_CLASH", "Another retrieval of this URL has the same retrieved_at")
    snapshot_expiry: datetime | None = None
    if snapshot_text is not None:
        if not provider.storage_allowed:
            raise CatalogError("SNAPSHOT_NOT_PERMITTED", f"{provider.name} does not allow storing its content")
        if sha256_hex(snapshot_text) != content_sha256:
            raise CatalogError("SNAPSHOT_HASH_MISMATCH", "The snapshot's UTF-8 SHA-256 differs from content_sha256")
        if provider.max_cache_seconds is not None:
            snapshot_expiry = retrieved_at + timedelta(seconds=provider.max_cache_seconds)
            if snapshot_expiry <= now:
                raise CatalogError("SNAPSHOT_PAST_CACHE_LIMIT", "The licence's cache period for this retrieval is over")
    src = Source(
        provider_id=provider_id,
        source_type=source_type,
        url=url,
        title=title,
        publisher=publisher,
        retrieved_at=retrieved_at,
        notes=notes,
        content_sha256=content_sha256,
        registered_by=user,
        registered_at=now,
    )
    db.add(src)
    db.flush()
    if snapshot_text is not None:
        db.add(
            SourceSnapshot(
                source_id=src.id,
                media_type=snapshot_media_type,
                content_text=snapshot_text,
                content_sha256=content_sha256,
                byte_length=len(snapshot_text.encode("utf-8")),
                stored_by=user,
                stored_at=now,
                expires_at=snapshot_expiry,
            )
        )
        db.flush()
    return src


def snapshot_allowed(db: Session, snap: SourceSnapshot, now: datetime) -> bool:
    """Judged against the provider's *current* terms, so a licence change takes effect immediately."""
    src = db.get(Source, snap.source_id)
    provider = db.get(DataProvider, src.provider_id) if src else None
    if src is None or provider is None or not provider.storage_allowed:
        return False
    if snap.expires_at is not None and aware(snap.expires_at) <= now:
        return False
    cap = provider.max_cache_seconds
    return cap is None or aware(src.retrieved_at) + timedelta(seconds=cap) > now


def live_snapshot(db: Session, source_id: str | None, now: datetime) -> SourceSnapshot | None:
    snap = db.get(SourceSnapshot, source_id) if source_id else None
    if snap is None or not snapshot_allowed(db, snap, now):
        return None
    if sha256_hex(snap.content_text) != snap.content_sha256:
        raise CatalogError("SNAPSHOT_CORRUPT", "The stored snapshot no longer matches its hash")
    return snap


def source_view(db: Session, src: Source, now: datetime) -> dict[str, Any]:
    snap = db.get(SourceSnapshot, src.id)
    return {
        "id": src.id, "provider_id": src.provider_id, "source_type": src.source_type, "url": src.url,
        "title": src.title, "publisher": src.publisher, "retrieved_at": aware(src.retrieved_at).isoformat(),
        "content_sha256": src.content_sha256, "registered_by": src.registered_by,
        "registered_at": aware(src.registered_at).isoformat() if src.registered_at else None,
        "snapshot": None if snap is None else {
            "media_type": snap.media_type, "byte_length": snap.byte_length,
            "stored_at": aware(snap.stored_at).isoformat(),
            "expires_at": aware(snap.expires_at).isoformat() if snap.expires_at else None,
            "status": "available" if snapshot_allowed(db, snap, now) else "expired",
        },
    }  # fmt: skip


# --- same-document retrievals ------------------------------------------------------------------------------
def _document_sources(db: Session, provider_id: str, url: str | None) -> list[Source]:
    """Every registered retrieval of one document: same provider, same URL after normalization. URLs are stored
    exactly as submitted (provenance) and compared normalized."""
    key = normalize_url(url)
    if key is None:
        return []
    rows = db.scalars(select(Source).where(Source.provider_id == provider_id, Source.url.is_not(None)))
    return [s for s in rows if normalize_url(s.url) == key]


def _retrievals(db: Session, source_id: str) -> tuple[Source, list[Source]]:
    """The source and every *other* registered retrieval of the same document."""
    src = db.get(Source, source_id)
    if src is None:
        raise CatalogError("SOURCE_UNKNOWN", "Catalog data must reference a registered source")
    return src, [s for s in _document_sources(db, src.provider_id, src.url) if s.id != src.id]


def _current(db: Session, place_id: str, fact_key: str, language: str, source_ids: list[str]) -> list[PlaceFact]:
    if not source_ids:
        return []
    return list(
        db.scalars(
            select(PlaceFact).where(
                PlaceFact.place_id == place_id,
                PlaceFact.fact_key == fact_key,
                PlaceFact.language == language,
                PlaceFact.is_current.is_(True),
                PlaceFact.source_id.in_(source_ids),
            )
        )
    )


def _superseded(
    db: Session, place_id: str, fact_key: str, language: str, source_id: str, checked_at: datetime
) -> tuple[list[PlaceFact], list[PlaceFact]]:
    """(same-source current facts, earlier-retrieval current facts) this proposal would supersede. Raises if
    the same source or a later retrieval already holds a newer check: an older observation never wins."""
    src, others = _retrievals(db, source_id)
    retrieved = aware(src.retrieved_at)
    earlier = [o.id for o in others if aware(o.retrieved_at) < retrieved]
    later = [o.id for o in others if aware(o.retrieved_at) > retrieved]
    same = _current(db, place_id, fact_key, language, [src.id])
    if any(aware(f.checked_at) > checked_at for f in same) or _current(db, place_id, fact_key, language, later):
        raise CatalogError("FACT_OLDER_THAN_CURRENT", "A newer check of this document is already published")
    return same, _current(db, place_id, fact_key, language, earlier)


# --- proposals -----------------------------------------------------------------------------------------
def _curatable_place(db: Session, place_id: str) -> Place:
    place = db.get(Place, place_id)
    if place is None:
        raise CatalogError("PLACE_NOT_FOUND", "Unknown place")
    if place.status in ("merged", "retired"):
        raise CatalogError("PLACE_NOT_CURATABLE", f"Place is {place.status}; curate its replacement instead")
    return place


def evidence_check(db: Session, source_id: str | None, evidence: str | None, now: datetime) -> str:
    """When a snapshot is held, the quote must appear in its visible text verbatim (whitespace-insensitive).
    A match proves the quote exists on the page, not that it supports the value: a human still reviews."""
    if evidence is None:
        return "no_evidence"
    if len("".join(evidence.split())) < MIN_EVIDENCE_CHARS:
        raise CatalogError("EVIDENCE_TOO_SHORT", f"Quote at least {MIN_EVIDENCE_CHARS} characters from the source")
    snap = live_snapshot(db, source_id, now)
    if snap is None:
        return "no_snapshot"
    if _squash(evidence) not in _squash(_visible_text(snap)):
        raise CatalogError("EVIDENCE_NOT_IN_SNAPSHOT", "The quoted evidence does not appear in the source snapshot")
    return "matched_snapshot"


def find_changes(
    db: Session,
    *,
    place_id: str,
    fact_key: str,
    language: str,
    source_id: str,
    value: Any,
    checked_at: datetime,
    now: datetime,
) -> list[dict[str, Any]]:
    """Every published value this proposal disagrees with, each needing explicit acknowledgement:
    - `conflict`: a current, fresh, known fact from another document (both stay published -> 'conflicting');
    - `supersedes_different_value`: a current fact from this document that approval would replace."""
    same, earlier = _superseded(db, place_id, fact_key, language, source_id, checked_at)
    replaced = {f.id for f in same + earlier}
    out = []
    for f in same + earlier:
        if f.value_status == "known" and _canonical(f.value) != _canonical(value):
            out.append({"kind": "supersedes_different_value", "fact_id": f.id, "source_id": f.source_id,
                        "value": f.value, "version": f.version,
                        "checked_at": aware(f.checked_at).isoformat()})  # fmt: skip
    if value is None:
        return out
    for f in db.scalars(
        select(PlaceFact).where(
            PlaceFact.place_id == place_id,
            PlaceFact.fact_key == fact_key,
            PlaceFact.language == language,
            PlaceFact.is_current.is_(True),
        )
    ):
        if f.id in replaced or f.value_status != "known" or freshness(f, now) == "stale":
            continue
        if _canonical(f.value) != _canonical(value):
            out.append({"kind": "conflict", "fact_id": f.id, "source_id": f.source_id, "value": f.value,
                        "version": f.version,
                        "checked_at": aware(f.checked_at).isoformat()})  # fmt: skip
    return out


def _effective_expiry(
    db: Session, source_id: str, fact_key: str, checked_at: datetime, expires_at: datetime | None
) -> datetime:
    """The earliest of: the requested expiry, the curation policy TTL and the provider's *current* licence cap."""
    policy = checked_at + max_ttl(fact_key)
    capped = licensed_expiry(db, source_id, checked_at, policy if expires_at is None else min(utc(expires_at), policy))
    assert capped is not None  # policy is never None
    return capped


def propose_fact(
    db: Session,
    *,
    user: str,
    now: datetime,
    auth_mode: str,
    place_id: str,
    fact_key: str,
    language: str,
    value: Any,
    claim_status: str,
    source_id: str | None,
    evidence: str | None,
    curator_note: str | None,
    expires_at: datetime | None,
    confidence: float,
) -> FactProposal:
    _curatable_place(db, place_id)
    language = language.lower()
    if fact_key in FORBIDDEN_FACT_KEYS:
        raise CatalogError("FACT_KEY_FORBIDDEN", f"'{fact_key}' is live provider data and is never stored")
    if source_id is None:
        # Without a document there is nothing to have checked: only "unknown" may be recorded unsourced.
        if value is not None or claim_status != "unverified" or evidence is not None:
            raise CatalogError("FACT_SOURCE_REQUIRED", "A known value or a sourced claim must cite a registered source")
        checked_at, effective = now, None
    else:
        if claim_status == "verified" and not evidence:
            raise CatalogError("FACT_EVIDENCE_REQUIRED", "A verified claim needs verbatim evidence from the source")
        src = db.get(Source, source_id)
        if src is None:
            raise CatalogError("SOURCE_UNKNOWN", "Catalog data must reference a registered source")
        # A fact is as current as the retrieval it was read from; re-checking means registering a new retrieval.
        checked_at = aware(src.retrieved_at)
        if expires_at is not None and utc(expires_at) <= checked_at:
            raise CatalogError("FACT_EXPIRY_ORDER", "expires_at must be after the source was retrieved")
        effective = _effective_expiry(db, source_id, fact_key, checked_at, expires_at)
        if effective <= now:
            raise CatalogError("FACT_ALREADY_STALE", "This fact would be stale on publication; use a newer retrieval")
    changes = (
        []
        if source_id is None
        else find_changes(db, place_id=place_id, fact_key=fact_key, language=language, source_id=source_id,
                          value=value, checked_at=checked_at, now=now)
    )  # fmt: skip
    dup = db.scalars(
        select(FactProposal.id).where(
            FactProposal.place_id == place_id,
            FactProposal.fact_key == fact_key,
            FactProposal.language == language,
            FactProposal.status == "pending",
            FactProposal.source_id.is_(None) if source_id is None else FactProposal.source_id == source_id,
        )
    ).first()
    if dup is not None:
        raise CatalogError("PROPOSAL_DUPLICATE", "A pending proposal already covers this fact and source", existing=dup)
    proposal = FactProposal(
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
        expires_at=effective,
        confidence=confidence,
        evidence_check=evidence_check(db, source_id, evidence, now),
        conflicts=changes,
        status="pending",
        proposed_by=user,
        auth_mode=auth_mode,
        proposed_at=now,
    )
    db.add(proposal)
    db.flush()
    return proposal


def _pending(db: Session, proposal_id: str) -> FactProposal:
    p = db.scalars(select(FactProposal).where(FactProposal.id == proposal_id).with_for_update()).first()
    if p is None:
        raise CatalogError("PROPOSAL_NOT_FOUND", "Unknown proposal")
    if p.status != "pending":
        raise CatalogError("PROPOSAL_ALREADY_DECIDED", f"Proposal is already {p.status}")
    return p


def _four_eyes(db: Session, p: FactProposal, user: str) -> None:
    src = db.get(Source, p.source_id) if p.source_id else None
    if user == p.proposed_by or (src is not None and user == src.registered_by):
        raise CatalogError(
            "SELF_APPROVAL_FORBIDDEN",
            "A curation admin who neither proposed the fact nor registered its source must decide this proposal",
        )


def approve(
    db: Session,
    *,
    user: str,
    now: datetime,
    auth_mode: str,
    proposal_id: str,
    acknowledged_fact_ids: list[str],
    note: str | None,
) -> tuple[FactProposal, PlaceFact]:
    """Explicit human approval. Every check is re-run against the catalog and the licences as they are now."""
    p = _pending(db, proposal_id)
    _four_eyes(db, p, user)
    _curatable_place(db, p.place_id)
    checked_at = aware(p.checked_at)
    expires_at: datetime | None = None
    if p.source_id is not None:
        provider_src = db.get(Source, p.source_id)
        provider = db.get(DataProvider, provider_src.provider_id) if provider_src else None
        if provider is None or not provider.storage_allowed:
            raise CatalogError("LICENSE_FORBIDS_STORAGE", "This source's licence no longer allows storing facts")
        expires_at = _effective_expiry(
            db, p.source_id, p.fact_key, checked_at, aware(p.expires_at) if p.expires_at else None
        )
        if expires_at <= checked_at:
            raise CatalogError("FACT_EXPIRY_ORDER", "The licence no longer allows keeping this fact at all")
        if expires_at <= now:
            raise CatalogError(
                "PROPOSAL_STALE", "The proposal would be stale on publication; propose a newer retrieval"
            )
    evidence_check(db, p.source_id, p.evidence, now)
    changes = (
        []
        if p.source_id is None
        else find_changes(db, place_id=p.place_id, fact_key=p.fact_key, language=p.language, source_id=p.source_id,
                          value=p.value, checked_at=checked_at, now=now)
    )  # fmt: skip
    if {c["fact_id"] for c in changes} != set(acknowledged_fact_ids):
        raise CatalogError(
            "ACKNOWLEDGEMENT_REQUIRED",
            "Acknowledge exactly the published values this approval disagrees with (acknowledged_fact_ids).",
            changes=changes,
        )
    same, earlier = (
        ([], [])
        if p.source_id is None
        else _superseded(db, p.place_id, p.fact_key, p.language, p.source_id, checked_at)
    )
    fact = add_fact(
        db,
        p.place_id,
        p.fact_key,
        value=p.value,
        claim_status=p.claim_status,
        checked_at=checked_at,
        confidence=p.confidence,
        source_id=p.source_id,
        expires_at=expires_at,
        evidence=p.evidence,
        curator_note=p.curator_note,
        language=p.language,
        also_supersedes=earlier,
    )
    p.status, p.decided_by, p.decided_at, p.decision_note = "approved", user, now, note
    p.conflicts, p.conflicts_acknowledged, p.published_fact_id = changes, bool(changes), fact.id
    p.expires_at = expires_at
    if auth_mode != p.auth_mode:
        p.auth_mode = "mixed"
    db.flush()
    return p, fact


def reject(db: Session, *, user: str, now: datetime, proposal_id: str, note: str) -> FactProposal:
    p = _pending(db, proposal_id)
    _four_eyes(db, p, user)
    p.status, p.decided_by, p.decided_at, p.decision_note = "rejected", user, now, note
    db.flush()
    return p


def proposal_view(p: FactProposal) -> dict[str, Any]:
    return {
        "id": p.id, "place_id": p.place_id, "key": p.fact_key, "language": p.language, "value": p.value,
        "value_status": p.value_status, "claim_status": p.claim_status, "evidence": p.evidence,
        "curator_note": p.curator_note, "source_id": p.source_id, "checked_at": aware(p.checked_at).isoformat(),
        "expires_at": aware(p.expires_at).isoformat() if p.expires_at else None, "confidence": p.confidence,
        "evidence_check": p.evidence_check, "conflicts": p.conflicts, "status": p.status,
        "proposed_by": p.proposed_by, "proposed_at": aware(p.proposed_at).isoformat(),
        "decided_by": p.decided_by, "decided_at": aware(p.decided_at).isoformat() if p.decided_at else None,
        "decision_note": p.decision_note, "conflicts_acknowledged": p.conflicts_acknowledged,
        "requires_acknowledgement": [c["fact_id"] for c in p.conflicts], "auth_mode": p.auth_mode,
        "published_fact_id": p.published_fact_id, "published": p.status == "approved",
    }  # fmt: skip


# --- read models -----------------------------------------------------------------------------------------
def _fact_row(f: PlaceFact, names: dict[str, str], now: datetime) -> dict[str, Any]:
    return {
        "fact_id": f.id, "place_id": f.place_id, "place_name": names.get(f.place_id), "key": f.fact_key,
        "language": f.language, "claim_status": f.claim_status, "source_id": f.source_id, "version": f.version,
        "checked_at": aware(f.checked_at).isoformat(),
        "expires_at": aware(f.expires_at).isoformat() if f.expires_at else None,
        "freshness": freshness(f, now),
    }  # fmt: skip


def review_queue(db: Session, now: datetime, window: timedelta = SOON_STALE) -> dict[str, Any]:
    """Everything a curation admin must act on. Shared catalog data only: private (per-user) place
    candidates and reservations are deliberately excluded."""
    names = {p.id: p.canonical_name for p in db.scalars(select(Place))}
    current = list(db.scalars(select(PlaceFact).where(PlaceFact.is_current.is_(True))))
    stale = [f for f in current if f.expires_at is not None and aware(f.expires_at) <= now]
    expiring = [f for f in current if f.expires_at is not None and now < aware(f.expires_at) <= now + window]
    groups: dict[tuple[str, str, str], list[PlaceFact]] = {}
    for f in current:
        if f.value_status == "known" and freshness(f, now) != "stale":
            groups.setdefault((f.place_id, f.fact_key, f.language), []).append(f)
    conflicts = [
        {"place_id": k[0], "place_name": names.get(k[0]), "key": k[1], "language": k[2],
         "facts": [_fact_row(f, names, now) | {"value": f.value} for f in fs]}
        for k, fs in sorted(groups.items()) if len({_canonical(f.value) for f in fs}) > 1
    ]  # fmt: skip
    pending = db.scalars(
        select(FactProposal).where(FactProposal.status == "pending").order_by(FactProposal.proposed_at)
    )
    rels = db.scalars(select(PlaceRelationship).where(PlaceRelationship.claim_status != "verified"))
    by_expiry = sorted(stale + expiring, key=lambda f: (aware(f.expires_at) if f.expires_at else now, f.id))
    return {
        "generated_at": now.isoformat(),
        "window_days": window.days,
        "pending_proposals": [proposal_view(p) for p in pending],
        "stale_facts": [_fact_row(f, names, now) for f in by_expiry if f in stale],
        "expiring_facts": [_fact_row(f, names, now) for f in by_expiry if f in expiring],
        "conflicts": conflicts,
        "unverified_relationships": [
            {
                "id": r.id,
                "subject": names.get(r.subject_id),
                "relation": r.relation,
                "object": names.get(r.object_id),
                "claim_status": r.claim_status,
            }
            for r in rels
        ],  # fmt: skip
        "candidate_places": [
            {"id": p.id, "name": p.canonical_name, "type": p.place_type}
            for p in db.scalars(select(Place).where(Place.status == "candidate").order_by(Place.canonical_name))
        ],
        "excluded": ["private place candidates and reservations (user data)"],
    }


def fact_history(db: Session, place_id: str, fact_key: str, language: str, now: datetime) -> dict[str, Any]:
    if db.get(Place, place_id) is None:
        raise CatalogError("PLACE_NOT_FOUND", "Unknown place")
    versions = db.scalars(
        select(PlaceFact)
        .where(PlaceFact.place_id == place_id, PlaceFact.fact_key == fact_key, PlaceFact.language == language)
        .order_by(PlaceFact.version)
    ).all()
    superseded_by = {f.supersedes_id: f.id for f in versions if f.supersedes_id}
    proposals = db.scalars(
        select(FactProposal)
        .where(FactProposal.place_id == place_id, FactProposal.fact_key == fact_key, FactProposal.language == language)
        .order_by(FactProposal.proposed_at)
    ).all()
    return {
        "place_id": place_id,
        "key": fact_key,
        "language": language,
        "versions": [
            {
                "id": f.id,
                "version": f.version,
                "value": f.value,
                "value_status": f.value_status,
                "claim_status": f.claim_status,
                "evidence": f.evidence,
                "source_id": f.source_id,
                "checked_at": aware(f.checked_at).isoformat(),
                "expires_at": aware(f.expires_at).isoformat() if f.expires_at else None,
                "freshness": freshness(f, now),
                "is_current": f.is_current,
                "supersedes_id": f.supersedes_id,
                "superseded_by_id": superseded_by.get(f.id),
                "created_at": aware(f.created_at).isoformat(),
            }
            for f in versions
        ],  # fmt: skip
        "proposals": [proposal_view(p) for p in proposals],
    }
