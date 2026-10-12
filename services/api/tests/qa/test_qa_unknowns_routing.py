"""QA: unknown handling. No ETA / drive time / opening hours / safety status may appear as a value
for the fixture, and a routing outage (None, exception, stale, unverified, mismatched) is always
reported as unknown, never guessed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from app.live_intel.contracts import (
    ClosureAlertFact,
    FactEnvelope,
    PermitRequirementFact,
    RouteLegFact,
    TravelAlert,
)
from tests.conftest import Api

from ._util import (
    FLIGHT_DAY,
    LA,
    QA_DURATION_S,
    ExpiredRouting,
    KnownRouting,
    LiveFetchRouting,
    RaisingRouting,
    T,
    UnknownLegRouting,
    UnverifiedRouting,
    WrongPairRouting,
    ack_all,
    confirm_all_tz,
    envelope,
    fact_violations,
    fixture_zone,
    fresh_client,
    get_version,
    grant,
    import_fixture,
    issues,
    new_draft,
    ops,
    publish,
    validation,
)


# --- no fact values anywhere in fixture responses -----------------------------------------------
def _collect_fixture_responses(api: Api) -> list[tuple[str, object]]:
    out: list[tuple[str, object]] = []

    def keep(label, r):
        assert r.status_code < 500, (label, r.text)
        if r.content:
            out.append((label, r.json()))
        return r

    trip = import_fixture(api)
    tid = trip["id"]
    keep("import", api.post("/v1/trips/import-pilot-fixture", key="qa-unknown-import"))
    keep("trip", api.get(T(tid)))
    keep("bookings", api.get(f"{T(tid)}/bookings"))
    keep("raw", api.get(f"{T(tid)}/raw-imports"))
    vid = keep("draft", api.post(f"{T(tid)}/versions", json={"base_version_id": trip["imported_version_id"]})).json()[
        "id"
    ]
    keep("validation-v1", api.get(f"{T(tid)}/versions/{trip['imported_version_id']}/validation"))
    keep(
        "traveler",
        api.post(
            f"{T(tid)}/travelers",
            json={
                "label": "Dog",
                "is_pet": True,
                "pet_species": "dog",
                "mobility_needs": ["wheelchair"],
                "allergies": ["peanut"],
            },
        ),
    )
    assert grant(api, tid, "ai_edit_proposals").status_code == 201
    rev = get_version(api, tid, vid)["revision"]
    for proposer, text in [("rule", "skip Hoover Dam"), ("ai", "can we skip Valley of Fire State Park")]:
        keep(
            f"proposal-{proposer}",
            api.post(
                f"{T(tid)}/versions/{vid}/proposals",
                json={"text": text, "proposer": proposer, "expected_revision": rev},
            ),
        )
    keep(
        "ops",
        ops(api, tid, vid, [{"op": "move_stop", "stop_key": "2026-10-22-i2", "to_day_date": "2026-10-23"}]),
    )
    keep("diff", api.get(f"{T(tid)}/versions/{vid}/diff"))
    confirm_all_tz(api, tid, fixture_zone)
    keep("validation-draft", api.get(f"{T(tid)}/versions/{vid}/validation"))
    ack_all(api, tid, vid)
    keep("publish", publish(api, tid, vid))
    keep("version", api.get(f"{T(tid)}/versions/{vid}"))
    keep("versions", api.get(f"{T(tid)}/versions"))
    keep("audit", api.get(f"{T(tid)}/audit"))
    keep("legacy-pilot", api.client.get("/v1/trips/pilot"))
    keep("legacy-validation", api.client.get("/v1/trips/pilot/validation"))
    keep("health", api.client.get("/health"))
    keep("emergency", api.client.get("/v1/emergency/us"))
    return out


def test_no_eta_hours_or_safety_values_in_any_fixture_response(api):
    responses = _collect_fixture_responses(api)
    violations = [f"{label}: {v}" for label, body in responses for v in fact_violations(body)]
    assert violations == []


def test_safety_and_live_intel_reported_unknown(api, imported, draft):
    report = validation(api, imported["id"], draft["id"])
    safety = issues(report, "SAFETY_STATUS_UNKNOWN")
    assert len(safety) == 1 and safety[0]["blocks_travel_ready"] and "unknown" in safety[0]["message"]
    assert report["travel_ready"] is False
    health = api.client.get("/health").json()
    assert health["live_services"] is False and health["routing_provider"] == "none"


# --- routing outages ----------------------------------------------------------------------------
OUTAGES = [
    (RaisingRouting, "error"),
    (UnknownLegRouting, None),
    (ExpiredRouting, None),
    (UnverifiedRouting, None),
    (WrongPairRouting, None),
]


@pytest.mark.parametrize(("provider_cls", "why"), OUTAGES, ids=[c.__name__ for c, _ in OUTAGES])
def test_routing_outage_degrades_to_unknown(provider_cls, why):
    with fresh_client(routing=provider_cls(), raise_server_exceptions=False) as client:
        api = Api(client, "outage-user")
        trip = import_fixture(api)
        tid = trip["id"]
        d = new_draft(api, tid, trip["imported_version_id"])
        r = api.get(f"{T(tid)}/versions/{d['id']}/validation")
        assert r.status_code == 200, r.text
        report = r.json()
        legs = issues(report, "ROUTING_UNKNOWN")
        assert legs, "every leg must be unknown during an outage"
        assert all(i["blocking"] and provider_cls.name in i["message"] and "unknown" in i["message"] for i in legs)
        if why:
            assert all(why in i["message"] for i in legs)
        assert any(i["subject"] == FLIGHT_DAY for i in issues(report, "BUFFER_BEFORE_BOOKING_UNKNOWN"))
        assert str(QA_DURATION_S) not in r.text
        assert fact_violations(report) == []
        # Writes keep working and stay consistent during the outage.
        w = ops(api, tid, d["id"], [{"op": "set_note", "day_date": FLIGHT_DAY, "text": "outage"}])
        assert w.status_code == 200, w.text
        assert issues(w.json()["validation"], "ROUTING_UNKNOWN")
        assert report["travel_ready"] is False


def test_routing_outage_cannot_publish_travel_ready():
    with fresh_client(routing=RaisingRouting()) as client:
        api = Api(client, "outage-user")
        trip = import_fixture(api)
        tid = trip["id"]
        d = new_draft(api, tid, trip["imported_version_id"])
        assert publish(api, tid, d["id"]).status_code == 409
        confirm_all_tz(api, tid, fixture_zone)
        ack_all(api, tid, d["id"])
        r = publish(api, tid, d["id"])
        assert r.status_code == 200, r.text
        assert r.json()["version"]["status"] == "published_unverified"


class _FlakyRouting:
    """Answers verified legs for some pairs and raises for others (partial outage)."""

    name = "qa-flaky"

    def __init__(self) -> None:
        self.calls = 0

    def get_leg(self, origin_ref, destination_ref, depart_at):
        self.calls += 1
        if "airport" in destination_ref.lower():
            raise TimeoutError("simulated timeout")
        return KnownRouting().get_leg(origin_ref, destination_ref, depart_at)


def test_partial_routing_outage_flags_exactly_the_failed_legs():
    provider = _FlakyRouting()
    with fresh_client(routing=provider) as client:
        api = Api(client, "flaky-user")
        trip = import_fixture(api)
        report = validation(api, trip["id"], trip["imported_version_id"])
        legs = issues(report, "ROUTING_UNKNOWN")
        assert legs and all("airport" in i["subject"].split("|")[2].lower() for i in legs)
        assert f"{FLIGHT_DAY}|Lower Antelope Canyon|Las Vegas airport" in {i["subject"] for i in legs}
        assert provider.calls > 0
        assert str(QA_DURATION_S) not in str(report)


class _LowConfidenceRouting:
    name = "qa-low-confidence"

    def get_leg(self, origin_ref, destination_ref, depart_at):
        env = envelope().model_copy(update={"confidence": 0.1})
        return RouteLegFact(envelope=env, origin_ref=origin_ref, destination_ref=destination_ref, duration_s=60)


class _WrongSourceRouting:
    name = "qa-wrong-source"

    def get_leg(self, origin_ref, destination_ref, depart_at):
        env = envelope().model_copy(update={"source_type": "user_provided"})
        return RouteLegFact(envelope=env, origin_ref=origin_ref, destination_ref=destination_ref, duration_s=60)


@pytest.mark.parametrize("provider_cls", [_LowConfidenceRouting, _WrongSourceRouting])
def test_low_quality_route_facts_are_unknown(provider_cls):
    with fresh_client(routing=provider_cls()) as client:
        api = Api(client, "lq-user")
        trip = import_fixture(api)
        report = validation(api, trip["id"], trip["imported_version_id"])
        assert issues(report, "ROUTING_UNKNOWN")


def test_known_routing_never_leaks_duration():
    with fresh_client(routing=KnownRouting()) as client:
        api = Api(client, "known-user")
        trip = import_fixture(api)
        r = api.get(f"{T(trip['id'])}/versions/{trip['imported_version_id']}/validation")
        assert issues(r.json(), "ROUTING_UNKNOWN") == []
        assert str(QA_DURATION_S) not in r.text and "72 min" not in r.text


def test_live_fetched_verified_leg_is_accepted():
    with fresh_client(routing=LiveFetchRouting()) as client:
        api = Api(client, "live-user")
        trip = import_fixture(api)
        report = validation(api, trip["id"], trip["imported_version_id"])
        assert issues(report, "ROUTING_UNKNOWN") == []


def test_buffer_still_unknown_with_verified_routing_but_untimed_stops():
    with fresh_client(routing=KnownRouting()) as client:
        api = Api(client, "known-user")
        trip = import_fixture(api)
        report = validation(api, trip["id"], trip["imported_version_id"])
        assert any(i["subject"] == FLIGHT_DAY for i in issues(report, "BUFFER_BEFORE_BOOKING_UNKNOWN"))


# --- CR-003 contracts: unknown means no value ---------------------------------------------------
_now = datetime(2026, 10, 12, tzinfo=UTC)


def _env(value_status="known", **kw):
    base = dict(
        fact_id="f",
        provider="p",
        source_type="routing_provider",
        source_url="https://qa.invalid/fact",
        checked_at=_now,
        expires_at=_now + timedelta(hours=1),
        timezone=LA,
        confidence=0.9,
        verification_status="verified",
        value_status=value_status,
    )
    base.update(kw)
    return FactEnvelope(**base)


@settings(max_examples=200, deadline=None)
@given(
    value_status=st.sampled_from(["known", "unknown"]),
    duration=st.one_of(st.none(), st.integers(0, 10**6)),
    distance=st.one_of(st.none(), st.integers(0, 10**7)),
)
def test_property_route_leg_unknown_carries_no_value(value_status, duration, distance):
    try:
        leg = RouteLegFact(
            envelope=_env(value_status), origin_ref="a", destination_ref="b", duration_s=duration, distance_m=distance
        )
    except ValidationError:
        assert (value_status == "unknown" and (duration is not None or distance is not None)) or (
            value_status == "known" and duration is None
        )
        return
    if leg.envelope.value_status == "unknown":
        assert leg.duration_s is None and leg.distance_m is None
    else:
        assert leg.duration_s is not None


@settings(max_examples=100, deadline=None)
@given(delta_s=st.integers(-(10**6), 10**6))
def test_property_fact_expiry_must_follow_check(delta_s):
    if delta_s <= 0:
        with pytest.raises(ValidationError):
            _env(expires_at=_now + timedelta(seconds=delta_s))
    else:
        assert _env(expires_at=_now + timedelta(seconds=delta_s)).expires_at > _now


def test_naive_fact_timestamps_rejected():
    with pytest.raises(ValidationError):
        _env(checked_at=datetime(2026, 10, 12), expires_at=datetime(2026, 10, 13))


def test_closure_and_permit_unknown_are_first_class():
    c = ClosureAlertFact(
        envelope=_env("unknown", source_type="park_service"), place_ref="The Narrows", status="unknown"
    )
    assert c.status == "unknown"
    p = PermitRequirementFact(
        envelope=_env("unknown", source_type="tribal_authority"), place_ref="x", permit_required="unknown"
    )
    assert p.permit_required == "unknown"
    with pytest.raises(ValidationError):
        ClosureAlertFact(envelope=_env(), place_ref="x", status="probably_open")


def test_travel_alert_always_requires_user_decision():
    with pytest.raises(ValidationError):
        TravelAlert(
            alert_id="a",
            trip_id="t",
            version_id="v",
            created_at=_now,
            severity="critical",
            affected_refs=["The Narrows"],
            facts=["f"],
            requires_user_decision=False,
        )
