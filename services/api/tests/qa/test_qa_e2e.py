"""QA: end-to-end API journey for the 2026 fixture (HTTP only, SQLite). This is server-side E2E;
it is NOT evidence of Android/iOS device behaviour (GPS, background location, audio, notifications)."""

from __future__ import annotations

import hashlib

from app.config import FIXTURE_PATH

from ._util import (
    FLIGHT_DAY,
    LA,
    PHOENIX,
    T,
    ack_all,
    booking_by_time,
    confirm_all_tz,
    fact_violations,
    fixture_zone,
    get_version,
    grant,
    import_fixture,
    issues,
    new_draft,
    ops,
    publish,
    validation,
)


def test_full_journey_publishes_unverified_with_bookings_intact(api):
    trip = import_fixture(api)
    tid, v1 = trip["id"], trip["imported_version_id"]
    bookings0 = api.get(f"{T(tid)}/bookings").json()
    assert len(bookings0) == 5

    # Travellers with constraints; AI consent without profile sharing.
    for body in ({"label": "Parent", "allergies": ["peanut"]}, {"label": "Dog", "is_pet": True, "pet_species": "dog"}):
        assert api.post(f"{T(tid)}/travelers", json=body).status_code == 201
    assert grant(api, tid, "ai_edit_proposals").status_code == 201

    d = new_draft(api, tid, v1)
    vid = d["id"]
    blocked = publish(api, tid, vid)
    assert blocked.status_code == 409
    codes = {b["code"] for b in blocked.json()["detail"]["blockers"]}
    assert {"WEEKDAY_MISMATCH", "TZ_UNRESOLVED", "ROUTING_UNKNOWN", "BUFFER_BEFORE_BOOKING_UNKNOWN"} <= codes

    # AI proposal -> user applies it.
    rev = get_version(api, tid, vid)["revision"]
    p = api.post(
        f"{T(tid)}/versions/{vid}/proposals",
        json={"text": "can we skip Kanab Sand Caves", "proposer": "ai", "expected_revision": rev},
    ).json()
    assert p["status"] == "pending" and p["requires_user_approval"]
    assert any("Kanab Sand Caves" in line for line in p["preview"]["diff"]["lines"])
    assert api.post(f"{T(tid)}/proposals/{p['id']}/apply", json={"expected_revision": rev}).status_code == 200

    # User sets Horseshoe Bend early on Arizona time, ending before the 08:30 check-in.
    r = ops(
        api,
        tid,
        vid,
        [
            {"op": "set_time", "stop_key": f"{FLIGHT_DAY}-i1", "planned_local_time": "06:30"},
            {"op": "set_timezone", "stop_key": f"{FLIGHT_DAY}-i1", "iana_zone": PHOENIX},
            {"op": "set_duration", "stop_key": f"{FLIGHT_DAY}-i1", "minutes": 60},
        ],
    )
    assert r.status_code == 200, r.text
    lines = " ".join(r.json()["diff"]["lines"])
    assert "Horseshoe Bend" in lines and "06:30 (America/Phoenix)" in lines
    assert "unchanged fixed time (user-declared): 08:30" in lines and "22:00" in lines

    confirm_all_tz(api, tid, fixture_zone)
    report = ack_all(api, tid, vid)
    assert report["publishable"] is True
    assert issues(report, "WEEKDAY_MISMATCH")[0]["acknowledged"] is True
    assert len(issues(report, "TZ_ARIZONA_DST_ADVISORY")) >= 2  # both tours on Arizona time
    assert not [i for i in issues(report, "TIME_OVERLAP") if "08:30" in str(i["details"])]

    pub = publish(api, tid, vid)
    assert pub.status_code == 200, pub.text
    assert pub.json()["version"]["status"] == "published_unverified"
    assert pub.json()["validation"]["travel_ready"] is False
    approval = get_version(api, tid, vid)["approval"]
    assert (
        approval["approved_by"] == "alice"
        and approval["content_sha256"] == get_version(api, tid, vid)["content_sha256"]
    )

    # Bookings: identical except the user-confirmed clocks.
    bookings1 = api.get(f"{T(tid)}/bookings").json()
    strip = lambda bs: [{k: v for k, v in b.items() if k not in ("planned_tz", "tz_status", "revision")} for b in bs]  # noqa: E731
    assert strip(bookings1) == strip(bookings0)
    assert booking_by_time(bookings1, FLIGHT_DAY, "22:00")["planned_tz"] == LA
    assert booking_by_time(bookings1, FLIGHT_DAY, "08:30")["planned_tz"] == PHOENIX

    # Imported version and raw import are untouched.
    v1_after = get_version(api, tid, v1)
    assert v1_after["status"] == "imported" and "Kanab Sand Caves" in str(v1_after["content"])
    raw = api.get(f"{T(tid)}/raw-imports").json()[0]
    assert raw["intact"] and raw["payload_sha256"] == hashlib.sha256(FIXTURE_PATH.read_bytes()).hexdigest()

    # A second draft supersedes the first on publish; the old one remains readable.
    d2 = new_draft(api, tid, vid)
    assert ops(api, tid, d2["id"], [{"op": "remove_stop", "stop_key": "2026-10-22-i1"}]).status_code == 200
    ack_all(api, tid, d2["id"])
    assert publish(api, tid, d2["id"]).status_code == 200
    statuses = {v["id"]: v["status"] for v in api.get(f"{T(tid)}/versions").json()}
    assert statuses[vid] == "superseded" and statuses[d2["id"]] == "published_unverified"

    # No fabricated facts anywhere in the final validation.
    assert fact_violations(validation(api, tid, d2["id"])) == []

    # Deletion removes everything.
    assert api.delete(T(tid)).status_code == 204
    assert api.get(T(tid)).status_code == 404
    assert api.get("/v1/trips").json() == []
