"""/v1 endpoints for CR-005 (place catalog, itinerary place suggestions, private reservation matching)
and the minimal CR-006 dashboard. The shared catalog is read-only over HTTP in M1; it is written only by
the curated seed loader and curation/enrichment code."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .. import offline_package
from .. import services as svc
from ..api_v1 import DB, IdemKey, ProposalRequest, Routing, UserId, build_proposal, idempotent, iso, trip_json
from ..engine.content import Itinerary
from ..models import IdempotencyRecord, Trip, TripVersion, utcnow
from ..proposers import rule_parser
from . import search as place_search
from . import service as ps
from .curation_api import Curator
from .models import ACCOMMODATION_PLACE_TYPES, Place, PlaceCandidate, ReservationImport, ReservationMatch

router = APIRouter(prefix="/v1")


# --- shared catalog (read-only) -------------------------------------------------------------------
@router.get("/places/search")
def search_places(
    db: DB,
    user: UserId,
    q: Annotated[str, Query(min_length=1, max_length=200)],
    types: Annotated[list[str] | None, Query()] = None,
    within: str | None = None,
    include_candidates: bool = False,
) -> dict[str, Any]:
    """Ranked catalog places, aliases, landmarks and accommodations with confidence and sources. Nothing is ever
    selected: `selected_place_id` is always null and hotels/airports always need explicit disambiguation."""
    return place_search.search(
        db, q, types=set(types) if types else None, within=within, include_candidates=include_candidates, limit=10
    )


@router.get("/places/search/capabilities")
def search_capabilities(db: DB, user: Curator) -> dict[str, Any]:
    """What the database can actually do (extensions probed and exercised, never assumed). Curation roles only:
    the database type and extension inventory are operational details, not traveller data."""
    return place_search.capabilities(db)


@router.get("/places/{place_id}")
def get_place(place_id: str, db: DB, user: UserId) -> dict[str, Any]:
    p = db.get(Place, place_id)
    if p is None:
        raise svc.http(404, "PLACE_NOT_FOUND", "Place not found")
    return ps.place_json(db, p, utcnow(), detail=True)


@router.get("/places/{place_id}/narration")
def place_narration(place_id: str, db: DB, user: UserId) -> list[dict[str, Any]]:
    """Only approved scripts whose cited facts are still current and fresh."""
    if db.get(Place, place_id) is None:
        raise svc.http(404, "PLACE_NOT_FOUND", "Place not found")
    return [
        {"id": s.id, "variant": s.variant, "language": s.language, "text": s.text, "labels": s.labels,
         "cited_fact_ids": s.cited_fact_ids}
        for s in ps.playable_narration(db, place_id, utcnow())
    ]  # fmt: skip


# --- itinerary integration --------------------------------------------------------------------------
@router.get("/trips/{trip_id}/versions/{version_id}/place-suggestions")
def place_suggestions(trip_id: str, version_id: str, db: DB, user: UserId) -> dict[str, Any]:
    """Suggestions only. Linking requires a manual `resolve_place` edit on a draft."""
    trip = svc.get_trip(db, user, trip_id)
    v = svc.get_version(db, trip, version_id)
    return {"version_id": v.id, "stops": ps.suggestions_for_itinerary(db, Itinerary.model_validate(v.content))}


# --- private reservation matching (CR-004 compatible; no booking APIs) ---------------------------------
class ReservationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["lodging"] = "lodging"
    property_name: str = Field(min_length=1, max_length=300)
    street: str | None = Field(default=None, max_length=300)
    locality: str | None = Field(default=None, max_length=120)
    region_code: str | None = Field(default=None, max_length=10)
    provider: str | None = Field(default=None, max_length=64)
    provider_property_id: str | None = Field(default=None, max_length=200)
    check_in_date: date | None = None
    check_out_date: date | None = None
    confirmation_number: str | None = Field(default=None, max_length=64, description="Stored masked only")


def _mask(conf: str | None) -> str | None:
    """Reveal at most the last 4 characters, and only when that is half or less of the number."""
    if not conf:
        return None
    shown = 4 if len(conf) >= 8 else 2 if len(conf) >= 6 else 0
    return "****" + (conf[-shown:] if shown else "")


def reservation_json(r: ReservationImport, matches: list[ReservationMatch], names: dict[str, str]) -> dict[str, Any]:
    return {
        "id": r.id, "kind": r.kind, "property_name": r.property_name, "locality": r.locality,
        "region_code": r.region_code, "check_in_date": r.check_in_date.isoformat() if r.check_in_date else None,
        "check_out_date": r.check_out_date.isoformat() if r.check_out_date else None,
        "confirmation_masked": r.confirmation_masked, "status": r.status, "linked_place_id": r.linked_place_id,
        "candidate_id": r.candidate_id, "created_at": iso(r.created_at),
        "matches": [{"place_id": m.place_id, "name": names.get(m.place_id), "rank": m.rank, "score": m.score,
                     "reasons": m.reasons, "status": m.status} for m in sorted(matches, key=lambda m: m.rank)],
    }  # fmt: skip


def _names(db: DB, ids: set[str]) -> dict[str, str]:
    return {p.id: p.canonical_name for p in db.scalars(select(Place).where(Place.id.in_(ids)))} if ids else {}


@router.post("/trips/{trip_id}/reservations", status_code=201)
def import_reservation(trip_id: str, body: ReservationIn, db: DB, user: UserId, key: IdemKey) -> Any:
    """Extract -> search catalog -> rank. Nothing is linked or published until the user decides."""

    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id)
        provider_ref = (
            {"provider": body.provider, "id": body.provider_property_id}
            if body.provider and body.provider_property_id else None
        )  # fmt: skip
        r = ReservationImport(
            trip_id=trip.id,
            owner_id=user,
            kind=body.kind,
            property_name=body.property_name,
            street=body.street,
            locality=body.locality,
            region_code=body.region_code,
            provider_ref=provider_ref,
            check_in_date=body.check_in_date,
            check_out_date=body.check_out_date,
            confirmation_masked=_mask(body.confirmation_number),
        )
        db.add(r)
        db.flush()
        result = ps.match_reservation(db, r)
        rows = [
            ReservationMatch(reservation_id=r.id, place_id=s.place_id, rank=i + 1, score=s.score, reasons=s.reasons)
            for i, s in enumerate(result.suggestions)
        ]
        db.add_all(rows)
        svc.audit(db, user, trip.id, "reservation.imported", reservation_id=r.id, outcome=result.outcome)
        db.flush()
        return 201, {
            **reservation_json(r, rows, _names(db, {m.place_id for m in rows})),
            "match_outcome": result.outcome,
            "match_reason": result.reason,
        }

    body_dump = body.model_dump(mode="json")
    body_dump["confirmation_number"] = _mask(body.confirmation_number)  # never hash the full number
    return idempotent(db, user, key, f"reservation:{trip_id}", body_dump, run, trip_id=trip_id)


@router.get("/trips/{trip_id}/reservations")
def list_reservations(trip_id: str, db: DB, user: UserId) -> list[dict[str, Any]]:
    trip = svc.get_trip(db, user, trip_id)
    out = []
    for r in db.scalars(select(ReservationImport).where(ReservationImport.trip_id == trip.id)):
        matches = list(db.scalars(select(ReservationMatch).where(ReservationMatch.reservation_id == r.id)))
        out.append(reservation_json(r, matches, _names(db, {m.place_id for m in matches})))
    return out


def _load_reservation(db: DB, trip: Trip, reservation_id: str) -> ReservationImport:
    r = db.get(ReservationImport, reservation_id)
    if r is None or r.trip_id != trip.id:
        raise svc.http(404, "RESERVATION_NOT_FOUND", "Reservation not found")
    return r


class LinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    place_id: str
    confirm: Literal[True] = Field(description="The user confirms this catalog property is their reservation")


@router.post("/trips/{trip_id}/reservations/{reservation_id}/link")
def link_reservation(trip_id: str, reservation_id: str, body: LinkIn, db: DB, user: UserId, key: IdemKey) -> Any:
    """Private link from the user's reservation to a catalog property. The catalog is not modified."""

    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id)
        r = _load_reservation(db, trip, reservation_id)
        place = db.get(Place, body.place_id)
        if place is None or place.status in ("merged", "retired") or place.place_type not in ACCOMMODATION_PLACE_TYPES:
            raise svc.http(422, "PLACE_NOT_LINKABLE", "Choose a current accommodation from the catalog")
        if r.candidate_id:
            cand = db.get(PlaceCandidate, r.candidate_id)
            if cand is not None and cand.status == "pending":
                cand.status = "linked"
        r.status, r.linked_place_id = "linked", place.id
        matches = list(db.scalars(select(ReservationMatch).where(ReservationMatch.reservation_id == r.id)))
        for m in matches:
            m.status = "confirmed" if m.place_id == place.id else "rejected"
        svc.audit(db, user, trip.id, "reservation.linked", reservation_id=r.id, place_id=place.id)
        db.flush()
        return 200, reservation_json(r, matches, _names(db, {m.place_id for m in matches} | {place.id}))

    return idempotent(db, user, key, f"reservation-link:{reservation_id}", body.model_dump(), run, trip_id=trip_id)


