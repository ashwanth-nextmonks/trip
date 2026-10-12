"""QA: Nevada (America/Los_Angeles), Utah (America/Denver) and Arizona (America/Phoenix) clocks,
the Navajo Nation DST advisory, and DST gap/fold handling (2026-03-08 / 2026-11-01)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.engine.timezones import is_valid_zone, resolve_local, utc_offset_label

from ._util import (
    DENVER,
    FLIGHT_DAY,
    LA,
    PHOENIX,
    TRIP_DATES,
    T,
    booking_by_time,
    confirm_all_tz,
    import_json,
    issues,
    new_draft,
    ops,
    validation,
)


# --- trip-date clocks ---------------------------------------------------------------------------
@pytest.mark.parametrize("day", TRIP_DATES)
@pytest.mark.parametrize(("zone", "label"), [(LA, "UTC-07:00"), (DENVER, "UTC-06:00"), (PHOENIX, "UTC-07:00")])
def test_trip_date_offsets(day, zone, label):
    # Late October 2026 is before the 2026-11-01 fall-back: Nevada PDT, Utah MDT, Arizona MST all day.
    for hhmm in ("00:00", "08:30", "22:00", "23:59"):
        assert utc_offset_label(date.fromisoformat(day), hhmm, zone) == label


def test_0830_tour_instants_differ_between_arizona_and_navajo_clock():
    day = date(2026, 10, 27)
    az, _ = resolve_local(day, "08:30", PHOENIX)
    nn, _ = resolve_local(day, "08:30", DENVER)
    nv, _ = resolve_local(day, "22:00", LA)
    assert az.astimezone(UTC) == datetime(2026, 10, 27, 15, 30, tzinfo=UTC)
    assert nn.astimezone(UTC) == datetime(2026, 10, 27, 14, 30, tzinfo=UTC)  # one hour earlier
    assert nv.astimezone(UTC) == datetime(2026, 10, 28, 5, 0, tzinfo=UTC)


def test_after_fall_back_arizona_and_nevada_differ():
    # After 2026-11-01 Nevada is UTC-8 while Arizona stays UTC-7 (no DST).
    assert utc_offset_label(date(2026, 11, 2), "12:00", LA) == "UTC-08:00"
    assert utc_offset_label(date(2026, 11, 2), "12:00", PHOENIX) == "UTC-07:00"
    assert utc_offset_label(date(2026, 11, 2), "12:00", DENVER) == "UTC-07:00"


# --- DST gap / fold -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("day", "hhmm", "zone", "expected"),
    [
        ("2026-03-08", "02:30", LA, "nonexistent"),
        ("2026-03-08", "02:00", DENVER, "nonexistent"),
        ("2026-03-08", "02:59", DENVER, "nonexistent"),
        ("2026-03-08", "03:00", LA, "ok"),
        ("2026-03-08", "01:59", LA, "ok"),
        ("2026-03-08", "02:30", PHOENIX, "ok"),
        ("2026-11-01", "01:30", LA, "ambiguous"),
        ("2026-11-01", "01:00", DENVER, "ambiguous"),
        ("2026-11-01", "00:59", DENVER, "ok"),
        ("2026-11-01", "02:00", LA, "ok"),
        ("2026-11-01", "01:30", PHOENIX, "ok"),
    ],
)
def test_dst_gap_and_fold(day, hhmm, zone, expected):
    assert resolve_local(date.fromisoformat(day), hhmm, zone)[1] == expected


def _oracle(day: date, hhmm: str, zone: str) -> str:
    """Independent oracle: count UTC instants (whole minutes) whose local wall clock equals the input."""
    tz = ZoneInfo(zone)
    h, m = (int(x) for x in hhmm.split(":"))
    naive = datetime(day.year, day.month, day.day, h, m)
    hits = 0
    for offset_h in range(-12, -2):  # all plausible offsets for these zones
        utc = (naive - timedelta(hours=offset_h)).replace(tzinfo=UTC)
        if utc.astimezone(tz).replace(tzinfo=None) == naive:
            hits += 1
    return {0: "nonexistent", 1: "ok", 2: "ambiguous"}[hits]


@settings(max_examples=400, deadline=None)
@given(
    day=st.dates(min_value=date(2026, 1, 1), max_value=date(2026, 12, 31))
    | st.sampled_from([date(2026, 3, 8), date(2026, 11, 1)]),
    h=st.integers(0, 23),
    m=st.integers(0, 59),
    zone=st.sampled_from([LA, DENVER, PHOENIX]),
)
def test_property_resolve_local_matches_oracle(day, h, m, zone):
    hhmm = f"{h:02d}:{m:02d}"
    wall, status = resolve_local(day, hhmm, zone)
    assert status == _oracle(day, hhmm, zone)
    if zone == PHOENIX:
        assert status == "ok" and wall.utcoffset() == timedelta(hours=-7)


# --- HTTP: Navajo Nation advisory ---------------------------------------------------------------
ARIZONA_CLOCKS = [PHOENIX, "US/Arizona", "MST", "America/Creston"]  # tz-db zones that keep Phoenix time
NAVAJO_CLOCKS = [DENVER, "Navajo", "America/Shiprock", "US/Mountain"]  # tz-db zones that keep Denver time


def _tour_advisories(api, tid, vid, tour_zone):
    confirm_all_tz(api, tid, lambda b: tour_zone if b["kind"] == "tour" else LA)
    adv = issues(validation(api, tid, vid), "TZ_ARIZONA_DST_ADVISORY")
    tours = {b["id"] for b in api.get(f"{T(tid)}/bookings").json() if b["kind"] == "tour"}
    assert len(tours) == 2
    return adv, tours


@pytest.mark.parametrize("tour_zone", ARIZONA_CLOCKS)
def test_arizona_advisory_for_tours_on_arizona_clock(api, imported, draft, tour_zone):
    assert is_valid_zone(tour_zone)
    adv, tours = _tour_advisories(api, imported["id"], draft["id"], tour_zone)
    assert {i["subject"] for i in adv} == tours
    for i in adv:
        assert i["blocking"] and i["ackable"] and i["resolves_on_ack"]
        msg = i["message"]
        assert "America/Phoenix" in msg and "UTC-07:00" in msg  # Arizona: MST, no DST
        assert "America/Denver" in msg and "UTC-06:00" in msg  # Navajo Nation: MDT on 2026-10-27


def test_no_advisory_for_tours_on_nevada_clock(api, imported, draft):
    adv, _ = _tour_advisories(api, imported["id"], draft["id"], LA)
    assert adv == []


@pytest.mark.parametrize("tour_zone", NAVAJO_CLOCKS)
def test_navajo_advisory_for_tours_on_denver_clock(api, imported, draft, tour_zone):
    assert is_valid_zone(tour_zone)
    adv, tours = _tour_advisories(api, imported["id"], draft["id"], tour_zone)
    assert {i["subject"] for i in adv} == tours


def test_every_arizona_clock_booking_is_advised(api, imported, draft):
    tid = imported["id"]
    confirm_all_tz(api, tid, lambda b: PHOENIX)
    adv = issues(validation(api, tid, draft["id"]), "TZ_ARIZONA_DST_ADVISORY")
    ids = {b["id"] for b in api.get(f"{T(tid)}/bookings").json()}
    assert {i["subject"] for i in adv} == ids
    assert all(i["blocking"] for i in adv)


def test_advisory_requires_operator_clock_resolution(api, imported, draft):
    tid, vid = imported["id"], draft["id"]
    confirm_all_tz(api, tid, lambda b: PHOENIX if b["kind"] == "tour" else LA)
    fp = issues(validation(api, tid, vid), "TZ_ARIZONA_DST_ADVISORY")[0]["fingerprint"]
    bad = api.post(
        f"{T(tid)}/versions/{vid}/acknowledgements", json={"fingerprints": [fp], "resolution": "acknowledged"}
    )
    assert bad.status_code == 422
    good = api.post(
        f"{T(tid)}/versions/{vid}/acknowledgements",
        json={"fingerprints": [fp], "resolution": "operator_clock_confirmed"},
    )
    assert good.status_code == 200


def test_unconfirmed_booking_zone_blocks_and_is_not_ackable(api, imported, draft):
    tid, vid = imported["id"], draft["id"]
    tz = issues(validation(api, tid, vid), "TZ_UNRESOLVED")
    assert len(tz) == 5 and all(i["blocking"] and not i["ackable"] for i in tz)
    r = api.post(
        f"{T(tid)}/versions/{vid}/acknowledgements",
        json={"fingerprints": [tz[0]["fingerprint"]], "resolution": "acknowledged"},
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ISSUE_NOT_ACKABLE"


def test_invalid_zone_rejected(api, imported):
    tid = imported["id"]
    b = api.get(f"{T(tid)}/bookings").json()[0]
    for zone in ["Mars/Olympus", "UTC+7", "", "../../etc/passwd", "America/Phoenix "]:
        r = api.post(
            f"{T(tid)}/bookings/{b['id']}/timezone",
            json={"iana_zone": zone, "expected_revision": b["revision"], "confirm": True},
        )
        assert r.status_code == 422, zone
    assert api.get(f"{T(tid)}/bookings").json()[0]["planned_tz"] is None


# --- HTTP: DST gap/fold on imported bookings and stops ------------------------------------------
def _one_day_trip(day: str, fixed: list[str], places: list[str]) -> str:
    return json.dumps(
        {
            "trip_id": f"qa-{day}",
            "start_date": day,
            "end_date": day,
            "days": [
                {
                    "date": day,
                    "screenshot_weekday": date.fromisoformat(day).strftime("%A"),
                    "places": places,
                    "fixed": fixed,
                }
            ],
        }
    )


@pytest.mark.parametrize(
    ("day", "fixed", "zone", "status"),
    [
        ("2026-03-08", "02:30 tour", DENVER, "nonexistent"),
        ("2026-03-08", "02:30 flight", LA, "nonexistent"),
        ("2026-11-01", "01:30 flight", LA, "ambiguous"),
        ("2026-11-01", "01:30 tour", DENVER, "ambiguous"),
    ],
)
def test_booking_in_dst_gap_or_fold_blocks_publish(api, day, fixed, zone, status):
    trip = import_json(api, _one_day_trip(day, [fixed], ["A"]))
    tid = trip["id"]
    confirm_all_tz(api, tid, lambda b: zone)
    report = validation(api, tid, trip["imported_version_id"])
    bad = issues(report, "INVALID_LOCAL_TIME")
    assert len(bad) == 1 and status in bad[0]["message"]
    assert bad[0]["blocking"] and not bad[0]["ackable"]
    assert report["publishable"] is False


def test_arizona_booking_in_dst_gap_is_valid_but_advised(api):
    trip = import_json(api, _one_day_trip("2026-03-08", ["02:30 tour"], ["A"]))
    confirm_all_tz(api, trip["id"], lambda b: PHOENIX)
    report = validation(api, trip["id"], trip["imported_version_id"])
    assert issues(report, "INVALID_LOCAL_TIME") == []
    assert len(issues(report, "TZ_ARIZONA_DST_ADVISORY")) == 1


def test_stop_time_in_dst_gap_detected(api):
    trip = import_json(api, _one_day_trip("2026-03-08", [], ["A", "B"]))
    tid = trip["id"]
    d = new_draft(api, tid, trip["imported_version_id"])
    r = ops(
        api,
        tid,
        d["id"],
        [
            {"op": "set_time", "stop_key": "2026-03-08-i1", "planned_local_time": "02:15"},
            {"op": "set_timezone", "stop_key": "2026-03-08-i1", "iana_zone": DENVER},
        ],
    )
    assert r.status_code == 200, r.text
    bad = issues(r.json()["validation"], "INVALID_LOCAL_TIME")
    assert len(bad) == 1 and bad[0]["subject"] == "2026-03-08-i1" and "nonexistent" in bad[0]["message"]


# --- missed tour check-in / cross-zone overlap ---------------------------------------------------
@pytest.mark.parametrize(("stop_zone", "overlap"), [(PHOENIX, True), (DENVER, False)])
def test_missed_tour_checkin_depends_on_clock(api, imported, draft, stop_zone, overlap):
    """Horseshoe Bend 07:00 for 120 min. On Arizona time it runs to 09:00, past the 08:30 check-in
    (non-ackable: a hard booking is involved). On Navajo/Utah time it ends at 08:00 MST: no overlap."""
    tid, vid = imported["id"], draft["id"]
    confirm_all_tz(api, tid, lambda b: PHOENIX if b["kind"] == "tour" else LA)
    r = ops(
        api,
        tid,
        vid,
        [
            {"op": "set_time", "stop_key": f"{FLIGHT_DAY}-i1", "planned_local_time": "07:00"},
            {"op": "set_timezone", "stop_key": f"{FLIGHT_DAY}-i1", "iana_zone": stop_zone},
            {"op": "set_duration", "stop_key": f"{FLIGHT_DAY}-i1", "minutes": 120},
        ],
    )
    assert r.status_code == 200, r.text
    report = r.json()["validation"]
    tour = booking_by_time(api.get(f"{T(tid)}/bookings").json(), FLIGHT_DAY, "08:30")
    ov = [i for i in issues(report, "TIME_OVERLAP") if tour["id"] in i["subject"]]
    if overlap:
        assert len(ov) == 1 and ov[0]["blocking"] and not ov[0]["ackable"]
        assert report["publishable"] is False
    else:
        assert ov == []
        crossing = [i for i in issues(report, "TZ_CROSSING") if i["subject"] == FLIGHT_DAY]
        assert crossing and "UTC-06:00" in crossing[0]["message"] and "UTC-07:00" in crossing[0]["message"]


def _time_stop(api, tid, vid, key, hhmm):
    confirm_all_tz(api, tid, lambda b: PHOENIX if b["kind"] == "tour" else LA)
    r = ops(
        api,
        tid,
        vid,
        [
            {"op": "set_time", "stop_key": key, "planned_local_time": hhmm},
            {"op": "set_timezone", "stop_key": key, "iana_zone": LA},
        ],
    )
    assert r.status_code == 200, r.text
    return [i for i in r.json()["validation"]["issues"] if key in i["subject"]]


def test_stop_after_22_00_flight_flagged(api, imported, draft):
    """Las Vegas airport at 23:00, after the 22:00 departure: the flight's end is unknown -> flagged, blocking."""
    key = f"{FLIGHT_DAY}-i3"
    found = [
        i
        for i in _time_stop(api, imported["id"], draft["id"], key, "23:00")
        if i["code"] == "TIME_AFTER_BOOKING_UNKNOWN"
    ]
    assert found and all(i["blocking"] for i in found)
    assert all("unknown" in i["message"] for i in found)


def test_stop_before_arrival_flight_flagged(api, imported, draft):
    key = "2026-10-21-i2"
    found = [
        i
        for i in _time_stop(api, imported["id"], draft["id"], key, "14:00")
        if i["code"]
        in {"TIME_OVERLAP", "TIME_ORDER_INCONSISTENT", "TIME_AFTER_BOOKING_UNKNOWN", "TIME_BEFORE_BOOKING_UNKNOWN"}
    ]
    assert found
