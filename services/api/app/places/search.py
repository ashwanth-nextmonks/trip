"""Customer place search (CR-005, T-CR005-S1 minimal). PostgreSQL-backed candidate prefilter, then the existing
deterministic `rank()`; no search engine, no graph database, no extension required.

- Prefilter: `place_name_grams` holds pg_trgm-style trigrams of every normalized canonical name and alias in a
  plain btree-indexed table, so the same SQL runs on PostgreSQL (with or without pg_trgm) and SQLite. It returns a
  bounded candidate set; scoring, ambiguity and the "never auto-link" rule stay in `matching.rank`.
- Results carry confidence, verification status, the containing areas, accommodation locality and the sources
  behind each record's identity. Nothing is ever selected: hotels and airports always need explicit confirmation.
- PostGIS and pg_trgm are probed, never assumed. No spatial filter is offered while no place has sourced
  coordinates.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from ..models import utcnow
from .matching import CatalogEntry, MatchResult, normalize_name, rank
from .models import (
    ACCOMMODATION_PLACE_TYPES,
    Accommodation,
    DataProvider,
    Place,
    PlaceAlias,
    PlaceExternalId,
    PlaceNameGram,
    PlaceRelationship,
    Source,
)
from .search_index import grams
from .service import CONTAINMENT, aware

PREFILTER_LIMIT = 200
CONFIRM_TYPES = frozenset({*ACCOMMODATION_PLACE_TYPES, "airport"})


# --- capabilities -------------------------------------------------------------------------------------------
def capabilities(db: Session) -> dict[str, Any]:
    """What the database can actually do, verified by running it; never assumed from the target stack."""
    dialect = db.get_bind().dialect.name
    out: dict[str, Any] = {"dialect": dialect, "pg_trgm": "not_applicable", "postgis": "not_applicable"}
    if dialect == "postgresql":
        installed = set(db.scalars(text("SELECT extname FROM pg_extension")))
        available = set(db.scalars(text("SELECT name FROM pg_available_extensions")))
        for ext in ("pg_trgm", "postgis"):
            out[ext] = "installed" if ext in installed else "available_not_installed" if ext in available else "absent"
        if out["postgis"] == "installed":
            try:
                with db.begin_nested():
                    ok = db.scalar(text("SELECT ST_AsText(ST_SetSRID(ST_MakePoint(-112.0, 36.9), 4326))"))
                out["postgis"] = "verified" if ok == "POINT(-112 36.9)" else "installed_unverified"
            except Exception:  # noqa: BLE001 - a broken extension is reported, not relied on
                out["postgis"] = "installed_broken"
    sourced = db.scalar(select(func.count()).select_from(Place).where(Place.lat.is_not(None))) or 0
    out["places_with_sourced_coordinates"] = sourced
    out["spatial_search"] = "unavailable"  # no sourced coordinates yet; never estimated
    out["prefilter"] = "sql_trigram_table"
    return out


# --- search -------------------------------------------------------------------------------------------------
def prefilter(
    db: Session,
    query: str,
    *,
    include_candidates: bool,
    types: set[str] | None = None,
    limit: int = PREFILTER_LIMIT,
) -> tuple[list[str], bool]:
    """Bounded candidate set for `rank()`, plus whether the bound cut anything off.

    - Exact canonical-name and alias matches are always included, without a limit: the second hotel with the
      same name must never be dropped, or "ambiguous" would turn into "one clear match".
    - Fuzzy candidates are ordered by trigram Jaccard similarity (hits / union), so long names that merely contain
      the query's trigrams do not tie with close ones.
    - A typed search gets its own bounded pass over just those types.
    """
    nq = normalize_name(query)
    q = grams(nq)
    if not q:
        return [], False
    statuses = ("active", "candidate") if include_candidates else ("active",)
    exact = set(db.scalars(select(Place.id).where(Place.normalized_name == nq, Place.status.in_(statuses)))) | set(
        db.scalars(
            select(PlaceAlias.place_id)
            .join(Place, Place.id == PlaceAlias.place_id)
            .where(PlaceAlias.normalized_alias == nq, Place.status.in_(statuses))
        )
    )
    hits_q = (
        select(PlaceNameGram.place_id.label("pid"), func.count().label("hits"))
        .where(PlaceNameGram.gram.in_(sorted(q)))
        .group_by(PlaceNameGram.place_id)
        .subquery()
    )
    totals_q = (
        select(PlaceNameGram.place_id.label("pid"), func.count().label("n"))
        .where(PlaceNameGram.place_id.in_(select(hits_q.c.pid)))
        .group_by(PlaceNameGram.place_id)
        .subquery()
    )
    jaccard = hits_q.c.hits * 1.0 / (len(q) + totals_q.c.n - hits_q.c.hits)

    def ranked(type_filter: set[str] | None) -> list[str]:
        stmt = (
            select(hits_q.c.pid)
            .join(totals_q, totals_q.c.pid == hits_q.c.pid)
            .join(Place, Place.id == hits_q.c.pid)
            .where(Place.status.in_(statuses))
            .order_by(jaccard.desc(), hits_q.c.pid)
            .limit(limit + 1)
        )
        if type_filter:
            stmt = stmt.where(Place.place_type.in_(sorted(type_filter)))
        return list(db.scalars(stmt))

    general = ranked(None)
    typed = ranked(types) if types else []
    truncated = len(general) > limit or len(typed) > limit
    ids = list(dict.fromkeys([*sorted(exact), *general[:limit], *typed[:limit]]))
    return ids, truncated


def containment(db: Session, place_ids: set[str], now: datetime, *, verified_only: bool) -> dict[str, dict[str, int]]:
    """Ancestors (with distance) of just these places, walked level by level in SQL. `verified_only` follows only
    verified, unexpired relationships; otherwise everything but disputed claims (the same rule as ancestors_map)."""
    cond: list[ColumnElement[bool]] = [PlaceRelationship.relation.in_(CONTAINMENT)]
    if verified_only:
        cond += [PlaceRelationship.claim_status == "verified", PlaceRelationship.expires_at > now]
    else:
        cond.append(PlaceRelationship.claim_status != "disputed")
    parents: dict[str, set[str]] = defaultdict(set)
    frontier, seen = set(place_ids), set(place_ids)
    while frontier:
        rows = db.execute(
            select(PlaceRelationship.subject_id, PlaceRelationship.object_id).where(
                *cond, PlaceRelationship.subject_id.in_(sorted(frontier))
            )
        ).all()
        frontier = set()
        for subj, obj in rows:
            parents[subj].add(obj)
            if obj not in seen:
                seen.add(obj)
                frontier.add(obj)
    out: dict[str, dict[str, int]] = {}
    for pid in place_ids:
        depth: dict[str, int] = {}
        level, d = set(parents.get(pid, ())), 1
        while level:
            nxt: set[str] = set()
            for a in level:
                if a != pid and a not in depth:
                    depth[a] = d
                    nxt |= parents.get(a, set())
            level, d = nxt, d + 1
        out[pid] = depth
    return out


def load_entries(db: Session, place_ids: list[str], anc: dict[str, dict[str, int]]) -> list[CatalogEntry]:
    if not place_ids:
        return []
    aliases: dict[str, list[str]] = defaultdict(list)
    for a in db.scalars(select(PlaceAlias).where(PlaceAlias.place_id.in_(place_ids))):
        aliases[a.place_id].append(a.normalized_alias)
    return [
        CatalogEntry(
            place_id=p.id,
            canonical_name=p.canonical_name,
            place_type=p.place_type,
            status=p.status,
            names=tuple({p.normalized_name, *aliases[p.id]}),
            ancestors=frozenset(anc.get(p.id, {})),
        )
        for p in db.scalars(select(Place).where(Place.id.in_(place_ids)))
    ]


def search(
    db: Session,
    query: str,
    *,
    types: set[str] | None = None,
    within: str | None = None,
    include_candidates: bool = False,
    limit: int = 10,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or utcnow()
    ids, truncated = prefilter(db, query, include_candidates=include_candidates, types=types)
    anc = containment(db, set(ids), now, verified_only=False)
    m = rank(
        query,
        load_entries(db, ids, anc),
        within=within,
        allowed_types=types,
        include_candidates=include_candidates,
        limit=limit,
    )
    return result_json(db, m, anc, now, within=within, candidates_considered=len(ids), truncated=truncated)


def _confidence(score: float) -> str:
    """Name-match strength only. It says nothing about whether this is the place the traveller means."""
    return "high" if score >= 0.95 else "medium" if score >= 0.8 else "low"


def _sources_for(db: Session, place_ids: set[str], now: datetime) -> dict[str, list[dict[str, Any]]]:
    """The documents behind each record's identity (aliases, provider ids, verified current containment, property
    record). Unverified, disputed or expired relationships are not cited as location evidence."""
    refs: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for pid, sid in db.execute(
        select(PlaceAlias.place_id, PlaceAlias.source_id).where(PlaceAlias.place_id.in_(place_ids))
    ):
        if sid:
            refs[pid].add((sid, "name"))
    for pid, sid in db.execute(
        select(PlaceExternalId.place_id, PlaceExternalId.source_id).where(PlaceExternalId.place_id.in_(place_ids))
    ):
        if sid:
            refs[pid].add((sid, "identifier"))
    for pid, sid in db.execute(
        select(PlaceRelationship.subject_id, PlaceRelationship.source_id).where(
            PlaceRelationship.subject_id.in_(place_ids),
            PlaceRelationship.relation.in_(CONTAINMENT),
            PlaceRelationship.claim_status == "verified",
            PlaceRelationship.expires_at > now,
        )
    ):
        if sid:
            refs[pid].add((sid, "location"))
    for pid, sid in db.execute(
        select(Accommodation.place_id, Accommodation.source_id).where(Accommodation.place_id.in_(place_ids))
    ):
        if sid:
            refs[pid].add((sid, "property"))
    sids = {s for r in refs.values() for s, _ in r}
    sources = {s.id: s for s in db.scalars(select(Source).where(Source.id.in_(sids)))} if sids else {}
    pids = {s.provider_id for s in sources.values()}
    providers = {p.id: p for p in db.scalars(select(DataProvider).where(DataProvider.id.in_(pids)))} if pids else {}
    out: dict[str, list[dict[str, Any]]] = {}
    for pid, pairs in refs.items():
        by_source: dict[str, list[str]] = defaultdict(list)
        for sid, what in sorted(pairs):
            by_source[sid].append(what)
        rows = []
        for sid, supports in by_source.items():
            s = sources.get(sid)
            if s is None:
                continue
            prov = providers.get(s.provider_id)
            rows.append({
                "url": s.url, "title": s.title, "publisher": s.publisher,
                "retrieved_at": aware(s.retrieved_at).isoformat(), "content_sha256": s.content_sha256,
                "supports": supports,
                "attribution": prov.attribution_text if prov and prov.attribution_required else None,
                "redistribution_allowed": bool(prov and prov.redistribution_allowed),
            })  # fmt: skip
        out[pid] = sorted(rows, key=lambda r: (r["url"] or "", r["retrieved_at"]))
    return out


AIRPORT_WORDS = frozenset({"airport", "airfield", "aerodrome"})


def result_json(
    db: Session,
    m: MatchResult,
    anc: dict[str, dict[str, int]],
    now: datetime,
    *,
    within: str | None,
    candidates_considered: int,
    truncated: bool,
) -> dict[str, Any]:
    ids = {s.place_id for s in m.suggestions}
    places = {p.id: p for p in db.scalars(select(Place).where(Place.id.in_(ids)))} if ids else {}
    area_ids = {a for pid in ids for a in anc.get(pid, {})}
    names = (
        {p.id: (p.canonical_name, p.place_type) for p in db.scalars(select(Place).where(Place.id.in_(area_ids)))}
        if area_ids
        else {}
    )
    verified = containment(db, ids, now, verified_only=True) if ids else {}
    accs = (
        {a.place_id: a for a in db.scalars(select(Accommodation).where(Accommodation.place_id.in_(ids)))} if ids else {}
    )
    sources = _sources_for(db, ids, now) if ids else {}
    suggestions = []
    for s in m.suggestions:
        p = places[s.place_id]
        depth = anc.get(s.place_id, {})
        area = sorted(depth, key=lambda a: (depth[a], names[a][0]))  # nearest area first
        acc = accs.get(s.place_id)
        suggestions.append({
            # unchanged fields (existing clients)
            "place_id": s.place_id, "canonical_name": s.canonical_name, "place_type": s.place_type,
            "record_status": s.record_status, "score": s.score, "reasons": s.reasons,
            # additions
            "confidence": _confidence(s.score), "confidence_basis": "name_match_only",
            "verification_status": p.verification_status,
            "within": [
                {"place_id": a, "name": names[a][0], "type": names[a][1],
                 "verified": a in verified.get(s.place_id, {})}
                for a in area
            ],
            "accommodation": None if acc is None else {
                "brand": acc.brand, "street": acc.street, "locality": acc.locality, "region_code": acc.region_code,
                "verification_status": acc.verification_status,
            },
            "sources": sources.get(s.place_id, []),
            "requires_confirmation": True,
        })  # fmt: skip

    confirm = [x for x in suggestions if x["place_type"] in CONFIRM_TYPES]
    confirm_types = {x["place_type"] for x in confirm}
    wants_airport = bool(AIRPORT_WORDS & set(m.normalized_query.split()))
    reasons: list[str] = []
    if m.outcome == "ambiguous":
        reasons.append(m.reason)
    if truncated and suggestions:
        reasons.append(
            f"Only the closest {PREFILTER_LIMIT} catalog names were compared; other places may share this name."
        )
    if wants_airport and "airport" not in {x["place_type"] for x in suggestions}:
        reasons.append("No airport in the catalog matches this name; these results are other kinds of places.")
    if confirm:
        # A single exact hotel/airport is released from disambiguation only when it is *verifiably* (verified,
        # unexpired containment) inside the requested area. An unverified or wrong area never clears it.
        in_area = (
            within is not None and len(confirm) == 1 and m.outcome == "exact" and not truncated
            and within in verified.get(str(confirm[0]["place_id"]), {})
        )  # fmt: skip
        if not in_area:
            if within is not None and not any(within in verified.get(str(x["place_id"]), {}) for x in confirm):
                reasons.append("None of these is verified to be inside the requested area.")
            if "airport" in confirm_types and m.outcome != "exact":
                reasons.append("Airport names vary. Confirm the airport code before choosing.")
            reasons.append(
                "Hotel and airport names are shared by many places. Check the locality, address or airport code "
                "before choosing one."
            )
    check = (["locality", "street"] if confirm_types & set(ACCOMMODATION_PLACE_TYPES) else []) + (
        ["airport code", "locality"] if "airport" in confirm_types or wants_airport else []
    )
    return {
        "query": m.query,
        "outcome": m.outcome,
        "reason": m.reason,
        "auto_link": False,
        "selected_place_id": None,  # never chosen by the server
        "selection_required": bool(suggestions),
        "disambiguation": {
            "required": bool(reasons) and bool(suggestions),
            "reasons": list(dict.fromkeys(reasons)),
            "check": list(dict.fromkeys(check)),
        },
        "suggestions": suggestions,
        "index": {
            "strategy": "sql_trigram_prefilter",
            "candidates_considered": candidates_considered,
            "limit": PREFILTER_LIMIT,
            "truncated": truncated,
        },
    }
