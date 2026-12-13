"""Offline trip package (format trip-offline-package/1): manifest, per-part checksums, content addressing,
change detection, privacy and the "nothing live, nothing invented" rules."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app import clock
from app.places.models import Place
from tests.qa._util import T, ack_all, confirm_all_tz, fixture_zone, new_draft, ops, publish, stop_key, validation

SEED_FACTS_EXPIRED = datetime(2026, 10, 19, tzinfo=UTC)  # seeded access/safety facts' expiry (see docstring below)


def manifest(api, trip_id: str) -> dict[str, Any]:
    r = api.get(f"{T(trip_id)}/offline-package")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def part(api, trip_id: str, m: dict[str, Any], name: str):
    return api.get(f"{T(trip_id)}/offline-package/parts/{name}", params={"package_id": m["package_id"]})


def all_parts(api, trip_id: str, m: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out = {}
    for e in m["parts"]:
        r = part(api, trip_id, m, e["name"])
        assert r.status_code == 200, r.text
        assert hashlib.sha256(r.content).hexdigest() == e["sha256"] and len(r.content) == e["bytes"]
        out[e["name"]] = json.loads(r.content)
    return out


@pytest.fixture
def published(api, imported, seeded, database) -> dict[str, Any]:
    """The pilot trip with one stop linked to the catalog, clocks confirmed, issues acknowledged, published."""
    tid = imported["id"]
    d = new_draft(api, tid, imported["imported_version_id"])
    with database.sessionmaker() as s:
        hoover = s.scalars(select(Place.id).where(Place.slug == "hoover-dam")).one()
    v = api.get(f"{T(tid)}/versions/{d['id']}").json()
    r = ops(api, tid, d["id"], [{"op": "resolve_place", "stop_key": stop_key(v, "Hoover Dam"), "place_id": hoover}])
    assert r.status_code == 200, r.text
    confirm_all_tz(api, tid, fixture_zone)
    report = ack_all(api, tid, d["id"])
    if not report["publishable"]:
        report = ack_all(api, tid, d["id"])
    assert report["publishable"], [i["code"] for i in validation(api, tid, d["id"])["issues"]]
    pub = publish(api, tid, d["id"])
    assert pub.status_code == 200, pub.text
    return {"trip_id": tid, "version_id": d["id"], "hoover": hoover}


def test_manifest_is_versioned_with_per_part_checksums(api, imported, seeded):
    m = manifest(api, imported["id"])
    assert m["format"] == "trip-offline-package/1"
    assert [p["name"] for p in m["parts"]] == ["itinerary", "places", "bookings"]
    assert {p["name"]: p["private"] for p in m["parts"]} == {"itinerary": False, "places": False, "bookings": True}
    assert m["total_bytes"] == sum(p["bytes"] for p in m["parts"])
    assert (m["trip_start_date"], m["trip_end_date"]) == ("2026-10-21", "2026-10-27")
    assert m["contains_live_conditions"] is False
    assert m["maps"]["status"] == m["audio"]["status"] == "not_included" and m["maps"]["reason"]
    parts = all_parts(api, imported["id"], m)
    for name, body in parts.items():  # canonical JSON: re-serialising gives the same bytes
        raw = part(api, imported["id"], m, name).content
        assert json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode() == raw


def test_package_id_is_content_addressed(api, imported, seeded):
    a, b = manifest(api, imported["id"]), manifest(api, imported["id"])
    assert a["package_id"] == b["package_id"] and a["parts"] == b["parts"]  # resumable across requests


def test_unapproved_trip_is_labelled_not_approved(api, imported, seeded):
    it = all_parts(api, imported["id"], manifest(api, imported["id"]))["itinerary"]
    assert it["version"]["approved"] is False and it["version"]["status"] == "imported"
    assert it["validation"]["publish_blocker_count"] > 0
    assert it["travel_times"] == "unknown" and it["live_conditions"] == "not_included"
    assert len(it["itinerary"]["days"]) == 7


def test_approved_schedule_places_and_bookings(api, published):
    tid = published["trip_id"]
    m = manifest(api, tid)
    assert m["version_id"] == published["version_id"] and m["version_status"] == "published_unverified"
    parts = all_parts(api, tid, m)
    it = parts["itinerary"]
    assert it["version"]["approved"] is True
    assert it["published_version_stale"] is False
    places = parts["places"]
    assert [p["id"] for p in places["places"]] == [published["hoover"]]
    hoover = places["places"][0]
    assert hoover["coordinates"] is None  # no sourced coordinates: never invented
    for fact in (f for key in hoover["facts"].values() for f in key["facts"]):
        assert fact["expires_at"] is None or fact["source"] is not None or fact["claim_status"] == "unverified"
    assert {"day_index": 2, "place_name": "Seven Magic Mountains"} in places["unlinked_stops"]
    bookings = parts["bookings"]
    assert bookings["fixed_times_source"] == "approval_snapshot"
    assert bookings["fixed_times"] and all(b["tz_status"] == "user_confirmed" for b in bookings["fixed_times"])
    assert all(b["planned_tz"] for b in bookings["fixed_times"])  # the confirmed IANA zone travels with each time


def test_stale_facts_are_not_packaged_as_known(api, published, database):
    """Seeded access/safety facts expired 2026-10-19: the package carries them as unknown, never as live."""
    from app.places.models import Place as P

    # Judge freshness after that expiry whatever the real date; never move the clock backwards.
    with clock.travel_to(max(clock.utcnow(), SEED_FACTS_EXPIRED + timedelta(days=1))):
        _assert_stale_facts_unknown(api, published, database, P)


def _assert_stale_facts_unknown(api, published, database, P):

    with database.sessionmaker() as s:
        lac = s.scalars(select(P.id).where(P.slug == "lower-antelope-canyon")).one()
    tid = published["trip_id"]
    d = new_draft(api, tid, published["version_id"])
    v = api.get(f"{T(tid)}/versions/{d['id']}").json()
    key = next((s["stop_key"] for day in v["content"]["days"] for s in day["stops"]
                if "Antelope" in s["place_name"]), None)  # fmt: skip
    assert key is not None, "fixture has no Antelope Canyon stop"
    assert ops(api, tid, d["id"], [{"op": "resolve_place", "stop_key": key, "place_id": lac}]).status_code == 200
    ack_all(api, tid, d["id"])
    assert publish(api, tid, d["id"]).status_code == 200
    places = all_parts(api, tid, manifest(api, tid))["places"]["places"]
    canyon = next(p for p in places if p["id"] == lac)
    guided = canyon["facts"]["guided_access_required"]["facts"][0]
    assert guided["freshness"] == "stale" and guided["value"] is None and guided["value_status"] == "unknown"


def test_reservations_are_private_and_masked(api, other_api, imported, seeded):
    tid = imported["id"]
    r = api.post(f"{T(tid)}/reservations", json={"property_name": "Synthetic Canyon Lodge", "locality": "Kanab",
                                                 "confirmation_number": "ABCDEFGH1234",
                                                 "check_in_date": "2026-10-24", "check_out_date": "2026-10-25"})  # fmt: skip
    assert r.status_code == 201
    m = manifest(api, tid)
    raw = part(api, tid, m, "bookings").content.decode()
    assert "Synthetic Canyon Lodge" in raw and "****1234" in raw and "ABCDEFGH" not in raw
    assert '"street"' not in raw  # the address is not needed offline and is not shipped
    assert '"raw_text"' not in raw  # nor the original imported text of fixed times
    assert other_api.get(f"{T(tid)}/offline-package").status_code == 404
    assert other_api.get(f"{T(tid)}/offline-package/parts/bookings", params={"package_id": m["package_id"]}
                         ).status_code == 404  # fmt: skip


def test_trip_change_invalidates_old_manifest(api, imported, seeded):
    tid = imported["id"]
    old = manifest(api, tid)
    assert api.post(f"{T(tid)}/reservations", json={"property_name": "Synthetic Inn"}).status_code == 201
    new = manifest(api, tid)
    assert new["package_id"] != old["package_id"]
    r = part(api, tid, old, "bookings")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PACKAGE_CHANGED"
    assert part(api, tid, new, "bookings").status_code == 200


def test_unknown_part_and_auth(api, client, imported, seeded):
    tid = imported["id"]
    m = manifest(api, tid)
    assert part(api, tid, m, "maps").status_code == 404
    assert client.get(f"{T(tid)}/offline-package").status_code == 401
    assert api.get(f"{T(tid)}/offline-package/parts/itinerary").status_code == 422  # package_id required


def test_mobile_golden_fixture_is_server_canonical_json():
    """The app's checksum test (apps/mobile/.../offline_golden.json) must stay in sync with the server serializer."""
    from pathlib import Path

    from app.offline_package import canonical_bytes

    path = Path(__file__).resolve().parents[3] / "apps/mobile/src/__tests__/fixtures/offline_golden.json"
    golden = json.loads(path.read_text(encoding="utf-8"))
    raw = golden["text"].encode("utf-8")
    assert canonical_bytes(json.loads(raw)) == raw
    assert hashlib.sha256(raw).hexdigest() == golden["sha256"] and len(raw) == golden["bytes"]
    assert any(ord(c) > 127 for c in golden["text"])  # exercises non-ASCII