@router.post("/trips/{trip_id}/reservations/{reservation_id}/candidate")
def reservation_candidate(trip_id: str, reservation_id: str, db: DB, user: UserId, key: IdemKey) -> Any:
    """No catalog match: record a PRIVATE candidate. It is never published without curator verification."""

    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id)
        r = _load_reservation(db, trip, reservation_id)
        if r.status != "unmatched":
            raise svc.http(409, "RESERVATION_ALREADY_DECIDED", f"Reservation is already {r.status}")
        c = ps.create_candidate(
            db,
            owner_id=user,
            trip_id=trip.id,
            name=r.property_name,
            place_type=None,
            locality=r.locality,
            origin="reservation_import",
        )
        r.status, r.candidate_id = "candidate", c.id
        svc.audit(db, user, trip.id, "reservation.candidate_created", reservation_id=r.id)
        db.flush()
        return 201, {"candidate_id": c.id, "status": c.status, "visibility": "private", "catalog_published": False}

    return idempotent(db, user, key, f"reservation-candidate:{reservation_id}", {}, run, trip_id=trip_id)


def _today() -> date:
    # Trip dates are calendar dates; the server's date is adequate for coarse grouping in M1.
    return date.today()  # noqa: DTZ011


@router.delete("/trips/{trip_id}/reservations/{reservation_id}", status_code=204)
def delete_reservation(trip_id: str, reservation_id: str, db: DB, user: UserId) -> Response:
    trip = svc.get_trip(db, user, trip_id)
    r = _load_reservation(db, trip, reservation_id)
    if r.candidate_id:
        cand = db.get(PlaceCandidate, r.candidate_id)
        if cand is not None:
            db.delete(cand)
    for rec in db.scalars(
        select(IdempotencyRecord).where(
            IdempotencyRecord.trip_id == trip.id, IdempotencyRecord.endpoint.startswith("reservation")
        )
    ):
        if rec.endpoint.endswith(reservation_id) or (isinstance(rec.response, dict) and rec.response.get("id") == r.id):
            db.delete(rec)
    db.delete(r)
    svc.audit(db, user, trip.id, "reservation.deleted", reservation_id=reservation_id)
    db.commit()
    return Response(status_code=204)


