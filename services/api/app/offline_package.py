"""Offline trip package (format trip-offline-package/1).

A package is content-addressed: `package_id` is derived from the parts' SHA-256 hashes only, so the same content
always has the same id and a client can resume an interrupted download across requests. Every part is canonical
JSON (sorted keys, compact separators, UTF-8, no BOM); the bytes served by the part endpoint are exactly the bytes
hashed in the manifest. If the trip changes between the manifest and a part request, the part endpoint answers
409 PACKAGE_CHANGED and the client restarts with a fresh manifest; it never mixes two versions.

Nothing in a package is live. Fact values are included only while their source-backed expiry has not passed at
generation time, and the client re-checks every expiry when displaying them. Maps and audio are declared
`not_included` with the reason instead of being faked.

The manifest also carries `server_instance_id` (the random id of the server database that produced it; see
`GET /v1/trips/{trip_id}/status`). It is deliberately not part of `package_id`: the id addresses content, and the
manifest itself is not signed, so adding the field leaves package ids, part hashes and resumption unchanged.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import services as svc
from .engine.content import Itinerary, content_hash
from .live_intel.contracts import RoutingProvider
from .models import Booking, Trip, TripVersion
from .places import service as ps
from .places.models import Place, ReservationImport

FORMAT = "trip-offline-package/1"
PART_NAMES = ("itinerary", "places", "bookings")
PRIVATE_PARTS = frozenset({"bookings"})


def canonical_bytes(doc: Any) -> bytes:
    return json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _iso(dt: datetime | None) -> str | None:
    return ps.aware(dt).isoformat() if dt else None


def package_version(db: Session, trip: Trip) -> TripVersion:
    """The approved (published) version when there is one; otherwise the imported version, labelled as such."""
    if trip.published_version_id:
        v = db.get(TripVersion, trip.published_version_id)
        if v is not None:
            return v
    v = db.scalars(
        select(TripVersion).where(TripVersion.trip_id == trip.id).order_by(TripVersion.version_number).limit(1)
    ).first()
    if v is None:
        raise svc.http(404, "VERSION_NOT_FOUND", "Trip has no version")
    return v


def _itinerary_part(db: Session, trip: Trip, v: TripVersion, routing: RoutingProvider, now: datetime) -> dict[str, Any]:
    it = Itinerary.model_validate(v.content)
    report = svc.validate_itinerary(db, trip, it, routing, now)
    issues = [{**i.model_dump(mode="json"), "acknowledged": i.fingerprint in report.acked} for i in report.issues]
    return {
        "trip": {"id": trip.id, "title": trip.title, "start_date": trip.start_date.isoformat(),
                 "end_date": trip.end_date.isoformat()},
        "version": {"id": v.id, "number": v.version_number, "status": v.status, "approved": v.status in
                    ("published_unverified", "travel_ready"), "content_sha256": content_hash(it),
                    "published_at": _iso(v.published_at)},
        "itinerary": it.model_dump(mode="json"),
        "validation": {"issues": issues, "publish_blocker_count": len(report.publish_blockers),
                       "travel_ready": not report.travel_ready_blockers},
        # Fixed times changed after approval: the published plan is out of date (shown as a warning offline too).
        "published_version_stale": svc.published_is_stale(db, trip),
        "travel_times": "unknown",  # no licensed routing provider: never estimated
        "live_conditions": "not_included",  # weather, roads, closures are never stored as live
    }  # fmt: skip


def _places_part(db: Session, v: TripVersion, now: datetime) -> dict[str, Any]:
    it = Itinerary.model_validate(v.content)
    linked = sorted({s.place_id for d in it.days for s in d.stops if s.place_id})
    places = []
    for p in db.scalars(select(Place).where(Place.id.in_(linked))) if linked else []:
        detail = ps.place_json(db, p, now, detail=True)
        # Coordinates only when a sourced coordinates fact backs them (ck_latlon_sourced); otherwise null.
        places.append(detail)
    unlinked = sorted(
        {(d.day_index, s.place_name) for d in it.days for s in d.stops if not s.place_id}, key=lambda x: x
    )
    return {
        "places": sorted(places, key=lambda p: (p["name"], p["id"])),
        "unlinked_stops": [{"day_index": d, "place_name": n} for d, n in unlinked],
        "fact_policy": "Values are shown only until their source-backed expires_at; after that they are unknown.",
    }


def _bookings_part(db: Session, trip: Trip, v: TripVersion) -> dict[str, Any]:
    """Private data. Fixed times exactly as approved (the approval snapshot when published) and the user's own
    reservations; confirmation numbers are only ever stored masked on the server."""
    snapshot = (v.approval or {}).get("bookings_snapshot")
    # The original imported text is not shipped (data minimisation: it may hold unmasked references).
    strip = ("raw_text", "source_pointer")
    fixed = [{k: v for k, v in b.items() if k not in strip} for b in snapshot] if snapshot is not None else [
        {"id": b.id, "day_date": b.day_date.isoformat(), "kind": b.kind, "label": b.label,
         "planned_local_time": b.planned_local_time, "time_qualifier": b.time_qualifier, "planned_tz": b.planned_tz,
         "tz_status": b.tz_status, "status": b.status}
        for b in db.scalars(select(Booking).where(Booking.trip_id == trip.id).order_by(Booking.day_date, Booking.id))
    ]  # fmt: skip
    names = {p.id: p.canonical_name for p in db.scalars(select(Place))}
    reservations = [
        {"id": r.id, "kind": r.kind, "property_name": r.property_name, "locality": r.locality,
         "region_code": r.region_code,
         "check_in_date": r.check_in_date.isoformat() if r.check_in_date else None,
         "check_out_date": r.check_out_date.isoformat() if r.check_out_date else None,
         "confirmation_masked": r.confirmation_masked, "status": r.status,
         "linked_place_name": names.get(r.linked_place_id or "")}
        for r in db.scalars(
            select(ReservationImport).where(ReservationImport.trip_id == trip.id).order_by(ReservationImport.id)
        )
    ]  # fmt: skip
    return {"fixed_times": fixed, "fixed_times_source": "approval_snapshot" if snapshot is not None else "current",
            "reservations": reservations, "verification": "not_verified_with_providers"}  # fmt: skip


def build(db: Session, trip: Trip, routing: RoutingProvider, now: datetime) -> tuple[dict[str, Any], dict[str, bytes]]:
    instance = svc.server_instance_id(db)  # first: may insert (and commit) the singleton on a create_all database
    v = package_version(db, trip)
    parts = {
        "itinerary": canonical_bytes(_itinerary_part(db, trip, v, routing, now)),
        "places": canonical_bytes(_places_part(db, v, now)),
        "bookings": canonical_bytes(_bookings_part(db, trip, v)),
    }
    entries = [
        {"name": n, "sha256": hashlib.sha256(parts[n]).hexdigest(), "bytes": len(parts[n]),
         "media_type": "application/json", "private": n in PRIVATE_PARTS}
        for n in PART_NAMES
    ]  # fmt: skip
    package_id = hashlib.sha256(
        canonical_bytes(
            {
                "format": FORMAT,
                "trip_id": trip.id,
                "version_id": v.id,
                "parts": [(e["name"], e["sha256"]) for e in entries],
            }
        )  # fmt: skip
    ).hexdigest()
    manifest: dict[str, Any] = {
        "format": FORMAT,
        "package_id": package_id,
        "server_instance_id": instance,
        "trip_id": trip.id,
        "title": trip.title,
        # Plain dates; the device stores the end date in clear for its storage recommendation (more than 30 days
        # after the trip). A trip's age never deletes a device copy (docs/OFFLINE_PACKAGE.md).
        "trip_start_date": trip.start_date.isoformat(),
        "trip_end_date": trip.end_date.isoformat(),
        "version_id": v.id,
        "version_number": v.version_number,
        "version_status": v.status,
        "generated_at": now.isoformat(),
        "parts": entries,
        "total_bytes": sum(len(b) for b in parts.values()),
        "contains_live_conditions": False,
        "maps": {"status": "not_included", "reason": "No licensed offline map provider is configured."},
        "audio": {"status": "not_included",
                  "reason": "No approved, source-grounded narration with licensed audio exists for this trip."},
    }  # fmt: skip
    return manifest, parts
