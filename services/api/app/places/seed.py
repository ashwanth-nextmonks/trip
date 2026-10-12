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
from .models import Accommodation, DataProvider, Place, PlaceRelationship, Source
from .service import add_alias, add_external_id, add_fact, add_relationship, create_place

PILOT_CATALOG = REPO_ROOT / "fixtures" / "places" / "pilot_catalog.v1.json"
FACT_TTL = timedelta(days=30)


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
                add_external_id(db, place.id, ext[0], ext[1], source_id=sources[ext[2]] if len(ext) > 2 else None)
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

    for subj, rel, obj, claim, src, evidence in data["relationships"]:
        if subj not in new_slugs:
            continue
        exists = db.scalars(
            select(PlaceRelationship).where(
                PlaceRelationship.subject_id == ids[subj],
                PlaceRelationship.relation == rel,
                PlaceRelationship.object_id == ids[obj],
            )
        ).first()
        if exists is None:
            add_relationship(
                db,
                ids[subj],
                rel,
                ids[obj],
                claim_status=claim,
                source_id=sources[src] if src else None,
                evidence=evidence,
            )
            counts["relationships"] += 1

    for f in data["facts"]:
        if f["place"] not in new_slugs:
            continue
        add_fact(
            db,
            ids[f["place"]],
            f["key"],
            value=f["value"],
            claim_status=f["claim"],
            source_id=sources[f["source"]] if f.get("source") else None,
            checked_at=retrieved_at,
            expires_at=retrieved_at + FACT_TTL if f["claim"] == "verified" else None,
            confidence=f["confidence"],
            evidence=f.get("evidence"),
        )
        counts["facts"] += 1

    # Places are marked verified only when at least one verified relationship or fact supports them.
    supported = {
        r.subject_id for r in db.scalars(select(PlaceRelationship).where(PlaceRelationship.claim_status == "verified"))
    }
    for slug in new_slugs:
        place = db.get(Place, ids[slug])
        if place is not None and place.id in supported and place.status == "active":
            place.verification_status = "verified"
    db.commit()
    return counts
