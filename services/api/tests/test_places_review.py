"""Regression tests for the CR-005 independent review, privacy audit and provenance audit findings.
All "Synthetic ..." names and values are invented test data."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.engine.content import Itinerary
from app.engine.validators import ValidationContext, validate
from app.models import IdempotencyRecord
from app.places import enrichment
from app.places import service as ps
from app.places.api import _mask
from app.places.matching import normalize_name, rank
from app.places.models import Place, PlaceCandidate, PlaceFact, PlaceRelationship, ReservationImport
from app.places.service import PlaceEventView
from tests.test_api_m1 import T
from tests.test_places import NOW, _record, pid, synthetic_source


# --- H3: script-independent identity ---------------------------------------------------------------
def test_non_latin_names_keep_distinct_identities(db):
    a = ps.create_place(db, name="東京", place_type="city", created_from="test", status="active")
    b = ps.create_place(db, name="北京", place_type="city", created_from="test", status="active")
    assert a.normalized_name != b.normalized_name and normalize_name("Łódź") == "łodz"
    assert rank("東京", ps.load_catalog(db)).suggestions[0].place_id == a.id


def test_empty_names_rejected_and_never_match(db):
    with pytest.raises(ps.CatalogError):
        ps.create_place(db, name="!!!", place_type="landmark", created_from="test")
    assert rank("!!!", ps.load_catalog(db)).outcome == "none"


# --- M1/M2: merges ----------------------------------------------------------------------------------
def test_merges_cannot_cycle_or_chain_and_enrichment_follows_survivor(db):
    synthetic_source(db)
    a = ps.create_place(db, name="Synthetic Alpha View", place_type="viewpoint", created_from="test", status="active")
    b = ps.create_place(db, name="Synthetic Beta View", place_type="viewpoint", created_from="test", status="active")
    ps.add_external_id(db, a.id, "synthetic", "A-1")
    ps.merge_places(db, a.id, b.id)
    with pytest.raises(ps.CatalogError):
        ps.merge_places(db, b.id, a.id)  # target is merged
    with pytest.raises(ps.CatalogError):
        ps.merge_places(db, a.id, b.id)  # already merged
    result = enrichment.ingest(db, _record("A-1", "Synthetic Alpha View"), NOW)
    assert result.place_id == b.id  # facts land on the surviving record, never the merged one


# --- M4: alias collisions --------------------------------------------------------------------------
def test_alias_cannot_silently_rename_another_place(db):
    with pytest.raises(ps.CatalogError) as err:
        ps.add_alias(db, pid(db, "bryce-canyon-np"), "Zion National Park", "alternate")
    assert err.value.code == "ALIAS_CONFLICT"
    ps.add_alias(db, pid(db, "kanab-ut"), "St George", "alternate", allow_shared_name=True)  # explicit opt-in


# --- M3: licensing applies to every catalog write ----------------------------------------------------
def test_licence_blocks_aliases_ids_and_relationships(db):
    blocked = synthetic_source(db, provider="no-storage", storage=False)
    with pytest.raises(ps.CatalogError):
        ps.add_alias(db, pid(db, "hoover-dam"), "Synthetic Dam Name", "alternate", source_id=blocked)
    with pytest.raises(ps.CatalogError):
        ps.add_external_id(db, pid(db, "hoover-dam"), "no-storage", "X", source_id=blocked)
    with pytest.raises(ps.CatalogError):
        ps.add_relationship(
            db,
            pid(db, "hoover-dam"),
            "near",
            pid(db, "las-vegas"),
            claim_status="verified",
            source_id=blocked,
            evidence="x",
            checked_at=NOW,
            expires_at=NOW + timedelta(days=1),
        )


def test_attribution_and_redistribution_flags_are_returned(api, seeded):
    place_id = api.get("/v1/places/search", params={"q": "Lower Antelope Canyon"}).json()["suggestions"][0]["place_id"]
    src = api.get(f"/v1/places/{place_id}").json()["facts"]["guided_access_required"]["facts"][0]["source"]
    assert src["attribution"] == "Source: official website (linked)" and src["redistribution_allowed"] is False


# --- M5/M6: unsourced uniqueness and expiry ------------------------------------------------------------
def test_one_current_unsourced_fact_enforced_by_database(db):
    place = pid(db, "hoover-dam")
    for v in (1, 2):
        db.add(
            PlaceFact(
                place_id=place,
                fact_key="synthetic",
                language="en",
                value=None,
                value_status="unknown",
                claim_status="unverified",
                checked_at=NOW,
                confidence=0,
                version=v,
                is_current=True,
            )
        )
    with pytest.raises(IntegrityError):
        db.flush()


def test_every_known_value_must_expire(db):
    with pytest.raises(ps.CatalogError) as err:
        ps.add_fact(
            db,
            pid(db, "hoover-dam"),
            "legend",
            value="Synthetic",
            claim_status="folklore",
            checked_at=NOW,
            confidence=0.8,
            source_id=synthetic_source(db),
            evidence="x",
        )
    assert err.value.code == "FACT_EXPIRY_REQUIRED"


def test_verified_relationship_requires_evidence_and_expiry(db):
    db.add(
        PlaceRelationship(
            subject_id=pid(db, "hoover-dam"),
            relation="near",
            object_id=pid(db, "las-vegas"),
            claim_status="verified",
            source_id=synthetic_source(db),
            confidence=0.9,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()


def test_stale_fact_hides_evidence_too(db):
    etym = ps.current_facts(db, pid(db, "lower-antelope-canyon"), NOW + timedelta(days=60))["etymology"]["facts"][0]
    assert etym["value"] is None and etym["evidence"] is None


# --- H1: event windows use the stop's local day -----------------------------------------------------------
def _ev(start: datetime, end: datetime) -> PlaceEventView:
    return PlaceEventView(
        "p",
        "closure",
        "critical",
        "Synthetic closure",
        True,
        start,
        end,
        "verified",
        NOW,
        NOW + timedelta(days=30),
        "e1",
    )


def _day_it(day: str, zone: str | None):
    stop = {"stop_key": "s", "place_name": "Synthetic", "place_id": "p", "added_by": "manual"}
    if zone:
        stop |= {
            "planned_local_time": "10:00",
            "time_qualifier": "exact",
            "planned_tz": zone,
            "tz_status": "user_confirmed",
        }
    return Itinerary.model_validate(
        {"start_date": day, "end_date": day, "days": [{"date": day, "day_index": 1, "stops": [stop]}]}
    )


def _codes(it, ev):
    ref = ps.PlaceRefView("active", "Synthetic", None)
    ctx = ValidationContext(bookings=[], now=NOW, places={"p": ref}, place_ancestors={"p": set()}, place_events=[ev])
    return [i.code for i in validate(it, ctx)]


def test_evening_closure_is_matched_to_the_local_day():
    # 2026-10-22 18:00-23:59 MDT == 2026-10-23 00:00-05:59 UTC
    ev = _ev(datetime(2026, 10, 23, 0, 0, tzinfo=UTC), datetime(2026, 10, 23, 5, 59, tzinfo=UTC))
    assert "PLACE_CLOSURE" in _codes(_day_it("2026-10-22", "America/Denver"), ev)
    assert "PLACE_CLOSURE" not in _codes(_day_it("2026-10-23", "America/Denver"), ev)


def test_unknown_zone_uses_the_widest_day_so_nothing_is_missed():
    ev = _ev(datetime(2026, 10, 23, 0, 0, tzinfo=UTC), datetime(2026, 10, 23, 5, 59, tzinfo=UTC))
    assert "PLACE_CLOSURE" in _codes(_day_it("2026-10-22", None), ev)


# --- privacy: confirmation numbers, validation errors, deletion ----------------------------------------------
@pytest.mark.parametrize(("conf", "masked"), [
    ("1", "****"), ("ABCD", "****"), ("ABCDE", "****"), ("ABCDEF", "****EF"), ("ABCDEFG", "****FG"),
    ("ABCDEFGH", "****EFGH"),
])  # fmt: skip
def test_masking_never_reveals_most_of_a_number(conf, masked):
    assert _mask(conf) == masked


def test_full_confirmation_number_not_recoverable_from_idempotency_hash(api, imported, database):
    body = {"property_name": "Synthetic Inn", "confirmation_number": "AB12Z9"}
    api.post(f"{T(imported)}/reservations", json=body, key="resv-key-0001")
    with database.sessionmaker() as s:
        rec = s.scalars(select(IdempotencyRecord).where(IdempotencyRecord.key == "resv-key-0001")).one()
    from app.engine.content import canonical_json
    from app.places.api import ReservationIn

    raw = ReservationIn(**body).model_dump(mode="json")
    raw_hash = hashlib.sha256(canonical_json({"endpoint": f"reservation:{imported['id']}", "body": raw}).encode())
    assert rec.request_sha256 != raw_hash.hexdigest() and "AB12Z9" not in json.dumps(rec.response)


def test_validation_errors_do_not_echo_submitted_values(api, imported):
    secret = "SYNTH-" + "9" * 80
    r = api.post(f"{T(imported)}/reservations", json={"property_name": "Synthetic Inn", "confirmation_number": secret})
    assert r.status_code == 422 and secret not in r.text


def test_single_reservation_delete_purges_candidate_and_stored_responses(api, imported, database):
    r = api.post(f"{T(imported)}/reservations", json={"property_name": "Synthetic Hideaway"}).json()
    api.post(f"{T(imported)}/reservations/{r['id']}/candidate")
    assert api.delete(f"{T(imported)}/reservations/{r['id']}").status_code == 204
    with database.sessionmaker() as s:
        assert s.scalars(select(ReservationImport)).all() == [] and s.scalars(select(PlaceCandidate)).all() == []
        assert not [x for x in s.scalars(select(IdempotencyRecord)) if "Synthetic Hideaway" in json.dumps(x.response)]


def test_candidate_created_once_per_reservation(api, imported):
    r = api.post(f"{T(imported)}/reservations", json={"property_name": "Synthetic Hideaway"}).json()
    assert api.post(f"{T(imported)}/reservations/{r['id']}/candidate").status_code == 201
    again = api.post(f"{T(imported)}/reservations/{r['id']}/candidate")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "RESERVATION_ALREADY_DECIDED"


def test_delete_me_removes_reservations_and_candidates(api, imported, database):
    r = api.post(f"{T(imported)}/reservations", json={"property_name": "Synthetic Hideaway"}).json()
    api.post(f"{T(imported)}/reservations/{r['id']}/candidate")
    assert api.delete("/v1/me").status_code == 204
    with database.sessionmaker() as s:
        assert s.scalar(select(func.count()).select_from(ReservationImport)) == 0
        assert s.scalar(select(func.count()).select_from(PlaceCandidate)) == 0
        assert s.scalar(select(func.count()).select_from(IdempotencyRecord)) == 0


# --- provenance audit -----------------------------------------------------------------------------------------
def test_catalog_status_is_named_record_status_not_open(api, seeded):
    p = api.get("/v1/places/search", params={"q": "Hoover Dam"}).json()["suggestions"][0]
    assert "record_status" in p and "status" not in p
    detail = api.get(f"/v1/places/{p['place_id']}").json()
    assert "record_status" in detail and "status" not in detail


def test_unsupported_claims_are_unverified(db):
    rels = {(r.subject_id, r.relation, r.object_id): r.claim_status for r in db.scalars(select(PlaceRelationship))}
    for subj, rel, obj in (
        ("riverside-walk", "part_of", "zion-np"),
        ("coral-pink-sand-dunes-sp", "located_in", "us-ut"),
        ("arizona-hot-springs-trail", "part_of", "lake-mead-nra"),
    ):
        assert rels[(pid(db, subj), rel, pid(db, obj))] == "unverified"
    trail_facts = {
        f.fact_key
        for f in db.scalars(select(PlaceFact).where(PlaceFact.place_id == pid(db, "arizona-hot-springs-trail")))
    }
    assert "seasonal_closure_policy" not in trail_facts  # the page never says this trail is one of them
    assert db.get(Place, pid(db, "north-las-vegas-airport")).status == "candidate"


def test_evidence_is_never_a_curator_paraphrase(db):
    for f in db.scalars(select(PlaceFact).where(PlaceFact.evidence.is_not(None))):
        assert not f.evidence.lower().startswith(("the page", "no state", "page lists"))
    clock = db.scalars(select(PlaceFact).where(PlaceFact.fact_key == "local_clock")).one()
    assert clock.evidence is None and "a.m." not in (clock.curator_note or "")  # no hours stored anywhere


def test_access_and_safety_facts_have_short_freshness(db):
    for key in ("guided_access_required", "trail_maintenance", "seasonal_closure_policy"):
        f = db.scalars(select(PlaceFact).where(PlaceFact.fact_key == key)).one()
        assert ps.aware(f.expires_at) - ps.aware(f.checked_at) <= timedelta(days=7)
    # 7 days from 2026-10-12: unknown again by the trip, so it must be re-checked rather than trusted.
    assert ps.freshness(f, datetime(2026, 10, 21, tzinfo=UTC)) == "stale"
    assert date(2026, 10, 21) > ps.aware(f.expires_at).date()


# --- found only on PostgreSQL: NUL characters ----------------------------------------------------------------
@pytest.mark.parametrize("path", ["/v1/places/%00", "/v1/places/search?q=a%00b", "/v1/trips/%00"])
def test_nul_in_path_or_query_is_a_client_error(api, path):
    assert api.get(path).status_code == 422


def test_nul_in_json_body_is_a_client_error(api, imported):
    r = api.post(f"{T(imported)}/travelers", json={"label": "Synthetic\u0000Name"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "INVALID_CHARACTERS"
    assert api.get(f"{T(imported)}/travelers").json() == []
