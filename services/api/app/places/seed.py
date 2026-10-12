"""Idempotent loader for curated catalog fixtures (fixtures/places/*.json). Seeds are keyed by slug;
an already-seeded slug is skipped, never overwritten, so curated edits and newer fact versions survive."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import REPO_ROOT
from .models import Accommodation, DataProvider, Place, PlaceFact, PlaceRelationship, Source
from .service import add_alias, add_external_id, add_fact, add_relationship, create_place

PILOT_CATALOG = REPO_ROOT / "fixtures" / "places" / "pilot_catalog.v1.json"
RELATIONSHIP_TTL = timedelta(days=30)


def load_fixture(db: Session, path: Path = PILOT_CATALOG) -> dict[str, int]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    retrieved_at = datetime.fromisoformat(data["retrieved_at"].replace("Z", "+00:00"))
    counts = {"providers": 0, "sources": 0, "places": 0, "relationships": 0, "facts": 0}

    for p in data["providers"]:
        if db.get(DataProvider, p["id"]) is None:
            db.add(DataProvider(**p))
            counts["providers"] += 1
    db.flush()

    sources: dict[str, str] = {}
    for s in data["sources"]:
        existing = db.scalars(select(Source).where(Source.url == s["url"], Source.retrieved_at == retrieved_at)).first()
        if existing is None:
            existing = Source(
                provider_id=s["provider"],
                source_type=s["source_type"],
                url=s["url"],
                title=s["title"],
                publisher=s.get("publisher"),
                retrieved_at=retrieved_at,
                notes=s.get("notes"),
            )
            db.add(existing)
            db.flush()
            counts["sources"] += 1
        sources[s["key"]] = existing.id

    ids: dict[str, str] = {}
    new_slugs: set[str] = set()
    for p in data["places"]:
        place = db.scalars(select(Place).where(Place.slug == p["slug"])).first()
        if place is None:
            place = create_place(
                db,
                name=p["name"],
                place_type=p["type"],
                created_from="seed",
                status=p["status"],
                slug=p["slug"],
                country_code=p.get("country_code"),
            )
            new_slugs.add(p["slug"])
            counts["places"] += 1
            for alias in p.get("aliases", []):
                text, alias_type = alias[0], alias[1]
                language = alias[2] if len(alias) > 2 else None
                source_key = alias[3] if len(alias) > 3 else None
                add_alias(
                    db,
                    place.id,
                    text,
                    alias_type,
                    language=language,
                    source_id=sources[source_key] if source_key else None,
                )
            for ext in p.get("external_ids", []):
                add_external_id(
                    db,
                    place.id,
                    ext[0],
                    ext[1],
                    source_id=sources[ext[2]] if len(ext) > 2 else None,
                    evidence=ext[3] if len(ext) > 3 else None,
                )
            if acc := p.get("accommodation"):
                db.add(
                    Accommodation(
                        place_id=place.id,
                        property_type=acc["property_type"],
                        brand=acc.get("brand"),
                        street=acc.get("street"),
                        locality=acc.get("locality"),
                        region_code=acc.get("region_code"),
                        postal_code=acc.get("postal_code"),
                        country_code=p.get("country_code"),
                        official_website=acc.get("official_website"),
                        verification_status="unverified",
                        source_id=sources.get(acc.get("source", "")),
                        checked_at=retrieved_at,
                    )
                )
        ids[p["slug"]] = place.id
    db.flush()

    for r in data["relationships"]:
        if r["s"] not in new_slugs:
            continue
        sourced = r.get("source")
        add_relationship(
            db, ids[r["s"]], r["r"], ids[r["o"]], claim_status=r["claim"],
            source_id=sources[sourced] if sourced else None, evidence=r.get("evidence"), curator_note=r.get("note"),
            confidence=r.get("confidence", 0.0), checked_at=retrieved_at if sourced else None,
            expires_at=retrieved_at + RELATIONSHIP_TTL if sourced else None,
        )  # fmt: skip
        counts["relationships"] += 1

    for f in data["facts"]:
        if f["place"] not in new_slugs:
            continue
        ttl = f.get("ttl_days")
        add_fact(
            db,
            ids[f["place"]],
            f["key"],
            value=f["value"],
            claim_status=f["claim"],
            source_id=sources[f["source"]] if f.get("source") else None,
            checked_at=retrieved_at,
            expires_at=retrieved_at + timedelta(days=ttl) if ttl else None,
            confidence=f["confidence"],
            evidence=f.get("evidence"),
            curator_note=f.get("note"),
        )
        counts["facts"] += 1

    # A place is 'verified' only when a verified relationship (as subject) or a verified fact supports it.
    supported = set(
        db.scalars(select(PlaceRelationship.subject_id).where(PlaceRelationship.claim_status == "verified"))
    )
    supported |= set(db.scalars(select(PlaceFact.place_id).where(PlaceFact.claim_status == "verified")))
    for slug in new_slugs:
        place = db.get(Place, ids[slug])
        if place is not None and place.id in supported and place.status == "active":
            place.verification_status = "verified"
    db.commit()
    return counts
