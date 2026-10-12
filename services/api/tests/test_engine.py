"""Pure trip-engine tests: normalizer, timezones, validators, ops, diff. No database."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.config import FIXTURE_PATH
from app.engine.content import BookingView, Itinerary
from app.engine.diff import diff_itineraries
from app.engine.normalize import normalize
from app.engine.ops import OpError, apply_ops, parse_ops
from app.engine.timezones import resolve_local, utc_offset_label
from app.engine.validators import ValidationContext, publish_blockers, travel_ready_blockers, validate
from app.live_intel.contracts import FactEnvelope, PlaceSuitabilityFact, RouteLegFact
from app.places.service import PlaceRefView

NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)
RAW = FIXTURE_PATH.read_bytes()
SHA = hashlib.sha256(RAW).hexdigest()


def fixture_import():
    return normalize(json.loads(RAW), "trip-1")


def codes(issues):
    return [i.code for i in issues]


# --- normalizer --------------------------------------------------------------------------------
def test_normalize_fixture_golden():
    n = fixture_import()
    assert [d.date.isoformat() for d in n.itinerary.days] == [f"2026-10-{d}" for d in range(21, 28)]
    assert n.unparsed == ["/: unmapped fields ['notes', 'verification_status'] preserved in raw import only"]
    got = [
        (b.day_date.isoformat(), b.kind, b.planned_local_time, b.time_qualifier, b.planned_tz, b.status)
        for b in n.bookings
    ]
    assert got == [
        ("2026-10-21", "flight", "15:00", "exact", None, "user_declared"),
        ("2026-10-24", "event", "20:00", "exact", None, "user_declared"),
        ("2026-10-27", "tour", "08:30", "exact", None, "user_declared"),
        ("2026-10-27", "tour", "09:00", "approx", None, "user_declared"),
        ("2026-10-27", "flight", "22:00", "exact", None, "user_declared"),
    ]
    # nothing is verified, nothing has a zone, no stop has a time
    stops = [s for d in n.itinerary.days for s in d.stops]
    assert all(s.place_status == "unverified" and s.planned_tz is None and s.planned_local_time is None for s in stops)
    assert n.itinerary.days[0].overnight.status == "unspecified"
    assert n.itinerary.days[3].overnight.label == "Alexis"  # preserved verbatim, not interpreted
    assert n.itinerary.days[6].source_weekday_label == "Monday"


def test_normalize_is_deterministic():
    a, b = fixture_import(), fixture_import()
    assert a.itinerary == b.itinerary and a.bookings == b.bookings


def test_normalize_does_not_merge_similar_places():
    names = [s.place_name for d in fixture_import().itinerary.days for s in d.stops]
    assert "Harry Reid International Airport" in names and "Las Vegas airport" in names


# --- timezones ---------------------------------------------------------------------------------
def test_arizona_vs_navajo_offsets_on_trip_day():
    # 2026-10-27: US DST still in effect (ends 2026-11-01).
    assert utc_offset_label(date(2026, 10, 27), "08:30", "America/Phoenix") == "UTC-07:00"
    assert utc_offset_label(date(2026, 10, 27), "08:30", "America/Denver") == "UTC-06:00"
    assert utc_offset_label(date(2026, 10, 27), "22:00", "America/Los_Angeles") == "UTC-07:00"


def test_arizona_and_navajo_agree_in_winter():
    assert utc_offset_label(date(2026, 12, 1), "08:30", "America/Phoenix") == utc_offset_label(
        date(2026, 12, 1), "08:30", "America/Denver"
    )


def test_dst_gap_and_fold_detected():
    assert resolve_local(date(2026, 3, 8), "02:30", "America/Denver")[1] == "nonexistent"
    assert resolve_local(date(2026, 11, 1), "01:30", "America/Los_Angeles")[1] == "ambiguous"
    assert resolve_local(date(2026, 11, 1), "01:30", "America/Phoenix")[1] == "ok"


# --- validators --------------------------------------------------------------------------------
def test_fixture_validation_golden():
    n = fixture_import()
    issues = validate(n.itinerary, ValidationContext(bookings=n.bookings, now=NOW))
    c = codes(issues)
    wk = [i for i in issues if i.code == "WEEKDAY_MISMATCH"]
    assert [(i.subject, i.details["provided"], i.details["actual"]) for i in wk] == [
        ("2026-10-27", "Monday", "Tuesday")
    ]
    assert c.count("TZ_UNRESOLVED") == 5  # every booking time lacks a confirmed zone
    assert c.count("BOOKING_UNVERIFIED") == 5
    assert "ROUTING_UNKNOWN" in c and "SAFETY_STATUS_UNKNOWN" in c
    assert not any(code.startswith("BOOKING_M") for code in c)  # nothing missing/moved
    assert publish_blockers(issues, set())
    assert travel_ready_blockers(issues, {i.fingerprint for i in issues})  # acks never make it travel-ready


def test_no_eta_or_duration_is_ever_emitted():
    n = fixture_import()
    blob = json.dumps([i.model_dump() for i in validate(n.itinerary, ValidationContext(bookings=n.bookings, now=NOW))])
    assert "duration_s" not in blob
    assert not re.search(r"(eta|arrive by|minutes away)", blob, re.I)
    assert not re.search(r"\d+\s*(min|mins|minutes|hr|hrs|hours|mi|miles|km)", blob, re.I)


def test_moved_or_missing_booking_is_critical_and_not_ackable():
    n = fixture_import()
    it = n.itinerary.model_copy(deep=True)
    flight = it.days[6].booking_ids.pop()  # 22:00 flight
    issues = validate(it, ValidationContext(bookings=n.bookings, now=NOW))
    missing = [i for i in issues if i.code == "BOOKING_MISSING"]
    assert missing and missing[0].subject == flight and not missing[0].ackable
    it.days[5].booking_ids.append(flight)
    moved = [i for i in validate(it, ValidationContext(bookings=n.bookings, now=NOW)) if i.code == "BOOKING_MOVED"]
    assert moved and moved[0].severity == "critical" and not moved[0].ackable


def _with_zones(bookings, zone_by_kind):
    return [
        b.model_copy(
            update={"planned_tz": zone_by_kind.get(b.kind, "America/Los_Angeles"), "tz_status": "user_confirmed"}
        )
        for b in bookings
    ]


def test_arizona_advisory_for_tour_needs_ack_and_reports_both_offsets():
    n = fixture_import()
    bookings = _with_zones(n.bookings, {"tour": "America/Phoenix"})
    issues = validate(n.itinerary, ValidationContext(bookings=bookings, now=NOW))
    adv = [i for i in issues if i.code == "TZ_ARIZONA_DST_ADVISORY"]
    assert len(adv) == 2 and all(i.blocking and i.ackable for i in adv)
    assert "UTC-07:00" in adv[0].message and "UTC-06:00" in adv[0].message
    assert "TZ_UNRESOLVED" not in codes(issues)


def test_tz_crossing_reported_when_offsets_differ():
    n = fixture_import()
    bookings = _with_zones(n.bookings, {"tour": "America/Denver", "flight": "America/Los_Angeles"})
    crossing = [
        i for i in validate(n.itinerary, ValidationContext(bookings=bookings, now=NOW)) if i.code == "TZ_CROSSING"
    ]
    assert crossing and crossing[0].subject == "2026-10-27"


def test_invalid_local_time_at_dst_gap():
    it = Itinerary.model_validate(
        {
            "start_date": "2026-03-08",
            "end_date": "2026-03-08",
            "days": [
                {
                    "date": "2026-03-08",
                    "day_index": 1,
                    "stops": [
                        {
                            "stop_key": "a",
                            "place_name": "A",
                            "planned_local_time": "02:30",
                            "time_qualifier": "exact",
                            "planned_tz": "America/Denver",
                            "tz_status": "user_confirmed",
                            "added_by": "manual",
                        }
                    ],
                }
            ],
        }
    )
    issues = validate(it, ValidationContext(bookings=[], now=NOW))
    assert "INVALID_LOCAL_TIME" in codes(issues)


def test_overlap_with_hard_booking_is_not_ackable():
    booking = BookingView(
        id="b1",
        day_date=date(2026, 10, 27),
        kind="tour",
        label="Tour",
        raw_text="08:30 tour",
        planned_local_time="08:30",
        time_qualifier="exact",
        planned_tz="America/Los_Angeles",
        tz_status="user_confirmed",
        status="user_declared",
    )
    it = Itinerary.model_validate(
        {
            "start_date": "2026-10-27",
            "end_date": "2026-10-27",
            "days": [
                {
                    "date": "2026-10-27",
                    "day_index": 1,
                    "booking_ids": ["b1"],
                    "stops": [
                        {
                            "stop_key": "a",
                            "place_name": "View",
                            "planned_local_time": "08:00",
                            "time_qualifier": "exact",
                            "planned_tz": "America/Los_Angeles",
                            "tz_status": "user_confirmed",
                            "duration_min": 45,
                            "added_by": "manual",
                        }
                    ],
                }
            ],
        }
    )
    overlap = [i for i in validate(it, ValidationContext(bookings=[booking], now=NOW)) if i.code == "TIME_OVERLAP"]
    assert overlap and overlap[0].blocking and not overlap[0].ackable


# Synthetic test data only: provider, URL and places below are invented and describe nothing real.
SYNTHETIC_PLACE = "Synthetic Place A"


def _envelope(**kw):
    base = dict(
        fact_id="f1",
        provider="SYNTHETIC-TEST-PROVIDER",
        source_type="government_agency",
        source_url="https://example.invalid/synthetic-fact",
        checked_at=NOW - timedelta(days=1),
        expires_at=NOW + timedelta(days=30),
        timezone="UTC",
        confidence=0.9,
        verification_status="verified",
        value_status="known",
    )
    base.update(kw)
    return FactEnvelope(**base)


def _one_stop_trip(place=SYNTHETIC_PLACE):
    return Itinerary.model_validate(
        {
            "start_date": "2026-10-23",
            "end_date": "2026-10-23",
            "days": [
                {
                    "date": "2026-10-23",
                    "day_index": 1,
                    "stops": [{"stop_key": "a", "place_name": place, "added_by": "import"}],
                }
            ],
        }
    )


def test_profile_conflict_only_with_verified_unexpired_fact():
    from app.engine.validators import ProfileView

    dog = ProfileView(id="p", label="Dog", is_pet=True, mobility_needs=(), allergies=(), diet=())
    no_pets = PlaceSuitabilityFact(
        envelope=_envelope(), place_ref=SYNTHETIC_PLACE, fact_key="pets_allowed", value=False
    )
    ctx = ValidationContext(bookings=[], now=NOW, profiles=[dog], place_facts=[no_pets])
    assert "PROFILE_PET_CONFLICT" in codes(validate(_one_stop_trip(), ctx))
    for stale in (
        _envelope(verification_status="unverified"),
        _envelope(checked_at=NOW - timedelta(days=60), expires_at=NOW - timedelta(days=1)),
    ):
        fact = PlaceSuitabilityFact(envelope=stale, place_ref=SYNTHETIC_PLACE, fact_key="pets_allowed", value=False)
        c = codes(
            validate(_one_stop_trip(), ValidationContext(bookings=[], now=NOW, profiles=[dog], place_facts=[fact]))
        )
        assert "PROFILE_PET_CONFLICT" not in c and "PROFILE_FACT_UNKNOWN" in c
    # no fact at all -> unknown, never "allowed"
    c = codes(validate(_one_stop_trip(), ValidationContext(bookings=[], now=NOW, profiles=[dog])))
    assert "PROFILE_FACT_UNKNOWN" in c and "PROFILE_PET_CONFLICT" not in c


class FakeRouting:
    name = "fake-test-routing"

    def __init__(self, known: bool, expired: bool = False) -> None:
        self.known, self.expired = known, expired

    def get_leg(self, origin_ref, destination_ref, depart_at):
        if not self.known:
            return None
        window = (
            {"checked_at": NOW - timedelta(hours=30), "expires_at": NOW - timedelta(hours=10)}
            if self.expired
            else {"checked_at": NOW - timedelta(hours=1), "expires_at": NOW + timedelta(hours=6)}
        )
        env = _envelope(source_type="routing_provider", **window)
        return RouteLegFact(envelope=env, origin_ref=origin_ref, destination_ref=destination_ref, duration_s=1800)


def test_routing_unknown_or_expired_is_flagged_known_is_not():
    two = Itinerary.model_validate(
        {
            "start_date": "2026-10-23",
            "end_date": "2026-10-23",
            "days": [
                {
                    "date": "2026-10-23",
                    "day_index": 1,
                    "stops": [
                        {"stop_key": "a", "place_name": "A", "added_by": "import"},
                        {"stop_key": "b", "place_name": "B", "added_by": "import"},
                    ],
                }
            ],
        }
    )
    assert "ROUTING_UNKNOWN" in codes(validate(two, ValidationContext(bookings=[], now=NOW)))
    assert "ROUTING_UNKNOWN" in codes(
        validate(two, ValidationContext(bookings=[], now=NOW, routing=FakeRouting(True, expired=True)))
    )
    assert "ROUTING_UNKNOWN" not in codes(
        validate(two, ValidationContext(bookings=[], now=NOW, routing=FakeRouting(True)))
    )


def test_travel_ready_requires_every_unknown_resolved():
    it = _one_stop_trip()
    it.days[0].stops[0].place_status = "verified"
    it.days[0].stops[0].verified_fact_id = "synthetic-fact-1"
    it.days[0].stops[0].place_id = "synthetic-place-1"
    ref = PlaceRefView(status="active", canonical_name=SYNTHETIC_PLACE, merged_into_id=None)
    full = ValidationContext(
        bookings=[], now=NOW, routing=FakeRouting(True), live_intel_connected=True, places={"synthetic-place-1": ref}
    )
    assert travel_ready_blockers(validate(it, full), set()) == []
    # In M1 live intel is never connected, so Travel-Ready is unreachable
    m1 = ValidationContext(bookings=[], now=NOW, routing=FakeRouting(True))
    assert travel_ready_blockers(validate(it, m1), set())


def test_route_leg_contract_rejects_values_when_unknown():
    with pytest.raises(ValueError):
        RouteLegFact(envelope=_envelope(value_status="unknown"), origin_ref="a", destination_ref="b", duration_s=60)
    with pytest.raises(ValueError):
        RouteLegFact(envelope=_envelope(), origin_ref="a", destination_ref="b")
    with pytest.raises(ValueError):
        _envelope(expires_at=NOW - timedelta(days=5))


# --- ops ----------------------------------------------------------------------------------------
def test_ops_schema_rejects_fact_fields_and_unknown_ops():
    for bad in (
        [{"op": "add_stop", "day_date": "2026-10-23", "place_name": "X", "duration_s": 600}],
        [{"op": "add_stop", "day_date": "2026-10-23", "place_name": "X", "lat": 1.0}],
        [{"op": "approve"}],
        [{"op": "remove_booking", "booking_id": "x"}],
        [{"op": "set_time", "stop_key": "a", "planned_local_time": "25:00"}],
    ):
        with pytest.raises(ValueError):
            parse_ops(bad)


def test_proposer_permissions():
    it = fixture_import().itinerary
    key = it.days[2].stops[0].stop_key
    for origin in ("mock_ai", "rule_parser"):
        with pytest.raises(OpError) as err:
            apply_ops(it, parse_ops([{"op": "set_timezone", "stop_key": key, "iana_zone": "America/Denver"}]), origin)
        assert err.value.code == "PROPOSER_FORBIDDEN_OP"
    with pytest.raises(OpError):
        apply_ops(it, parse_ops([{"op": "set_time", "stop_key": key, "planned_local_time": "10:00"}]), "mock_ai")
    out = apply_ops(it, parse_ops([{"op": "set_timezone", "stop_key": key, "iana_zone": "America/Denver"}]), "manual")
    assert out.days[2].stops[0].tz_status == "user_confirmed"
    assert it.days[2].stops[0].planned_tz is None  # input untouched


def test_invalid_timezone_rejected():
    it = fixture_import().itinerary
    with pytest.raises(OpError) as err:
        apply_ops(
            it,
            parse_ops([{"op": "set_timezone", "stop_key": it.days[0].stops[0].stop_key, "iana_zone": "Mars/Olympus"}]),
            "manual",
        )
    assert err.value.code == "INVALID_TIMEZONE"


op_strategy = st.one_of(
    st.builds(
        lambda d, n: {"op": "add_stop", "day_date": f"2026-10-{d}", "place_name": n},
        st.integers(21, 27),
        st.sampled_from(["Lake", "View", "Diner"]),
    ),
    st.builds(lambda i: {"op": "remove_stop", "stop_key": f"__idx{i}"}, st.integers(0, 25)),
    st.builds(
        lambda i, d: {"op": "move_stop", "stop_key": f"__idx{i}", "to_day_date": f"2026-10-{d}"},
        st.integers(0, 25),
        st.integers(21, 27),
    ),
    st.builds(
        lambda i, t: {"op": "set_time", "stop_key": f"__idx{i}", "planned_local_time": t},
        st.integers(0, 25),
        st.sampled_from(["07:00", "12:30", "23:59"]),
    ),
    st.builds(
        lambda d, x: {"op": "set_overnight", "day_date": f"2026-10-{d}", "label": x},
        st.integers(21, 27),
        st.sampled_from([None, "Kanab"]),
    ),
)


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(op_strategy, min_size=1, max_size=12), st.sampled_from(["manual", "rule_parser", "mock_ai"]))
def test_property_no_op_sequence_changes_hard_bookings(raw_ops, origin):
    n = fixture_import()
    it = n.itinerary
    for raw in raw_ops:
        if "stop_key" in raw and raw["stop_key"].startswith("__idx"):
            keys = [s.stop_key for d in it.days for s in d.stops]
            if not keys:
                continue
            raw = {**raw, "stop_key": keys[int(raw["stop_key"][5:]) % len(keys)]}
        try:
            it = apply_ops(it, parse_ops([raw]), origin)
        except OpError:
            continue
    assert [d.booking_ids for d in it.days] == [d.booking_ids for d in n.itinerary.days]
    issues = validate(it, ValidationContext(bookings=n.bookings, now=NOW))
    assert not {"BOOKING_MISSING", "BOOKING_MOVED", "BOOKING_DUPLICATED"} & set(codes(issues))


# --- diff ---------------------------------------------------------------------------------------
def test_diff_is_human_readable_and_names_locked_bookings():
    n = fixture_import()
    it = n.itinerary
    hb = next(s for s in it.days[6].stops if s.place_name == "Horseshoe Bend")
    after = apply_ops(it, parse_ops([{"op": "remove_stop", "stop_key": hb.stop_key}]), "manual")
    d = diff_itineraries(it, after, n.bookings)
    assert d["lines"] == [
        "Day 7 (2026-10-27): removed Horseshoe Bend; "
        "unchanged fixed time (user-declared): 08:30 (zone unknown) tour reporting time; "
        "unchanged fixed time (user-declared): ~09:00 (zone unknown) Lower Antelope Canyon tour; "
        "unchanged fixed time (user-declared): 22:00 (zone unknown) flight"
    ]
    assert diff_itineraries(it, it, n.bookings)["lines"] == ["No changes."]
