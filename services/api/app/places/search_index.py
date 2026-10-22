"""Maintenance of the `place_name_grams` search prefilter. Called from every write path that changes a place's
names (service.create_place, service.add_alias) and by migration 0005's backfill."""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import Place, PlaceAlias, PlaceNameGram


def grams(norm: str) -> set[str]:
    """pg_trgm-compatible trigrams: each word padded with two leading spaces and one trailing space."""
    out: set[str] = set()
    for word in norm.split():
        padded = f"  {word} "
        out |= {padded[i : i + 3] for i in range(len(padded) - 2)}
    return out


def index_place(db: Session, place_id: str) -> None:
    db.execute(delete(PlaceNameGram).where(PlaceNameGram.place_id == place_id))
    place = db.get(Place, place_id)
    if place is None:
        return
    aliases = db.scalars(select(PlaceAlias.normalized_alias).where(PlaceAlias.place_id == place_id))
    names = {place.normalized_name, *aliases}
    db.add_all(PlaceNameGram(place_id=place_id, gram=g) for g in sorted(set().union(*(grams(n) for n in names))))
    db.flush()


def reindex_all(db: Session) -> int:
    db.execute(delete(PlaceNameGram))
    ids = list(db.scalars(select(Place.id)))
    for pid in ids:
        index_place(db, pid)
    return len(ids)
