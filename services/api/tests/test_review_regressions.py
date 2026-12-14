"""Regression tests for findings from the independent M1 review and data-verification audit."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app import clock
from app.config import Settings, load_settings
from app.engine.content import BookingView, Itinerary, Stop
from app.engine.validators import ValidationContext, publish_blockers, validate
from app.live_intel import contracts as li
from app.models import IdempotencyRecord
from app.proposers import rule_parser
from tests.test_api_m1 import T, _resolve_all, grant, publish

NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)
DAY = date(2026, 10, 27)


def _booking(time="12:00", zone="America/Los_Angeles", kind="other"):
    return BookingView(
        id="bk",
        day_date=DAY,
        kind=kind,
        label="Synthetic fixed time",
        raw_text=f"{time} x",
        planned_local_time=time,
        time_qualifier="exact",
        planned_tz=zone,
        tz_status="user_confirmed",
        status="user_declared",
    )


def _day(stops):
    return Itinerary.model_validate(
        {
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "days": [{"date": DAY.isoformat(), "day_index": 1, "booking_ids": ["bk"], "stops": stops}],
        }
    )


def _stop(key, t, dur=None, zone="America/Los_Angeles"):
    return {
        "stop_key": key,
        "place_name": key.upper(),
        "planned_local_time": t,
        "time_qualifier": "exact",
        "planned_tz": zone,
        "tz_status": "user_confirmed",
        "duration_min": dur,
        "added_by": "manual",
    }


def _codes(issues):
    return [(i.code, i.subject) for i in issues]


# --- H1: overlap with hard bookings ------------------------------------------------------------------
def test_long_stop_running_through_booking_is_flagged_even_if_not_adjacent():
    it = _day([_stop("a", "09:00", 600), _stop("b", "10:00", 30)])
    issues = validate(it, ValidationContext(bookings=[_booking("12:00")], now=NOW))
    hard = [i for i in issues if i.code == "TIME_OVERLAP" and "bk" in i.subject]
    assert hard and all(not i.ackable for i in hard)


def test_stop_at_same_time_as_booking_is_unackable_overlap():
    it = _day([_stop("c", "12:00", 120)])
    issues = validate(it, ValidationContext(bookings=[_booking("12:00")], now=NOW))
    same = [i for i in issues if i.code == "TIME_OVERLAP"]
    assert same and not same[0].ackable and same[0] in publish_blockers(issues, {i.fingerprint for i in issues})


def test_stop_after_booking_with_unknown_end_needs_ack():
    it = _day([_stop("c", "12:30", 30)])
    issues = validate(it, ValidationContext(bookings=[_booking("12:00")], now=NOW))
    assert ("TIME_AFTER_BOOKING_UNKNOWN", "bk|c") in _codes(issues)


# --- M1: acknowledgements lapse when the underlying values change -------------------------------------
def test_overlap_fingerprint_changes_with_duration():
    def fp(dur):
        return next(
            i.fingerprint
            for i in validate(
                _day([_stop("a", "09:00", dur), _stop("b", "10:00")]), ValidationContext(bookings=[], now=NOW)
            )
            if i.code == "TIME_OVERLAP"
        )

    assert fp(90) != fp(600)


# --- M4: Arizona advisory cannot be bypassed by aliases or booking kind --------------------------------
@pytest.mark.parametrize("zone", ["America/Phoenix", "US/Arizona", "MST", "America/Creston"])
def test_arizona_advisory_covers_aliases_and_any_kind(zone):
    issues = validate(_day([]), ValidationContext(bookings=[_booking("09:00", zone, kind="other")], now=NOW))
    adv = [i for i in issues if i.code == "TZ_ARIZONA_DST_ADVISORY"]
    assert adv and adv[0].blocking and adv[0].ackable


def test_arizona_advisory_on_timed_stop_is_warning():
    issues = validate(_day([_stop("s", "08:00", zone="America/Phoenix")]), ValidationContext(bookings=[], now=NOW))
    adv = [i for i in issues if i.code == "TZ_ARIZONA_DST_ADVISORY" and i.subject == "s"]
    assert adv and not adv[0].blocking


@pytest.mark.parametrize("zone", ["America/Denver", "Navajo", "US/Mountain"])
def test_mountain_dst_booking_gets_advisory_while_clocks_differ(zone):
    # Regression: a Page-area tour wrongly confirmed as Mountain time must still prompt a check.
    issues = validate(_day([]), ValidationContext(bookings=[_booking("09:00", zone, "other")], now=NOW))
    assert "TZ_ARIZONA_DST_ADVISORY" in [i.code for i in issues]


def test_no_arizona_advisory_when_clocks_agree_in_winter():
    winter = BookingView(**{**_booking("09:00", "America/Denver").model_dump(), "day_date": date(2026, 12, 1)})
    it = Itinerary.model_validate(
        {
            "start_date": "2026-12-01",
            "end_date": "2026-12-01",
            "days": [{"date": "2026-12-01", "day_index": 1, "booking_ids": ["bk"], "stops": []}],
        }
    )
    issues = validate(it, ValidationContext(bookings=[winter], now=NOW))
    assert "TZ_ARIZONA_DST_ADVISORY" not in [i.code for i in issues]


def test_los_angeles_booking_gets_no_arizona_advisory():
    issues = validate(_day([]), ValidationContext(bookings=[_booking("09:00")], now=NOW))
    assert "TZ_ARIZONA_DST_ADVISORY" not in [i.code for i in issues]


@pytest.mark.parametrize(("dur", "why"), [(None, "duration is unknown"), (59, "travel time to it is unknown")])
def test_timed_stop_before_fixed_time_needs_ack(dur, why):
    issues = validate(_day([_stop("s", "11:00", dur)]), ValidationContext(bookings=[_booking("12:00")], now=NOW))
    before = [i for i in issues if i.code == "TIME_BEFORE_BOOKING_UNKNOWN"]
    assert before and before[0].blocking and why in before[0].message


# --- routing robustness ------------------------------------------------------------------------------
class ExplodingRouting:
    name = "exploding"

    def get_leg(self, *a):
        raise TimeoutError("provider down")


class MismatchedRouting:
    name = "mismatched"

    def get_leg(self, origin, dest, depart_at):
        env = li.FactEnvelope(
            fact_id="x",
            provider="SYNTHETIC",
            source_type="routing_provider",
            source_url="https://example.invalid/r",
            checked_at=NOW - timedelta(hours=1),
            expires_at=NOW + timedelta(hours=1),
            timezone="UTC",
            confidence=0.95,
            verification_status="verified",
            value_status="known",
        )
        return li.RouteLegFact(envelope=env, origin_ref="Somewhere else", destination_ref=dest, duration_s=60)


@pytest.mark.parametrize("routing", [ExplodingRouting(), MismatchedRouting()])
def test_routing_errors_and_mismatched_legs_are_unknown(routing):
    it = _day([_stop("a", "08:00"), _stop("b", "09:00")])
    issues = validate(it, ValidationContext(bookings=[], now=NOW, routing=routing))
    assert "ROUTING_UNKNOWN" in [i.code for i in issues]


# --- M3: rule parser never raises ---------------------------------------------------------------------
def test_move_relative_to_itself_is_unparsed_not_500(api, imported, draft):
    r = api.post(
        f"{T(imported)}/versions/{draft['id']}/proposals",
        json={"text": "move Hoover Dam before Hoover Dam", "expected_revision": 1},
    )
    assert r.status_code == 201 and r.json()["status"] == "no_changes"


def test_parser_self_reference_unit():
    it = _day([_stop("a", "08:00")])
    assert rule_parser.parse(it, "move A before A").status == "unparsed"


# --- M5: dev auth is never the default ----------------------------------------------------------------
def test_dev_auth_refused_without_explicit_dev_env(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("AUTH_MODE", raising=False)
    with pytest.raises(RuntimeError, match="AUTH_MODE=dev"):
        load_settings()
    monkeypatch.setenv("APP_ENV", "staging")
    with pytest.raises(RuntimeError, match="AUTH_MODE=dev is only allowed"):  # not the later mock-AI refusal
        load_settings()
    assert (
        Settings(app_env="production", database_url="x", auth_mode="dev", ai_provider="mock").dev_auth_allowed is False
    )


# --- M6 / #13 / #14: AI output boundaries -------------------------------------------------------------
def test_ai_cannot_write_notes(api, imported, draft, client):
    from app.engine.ops import OpError, apply_ops, parse_ops

    it = Itinerary.model_validate(api.get(f"{T(imported)}/versions/{draft['id']}").json()["content"])
    with pytest.raises(OpError):
        apply_ops(it, parse_ops([{"op": "set_note", "day_date": "2026-10-23", "text": "Trail is open"}]), "mock_ai")


def test_ai_unparsed_message_is_fixed_template(api, imported, draft):
    grant(api, imported, "ai_edit_proposals")
    p = api.post(
        f"{T(imported)}/versions/{draft['id']}/proposals",
        json={"text": "make it more relaxing", "proposer": "ai", "expected_revision": 1},
    ).json()
    assert p["ops"] == [] and p["messages"] and "could not turn this into supported edits" in p["messages"][0]


def test_ai_added_place_blocks_until_user_confirms(api, imported, draft):
    grant(api, imported, "ai_edit_proposals")
    p = api.post(
        f"{T(imported)}/versions/{draft['id']}/proposals",
        json={"text": "add Synthetic Viewpoint to day 2", "proposer": "ai", "expected_revision": 1},
    ).json()
    assert p["status"] == "pending"
    assert api.post(f"{T(imported)}/proposals/{p['id']}/apply", json={"expected_revision": 1}).status_code == 200
    val = api.get(f"{T(imported)}/versions/{draft['id']}/validation").json()
    ai_place = [i for i in val["issues"] if i["code"] == "AI_ADDED_PLACE_UNCONFIRMED"]
    assert ai_place and ai_place[0]["fingerprint"] in val["publish_blockers"]
    bad = api.post(
        f"{T(imported)}/versions/{draft['id']}/acknowledgements",
        json={"fingerprints": [ai_place[0]["fingerprint"]], "resolution": "acknowledged"},
    )
    assert bad.status_code == 422
    ok = api.post(
        f"{T(imported)}/versions/{draft['id']}/acknowledgements",
        json={"fingerprints": [ai_place[0]["fingerprint"]], "resolution": "place_confirmed_by_user"},
    )
    assert ok.status_code == 200


def test_revoking_consent_rejects_pending_ai_proposals(api, imported, draft):
    grant(api, imported, "ai_edit_proposals")
    p = api.post(
        f"{T(imported)}/versions/{draft['id']}/proposals",
        json={"text": "skip Hoover Dam", "proposer": "ai", "expected_revision": 1},
    ).json()
    api.delete(f"{T(imported)}/consents/ai_edit_proposals")
    r = api.post(f"{T(imported)}/proposals/{p['id']}/apply", json={"expected_revision": 1})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PROPOSAL_NOT_PENDING"


# --- H2: booking changes after publish mark the published version stale --------------------------------
def test_confirmed_fixed_time_cannot_change_after_publish_and_approval_keeps_snapshot(api, imported, draft):
    _resolve_all(api, imported, draft["id"])
    assert publish(api, imported, draft["id"]).status_code == 200
    assert api.get(T(imported)).json()["published_version_stale"] is False
    b = api.get(f"{T(imported)}/bookings").json()[0]
    r = api.post(
        f"{T(imported)}/bookings/{b['id']}/timezone",
        json={"iana_zone": "America/Denver", "expected_revision": b["revision"], "confirm": True},
    )
    # A confirmed clock cannot be silently changed under an approved plan.
    assert r.status_code == 409 and r.json()["detail"]["code"] == "BOOKING_ALREADY_CONFIRMED"
    assert api.get(T(imported)).json()["published_version_stale"] is False
    approved = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    assert approved["stale_since_approval"] is False
    snap = approved["approval"]["bookings_snapshot"]
    assert {x["id"]: x["planned_tz"] for x in snap}[b["id"]] == b["planned_tz"]


# --- M2: stored idempotent responses are purged with the data ------------------------------------------
def test_trip_delete_purges_idempotency_responses(api, imported, database):
    api.post(f"{T(imported)}/travelers", json={"label": "Kid", "allergies": ["synthetic-allergen"]}, key="purge-key-1")
    api.delete(T(imported))
    with database.sessionmaker() as s:
        assert not [r for r in s.scalars(select(IdempotencyRecord)) if "synthetic-allergen" in str(r.response)]
    r = api.post(
        f"{T(imported)}/travelers", json={"label": "Kid", "allergies": ["synthetic-allergen"]}, key="purge-key-1"
    )
    assert r.status_code == 404


def test_traveler_delete_purges_its_stored_responses(api, imported, database):
    t = api.post(f"{T(imported)}/travelers", json={"label": "Kid", "allergies": ["synthetic-allergen"]}).json()
    api.delete(f"{T(imported)}/travelers/{t['id']}")
    with database.sessionmaker() as s:
        assert not [r for r in s.scalars(select(IdempotencyRecord)) if "synthetic-allergen" in str(r.response)]


def test_idempotency_records_expire(api, imported, database):
    body = {"label": "A"}
    api.post(f"{T(imported)}/travelers", json=body, key="expiring-key-1")
    with database.sessionmaker() as s:
        rec = s.scalars(select(IdempotencyRecord).where(IdempotencyRecord.key == "expiring-key-1")).one()
        rec.created_at = clock.utcnow() - timedelta(days=2)
        s.commit()
    r = api.post(f"{T(imported)}/travelers", json=body, key="expiring-key-1")
    assert r.status_code == 201 and r.headers.get("Idempotent-Replay") is None


# --- timestamps carry offsets --------------------------------------------------------------------------
def test_timestamps_are_iso8601_with_offset(api, imported):
    v = api.get(f"{T(imported)}/versions/{imported['imported_version_id']}").json()
    assert v["created_at"].endswith("+00:00")


# --- CR-003 contracts ----------------------------------------------------------------------------------
def env(**kw):
    base = dict(
        fact_id="f",
        provider="SYNTHETIC",
        source_type="government_agency",
        source_url="https://example.invalid/f",
        checked_at=NOW - timedelta(hours=1),
        expires_at=NOW + timedelta(hours=2),
        timezone="UTC",
        confidence=0.9,
        verification_status="verified",
        value_status="known",
    )
    base.update(kw)
    return li.FactEnvelope(**base)


UNKNOWN = dict(value_status="unknown", verification_status="unverified")


@pytest.mark.parametrize(
    ("cls", "kwargs"),
    [
        (li.ClosureAlertFact, {"place_ref": "p", "status": "open"}),
        (li.RoadConditionFact, {"segment_ref": "s", "condition": "normal"}),
        (li.PermitRequirementFact, {"place_ref": "p", "permit_required": "no"}),
        (li.OperatingHoursFact, {"place_ref": "p", "on_date": DAY, "opens_local": "08:00", "closes_local": "17:00"}),
        (li.PlaceSuitabilityFact, {"place_ref": "p", "fact_key": "pets_allowed", "value": True}),
        (li.WeatherForecastFact, {"place_ref": "p", "valid_from": NOW, "valid_to": NOW, "summary": "Sunny"}),
        (li.RouteLegFact, {"origin_ref": "a", "destination_ref": "b", "duration_s": 60}),
    ],
)
def test_unknown_facts_cannot_carry_values(cls, kwargs):
    with pytest.raises(ValueError):
        cls(envelope=env(**UNKNOWN), **kwargs)
    cls(envelope=env(), **kwargs)  # the same payload is fine when known


@pytest.mark.parametrize(
    ("cls", "kwargs"),
    [
        (li.ClosureAlertFact, {"place_ref": "p"}),
        (li.OperatingHoursFact, {"place_ref": "p", "on_date": DAY, "opens_local": "08:00"}),
        (li.PermitRequirementFact, {"place_ref": "p"}),
    ],
)
def test_known_facts_require_values(cls, kwargs):
    with pytest.raises(ValueError):
        cls(envelope=env(), **kwargs)


def test_envelope_provenance_rules():
    with pytest.raises(ValueError):
        env(source_url=None)
    with pytest.raises(ValueError):
        env(source_type="user_provided")
    with pytest.raises(ValueError):
        env(timezone="Mars/Olympus")
    env(source_type="user_provided", verification_status="unverified", source_url=None)
    with pytest.raises(ValueError):  # route legs may not be cached for days
        li.RouteLegFact(
            envelope=env(expires_at=NOW + timedelta(days=3)), origin_ref="a", destination_ref="b", duration_s=1
        )


def test_verified_place_requires_fact_reference():
    with pytest.raises(ValueError):
        Stop(stop_key="k", place_name="p", place_status="verified", added_by="import")


# --- safety/privacy audit follow-ups -------------------------------------------------------------------
@pytest.mark.usefixtures("no_fake_now")
def test_create_app_refuses_dev_auth_outside_dev(database):
    from app.main import create_app

    with pytest.raises(RuntimeError, match="AUTH_MODE=dev is only allowed"):  # not the later mock-AI refusal
        create_app(Settings(app_env="production", database_url="sqlite://", auth_mode="dev", ai_provider="mock"))


def test_dev_auth_rechecked_per_request(client):
    client.app.state.settings = Settings(
        app_env="production", database_url="sqlite://", auth_mode="dev", ai_provider="mock"
    )
    r = client.get("/v1/trips", headers={"X-Dev-User": "alice"})
    assert r.status_code == 503


def test_retention_purge(api, imported, draft, database):
    from app.models import AuditEvent, EditProposal
    from app.retention import REDACTED, purge_expired

    p = api.post(
        f"{T(imported)}/versions/{draft['id']}/proposals", json={"text": "skip Hoover Dam", "expected_revision": 1}
    )
    api.post(f"{T(imported)}/proposals/{p.json()['id']}/reject")
    later = clock.utcnow() + timedelta(days=401)
    with database.sessionmaker() as s:
        result = purge_expired(s, later)
        assert result["idempotency_deleted"] >= 1 and result["proposal_text_redacted"] == 1
        assert s.scalars(select(EditProposal)).one().input_text == REDACTED
        assert s.scalars(select(AuditEvent)).all() == []
        assert s.scalars(select(IdempotencyRecord)).all() == []


def test_traveler_delete_keeps_other_travelers_replay_records(api, imported, database):
    a = api.post(f"{T(imported)}/travelers", json={"label": "A"}, key="keep-a-0001").json()
    b = api.post(f"{T(imported)}/travelers", json={"label": "B"}, key="keep-b-0001").json()
    api.delete(f"{T(imported)}/travelers/{b['id']}")
    with database.sessionmaker() as s:
        keys = {r.key for r in s.scalars(select(IdempotencyRecord))}
    assert "keep-a-0001" in keys and "keep-b-0001" not in keys
    assert a["id"] != b["id"]


# --- final verification follow-ups ---------------------------------------------------------------------
def test_arizona_advisory_uses_item_time_on_dst_change_night():
    from app.engine.timezones import needs_arizona_advisory

    # 00:30 MDT on 2026-11-01 is still an hour off Arizona; noon that day is not.
    assert needs_arizona_advisory("America/Denver", date(2026, 11, 1), "00:30")
    assert not needs_arizona_advisory("America/Denver", date(2026, 11, 1), "12:00")


def test_provider_value_error_is_outage_not_invalid_output(database):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import Api, make_settings

    class BrokenSdk:
        model_id = "broken"

        def complete(self, prompt):
            raise ValueError("sdk: bad credentials")

    app = create_app(make_settings(str(database.engine.url)), database=database, model_client=BrokenSdk())
    with TestClient(app) as c:
        api = Api(c, "alice")
        trip = api.post("/v1/trips/import-pilot-fixture").json()
        d = api.post(f"/v1/trips/{trip['id']}/versions", json={"base_version_id": trip["imported_version_id"]}).json()
        grant(api, trip, "ai_edit_proposals")
        r = api.post(
            f"/v1/trips/{trip['id']}/versions/{d['id']}/proposals",
            json={"text": "skip Hoover Dam", "proposer": "ai", "expected_revision": 1},
        )
        assert r.status_code == 503 and r.json()["detail"]["code"] == "AI_PROPOSER_UNAVAILABLE"


def test_scripts_run_as_documented(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    api_root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "APP_ENV": "test", "DATABASE_URL": f"sqlite:///{(tmp_path / 'r.db').as_posix()}"}
    env.pop("PYTHONPATH", None)
    from app.db import Base, make_engine

    Base.metadata.create_all(make_engine(env["DATABASE_URL"]))
    out = subprocess.run(
        [sys.executable, "scripts/purge_expired.py"], cwd=api_root, env=env, capture_output=True, text=True, check=True
    )
    assert "idempotency_deleted" in out.stdout
    subprocess.run([sys.executable, "scripts/export_contracts.py", "--check"], cwd=api_root, env=env, check=True)