# --- CR-006 minimal dashboard (no new tables) -------------------------------------------------------------
@router.get("/me/dashboard")
def dashboard(db: DB, user: UserId) -> dict[str, Any]:
    """Trips grouped by phase. Memories, expenses and alerts are later milestones (CR-006/CR-003)."""
    today = _today()
    groups: dict[str, list[dict[str, Any]]] = {"upcoming": [], "active": [], "past": []}
    for t in db.scalars(select(Trip).where(Trip.owner_id == user).order_by(Trip.start_date)):
        phase = "upcoming" if today < t.start_date else "past" if today > t.end_date else "active"
        published = db.get(TripVersion, t.published_version_id) if t.published_version_id else None
        groups[phase].append({**trip_json(db, t), "published_status": published.status if published else None})
    reservations = db.scalar(
        select(ReservationImport.id).where(ReservationImport.owner_id == user).limit(1)
    )  # fmt: skip
    return {
        "trips": groups,
        "has_reservations": reservations is not None,
        "memories": {"status": "not_available", "milestone": "CR-006"},
        "expenses": {"status": "not_available", "milestone": "CR-006"},
        "alerts": {"status": "not_available", "milestone": "CR-003"},
    }


# --- unified search / change requests (T-CR005-A1 minimal; existing actions only) ------------------------------
class AssistIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=2, max_length=2000)
    mode: Literal["auto", "search", "change"] = "auto"
    version_id: str | None = Field(default=None, description="A draft version; required for change requests")
    expected_revision: int | None = None
    proposer: Literal["rule", "ai"] = Field(default="rule", description="Only for mode=change; AI needs consent")


@router.post("/trips/{trip_id}/assist")
def assist(trip_id: str, body: AssistIn, request: Request, db: DB, user: UserId, routing: Routing, key: IdemKey) -> Any:
    """One text box. Deterministic routing, no model needed:
    - a change request (rule parser understands it, or mode=change) becomes the *existing* proposal flow: typed edit
      ops, diff and validation preview, `requires_user_approval: true`; applying/publishing use the existing gates;
    - anything else is a place search; linking a stop is the existing manual `resolve_place` op, offered, never applied.
    Search text is not echoed (so it is not kept in the idempotency record); change text follows the proposal
    retention rule."""

    def run() -> tuple[int, Any]:
        trip = svc.get_trip(db, user, trip_id)
        draft = svc.get_version(db, trip, body.version_id) if body.version_id else None
        parsed = None
        if draft is not None and draft.status == "draft" and body.mode != "search" and body.proposer == "rule":
            parsed = rule_parser.parse(Itinerary.model_validate(draft.content), body.text)
        wants_change = body.mode == "change" or (parsed is not None and parsed.status == "parsed")
        if wants_change:
            if draft is None or body.expected_revision is None:
                raise svc.http(
                    422, "DRAFT_REQUIRED", "Change requests need version_id of a draft and expected_revision"
                )
            req = ProposalRequest(text=body.text, proposer=body.proposer, expected_revision=body.expected_revision)
            _, proposal = build_proposal(db, request, routing, user, trip.id, draft.id, req)
            return 200, {"kind": "proposal", "proposal": proposal, "search": None, "parser": None,
                         "requires_user_approval": True, "auto_applied": False}  # fmt: skip
        result = place_search.search(db, body.text, include_candidates=True, limit=10)
        # The caller already has its text; not echoing it keeps it out of the stored idempotency response.
        result.pop("query", None)
        link = None
        if draft is not None and draft.status == "draft" and result["suggestions"]:
            link = {
                "op": "resolve_place", "endpoint": f"/v1/trips/{trip.id}/versions/{draft.id}/ops",
                "expected_revision": draft.revision, "stop_key": None,
                "note": "Choose the stop and the place yourself; the link is shown in the diff before publishing.",
            }  # fmt: skip
        return 200, {
            "kind": "search", "proposal": None, "search": result, "link_action": link,
            "parser": None if parsed is None else {"status": parsed.status, "messages": parsed.messages},
            "requires_user_approval": True, "auto_applied": False,
        }  # fmt: skip

    return idempotent(db, user, key, f"assist:{trip_id}", body.model_dump(), run, trip_id=trip_id)


# --- offline trip package (format trip-offline-package/1) -------------------------------------------------------
_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


@router.get("/trips/{trip_id}/offline-package")
def offline_manifest(trip_id: str, db: DB, user: UserId, routing: Routing) -> Response:
    """Versioned manifest: part names, SHA-256 and sizes. Read-only; the client downloads parts separately so an
    interrupted download can resume, verifies every hash, and activates the package only when complete."""
    trip = svc.get_trip(db, user, trip_id)
    manifest, _ = offline_package.build(db, trip, routing, utcnow())
    return Response(offline_package.canonical_bytes(manifest), media_type="application/json", headers=_NO_STORE)


@router.get("/trips/{trip_id}/offline-package/parts/{part}")
def offline_part(
    trip_id: str, part: str, db: DB, user: UserId, routing: Routing, package_id: Annotated[str, Query(max_length=64)]
) -> Response:
    """Exactly the bytes hashed in the manifest. 409 PACKAGE_CHANGED when the trip changed since the manifest:
    the client must start over and never mix parts of two packages."""
    if part not in offline_package.PART_NAMES:
        raise svc.http(404, "PART_NOT_FOUND", "Unknown package part")
    trip = svc.get_trip(db, user, trip_id)
    manifest, parts = offline_package.build(db, trip, routing, utcnow())
    if manifest["package_id"] != package_id:
        raise svc.http(409, "PACKAGE_CHANGED", "The trip changed since this manifest; download a new manifest")
    return Response(parts[part], media_type="application/json", headers=_NO_STORE)
