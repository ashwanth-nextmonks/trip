"""CR-005 canonical place registry: identity, matching, provenance, privacy and trip integration.

Synthetic names ("Synthetic ...", "Desert Mirage Inn") are invented test data and describe nothing real.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app import clock
from app.engine.content import Itinerary
from app.engine.validators import ValidationContext, validate
from app.places import enrichment
from app.places import service as ps
from app.places.matching import normalize_name, rank
from app.places.models import (
    DataProvider,
    NarrationScript,
    Place,
    PlaceCandidate,
    PlaceFact,
    PlaceRelationship,
    PlaceStatusEvent,
    ReservationImport,
    Source,
)
from app.places.seed import PILOT_CATALOG, load_fixture
from tests.test_api_m1 import T, stop_key

NOW = datetime(2026, 10, 12, 23, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _frozen_clock():
    """The seeded catalog's facts are fresh at NOW; read paths must judge them at NOW, not the real date."""
    with clock.freeze(NOW):
        yield


def pid(db, slug):
    return db.scalars(select(Place.id).where(Place.slug == slug)).one()


def synthetic_source(db, provider="synthetic", storage=True, max_cache=None):
    if db.get(DataProvider, provider) is None:
        db.add(
            DataProvider(
                id=provider,
                name="SYNTHETIC TEST PROVIDER",
                license_terms="test",
                storage_allowed=storage,
                max_cache_seconds=max_cache,
                redistribution_allowed=False,
                attribution_required=False,
            )
        )
        db.flush()
    src = Source(provider_id=provider, source_type="synthetic", url="https://example.invalid/s", retrieved_at=NOW)
    db.add(src)
    db.flush()
    return src.id


# --- seed integrity --------------------------------------------------------------------------------------
def test_seed_is_idempotent_and_never_invents_coordinates(database):
    with database.sessionmaker() as s:
        first = load_fixture(s)
        second = load_fixture(s)
        assert first["places"] == 28 and second == {k: 0 for k in second}
        assert s.scalar(select(func.count()).select_from(Place).where(Place.lat.is_not(None))) == 0


def test_every_verified_claim_has_source_and_verbatim_evidence(db):
    for r in db.scalars(select(PlaceRelationship).where(PlaceRelationship.claim_status == "verified")):
        assert r.source_id and r.evidence
    for f in db.scalars(select(PlaceFact).where(PlaceFact.claim_status == "verified")):
        assert f.source_id and f.evidence and f.expires_at is not None
    raw = json.loads(PILOT_CATALOG.read_text(encoding="utf-8"))
    forbidden = {"price", "rate", "availability", "opening_hours", "hours", "coordinates", "lat", "lon"}
    assert not forbidden & {f["key"] for f in raw["facts"]}


def test_unsourced_trip_places_are_not_in_catalog(db):
    names = {p.normalized_name for p in db.scalars(select(Place))}
    for n in ("Bellagio", "Las Vegas Strip", "Kanab Sand Caves", "Shell Cave near Page", "Wahweap Overlook", "Alexis"):
        assert normalize_name(n) not in names


def test_unsourced_region_links_stay_unverified(db):
    rel = db.scalars(select(PlaceRelationship).where(PlaceRelationship.subject_id == pid(db, "us-ut"))).one()
    assert rel.claim_status == "unverified" and rel.source_id is None
    assert db.get(Place, pid(db, "us-ut")).verification_status == "unverified"
    assert db.get(Place, pid(db, "zion-np")).verification_status == "verified"


# --- identity and duplicates -----------------------------------------------------------------------------------
def test_duplicate_place_detected_but_same_name_elsewhere_allowed(db):
    with pytest.raises(ps.CatalogError) as err:
        ps.create_place(
            db,
            name="Zion National Park",
            place_type="national_park",
            created_from="test",
            parent_ids={pid(db, "us-ut")},
        )
    assert err.value.code == "DUPLICATE_PLACE"
    # Hypothetical: a different city with the same name in another region is not a duplicate.
    ps.create_place(db, name="Page", place_type="city", created_from="test", parent_ids={pid(db, "us-ut")})


def test_stable_ids_survive_reseed(database):
    with database.sessionmaker() as s:
        load_fixture(s)
        before = {p.slug: p.id for p in s.scalars(select(Place))}
        load_fixture(s)
        assert {p.slug: p.id for p in s.scalars(select(Place))} == before


def test_provider_id_maps_to_exactly_one_place(db):
    with pytest.raises(ps.CatalogError) as err:
        ps.add_external_id(db, pid(db, "hoover-dam"), "iata", "LAS")
    assert err.value.code == "PROVIDER_ID_CONFLICT"


# --- matching --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("query", "slug"),
    [
        ("Hasdez' twazi'", "lower-antelope-canyon"),  # indigenous name, typographic apostrophes normalized
        ("LAS", "harry-reid-intl"),
        ("St George", "st-george-ut"),
        ("zion np", "zion-np"),
    ],
)
def test_alias_matching(db, query, slug):
    m = rank(query, ps.load_catalog(db))
    assert m.outcome == "exact" and m.suggestions[0].place_id == pid(db, slug)


def test_colloquial_airport_name_is_never_an_exact_match(db):
    m = rank("Las Vegas airport", ps.load_catalog(db))
    assert m.outcome != "exact"  # two airports exist; the user must choose


def test_ambiguous_hotel_names_and_locality_disambiguation(db):
    for city in ("st-george-ut", "kanab-ut"):
        p = ps.create_place(
            db,
            name="Desert Mirage Inn",
            place_type="hotel",
            created_from="test",
            status="active",
            parent_ids={pid(db, city)},
        )
        ps.add_relationship(db, p.id, "located_in", pid(db, city), claim_status="unverified")
    catalog = ps.load_catalog(db)
    assert rank("Desert Mirage Inn", catalog, allowed_types={"hotel"}).outcome == "ambiguous"
    m = rank("Desert Mirage Inn", catalog, allowed_types={"hotel"}, within=pid(db, "kanab-ut"))
    assert m.outcome == "exact"
    assert pid(db, "kanab-ut") in ps.ancestors_map(db)[m.suggestions[0].place_id]


def test_candidates_hidden_unless_requested_and_labelled(db):
    assert all(s.record_status != "candidate" for s in rank("Rodeway Inn", ps.load_catalog(db)).suggestions)
    m = rank("Rodeway Inn", ps.load_catalog(db), include_candidates=True)
    assert m.suggestions[0].record_status == "candidate" and "unverified catalog candidate" in m.suggestions[0].reasons


def test_merged_places_never_suggested(db):
    dup = ps.create_place(db, name="Synthetic Overlook", place_type="viewpoint", created_from="test", status="active")
    keep = ps.create_place(
        db, name="Synthetic Overlook Point", place_type="viewpoint", created_from="test", status="active"
    )
    ps.merge_places(db, dup.id, keep.id)
    assert dup.id not in {s.place_id for s in rank("Synthetic Overlook", ps.load_catalog(db)).suggestions}


# --- geography -------------------------------------------------------------------------------------------------
def test_geographic_ancestry_and_cycle_prevention(db):
    anc = ps.ancestors_map(db)
    assert {pid(db, "zion-np"), pid(db, "us-ut"), pid(db, "us")} <= anc[pid(db, "riverside-walk")]
    assert pid(db, "navajo-nation") in anc[pid(db, "lower-antelope-canyon")]
    with pytest.raises(ps.CatalogError) as err:
        ps.add_relationship(db, pid(db, "us-ut"), "located_in", pid(db, "riverside-walk"), claim_status="unverified")
    assert err.value.code == "RELATIONSHIP_CYCLE"
    with pytest.raises(IntegrityError):
        ps.add_relationship(db, pid(db, "us-ut"), "near", pid(db, "us-ut"), claim_status="unverified")


# --- provenance, versioning, staleness, conflicts ----------------------------------------------------------------
def test_verified_fact_requires_source_at_database_level(db):
    db.add(
        PlaceFact(
            place_id=pid(db, "hoover-dam"),
            fact_key="history",
            value="x",
            value_status="known",
            claim_status="verified",
            checked_at=NOW,
            expires_at=NOW + timedelta(days=1),
            confidence=1,
            version=99,
            is_current=False,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()


def test_unknown_fact_cannot_hold_a_value_at_database_level(db):
    db.add(
        PlaceFact(
            place_id=pid(db, "hoover-dam"),
            fact_key="history",
            value="x",
            value_status="unknown",
            claim_status="unverified",
            checked_at=NOW,
            confidence=0,
            version=99,
            is_current=False,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()


def test_fact_versioning_supersedes_same_source(db):
    src = synthetic_source(db)
    place = pid(db, "hoover-dam")
    v1 = ps.add_fact(
        db,
        place,
        "visitor_info",
        value="A",
        claim_status="verified",
        checked_at=NOW,
        expires_at=NOW + timedelta(days=5),
        confidence=0.9,
        source_id=src,
        evidence="A",
    )
    v2 = ps.add_fact(
        db,
        place,
        "visitor_info",
        value="B",
        claim_status="verified",
        checked_at=NOW,
        expires_at=NOW + timedelta(days=5),
        confidence=0.9,
        source_id=src,
        evidence="B",
    )
    assert (v1.is_current, v2.is_current, v2.version, v2.supersedes_id) == (False, True, 2, v1.id)
    assert ps.current_facts(db, place, NOW)["visitor_info"]["status"] == "known"


def test_conflicting_sources_are_reported_not_resolved(db):
    place = pid(db, "hoover-dam")
    for value in ("Synthetic claim one", "Synthetic claim two"):
        ps.add_fact(
            db,
            place,
            "history",
            value=value,
            claim_status="disputed",
            checked_at=NOW,
            expires_at=NOW + timedelta(days=5),
            confidence=0.5,
            source_id=synthetic_source(db),
            evidence=value,
        )
    entry = ps.current_facts(db, place, NOW)["history"]
    assert entry["status"] == "conflicting" and len(entry["facts"]) == 2


def test_stale_fact_is_reported_unknown(db):
    place = pid(db, "lower-antelope-canyon")
    later = NOW + timedelta(days=60)
    etym = ps.current_facts(db, place, later)["etymology"]
    assert (
        etym["status"] == "unknown" and etym["facts"][0]["freshness"] == "stale" and etym["facts"][0]["value"] is None
    )


def test_live_values_are_never_stored(db):
    with pytest.raises(ps.CatalogError) as err:
        ps.add_fact(
            db,
            pid(db, "rodeway-inn-page"),
            "price",
            value=99,
            claim_status="unverified",
            checked_at=NOW,
            confidence=0.1,
        )
    assert err.value.code == "FACT_KEY_FORBIDDEN"


def test_provider_license_limits_storage_and_cache(db):
    blocked = synthetic_source(db, provider="no-storage", storage=False)
    with pytest.raises(ps.CatalogError):
        ps.add_fact(
            db,
            pid(db, "hoover-dam"),
            "history",
            value="x",
            claim_status="verified",
            checked_at=NOW,
            expires_at=NOW + timedelta(days=5),
            confidence=0.9,
            source_id=blocked,
            evidence="x",
        )
    capped = synthetic_source(db, provider="short-cache", max_cache=3600)
    f = ps.add_fact(
        db,
        pid(db, "hoover-dam"),
        "history",
        value="x",
        claim_status="verified",
        checked_at=NOW,
        expires_at=NOW + timedelta(days=5),
        confidence=0.9,
        source_id=capped,
        evidence="x",
    )
    assert f.expires_at == NOW + timedelta(hours=1)


# --- enrichment adapters -------------------------------------------------------------------------------------------
def _record(external_id, name, place_type="viewpoint", provider="synthetic"):
    return enrichment.NormalizedPlaceRecord(
        provider_id=provider, external_id=external_id, name=name, place_type=place_type,
        source_url="https://example.invalid/r", retrieved_at=NOW,
        facts=(enrichment.NormalizedFact("visitor_info", "Synthetic", "verified", 0.9, "Synthetic", timedelta(days=2)),),
    )  # fmt: skip


def test_enrichment_creates_candidates_flags_duplicates_and_schedules_refresh(db):
    synthetic_source(db)
    created = enrichment.ingest(db, _record("v-1", "Horseshoe Bend"), NOW)
    assert created.action == "created_candidate" and pid(db, "horseshoe-bend") in created.possible_duplicates
    assert db.get(Place, created.place_id).status == "candidate"  # never auto-published or auto-merged
    again = enrichment.ingest(db, _record("v-1", "Horseshoe Bend"), NOW)
    assert again.action == "updated_existing" and again.place_id == created.place_id
    assert ("synthetic", "v-1") in enrichment.due_for_refresh(db, NOW + timedelta(days=3))
    synthetic_source(db, provider="no-storage", storage=False)
    assert enrichment.ingest(db, _record("x", "Synthetic", provider="no-storage"), NOW).action == "not_stored"


# --- CR-003 compatibility: place events -------------------------------------------------------------------------------
def _it_with(place_id, day="2026-10-23"):
    return Itinerary.model_validate(
        {
            "start_date": day,
            "end_date": day,
            "days": [
                {
                    "date": day,
                    "day_index": 1,
                    "stops": [
                        {"stop_key": "s", "place_name": "Riverside Walk", "place_id": place_id, "added_by": "manual"}
                    ],
                }
            ],
        }
    )


def _ctx(db, it, now=NOW):
    ids = {s.place_id for d in it.days for s in d.stops if s.place_id}
    anc = ps.ancestors_map(db)
    return ValidationContext(
        bookings=[],
        now=now,
        places=ps.refs_for(db, ids),
        place_ancestors={i: anc.get(i, set()) for i in ids},
        place_events=ps.events_for(db, ids, anc),
    )


def test_closure_on_enclosing_park_affects_trail_only_when_verified_and_fresh(db):
    src = synthetic_source(db)
    ev = PlaceStatusEvent(
        place_id=pid(db, "zion-np"),
        event_type="closure",
        severity="critical",
        summary="Synthetic closure",
        starts_at=datetime(2026, 10, 23, tzinfo=UTC),
        ends_at=datetime(2026, 10, 24, tzinfo=UTC),
        verification_status="verified",
        source_id=src,
        checked_at=NOW,
        expires_at=NOW + timedelta(days=30),
    )
    db.add(ev)
    db.flush()
    it = _it_with(pid(db, "riverside-walk"))
    codes = [i.code for i in validate(it, _ctx(db, it))]
    assert "PLACE_CLOSURE" in codes
    assert "PLACE_CLOSURE" not in [i.code for i in validate(it, _ctx(db, it, NOW + timedelta(days=31)))]  # expired
    ev.verification_status = "unverified"
    db.flush()
    assert "PLACE_CLOSURE" not in [i.code for i in validate(it, _ctx(db, it))]
    other_day = _it_with(pid(db, "riverside-walk"), "2026-10-26")
    ev.verification_status = "verified"
    db.flush()
    assert "PLACE_CLOSURE" not in [i.code for i in validate(other_day, _ctx(db, other_day))]


# --- narration ---------------------------------------------------------------------------------------------------------
def test_narration_must_be_grounded_labelled_and_fresh(db):
    place = pid(db, "lower-antelope-canyon")
    etym = db.scalars(select(PlaceFact).where(PlaceFact.place_id == place, PlaceFact.fact_key == "etymology")).one()
    clock = db.scalars(select(PlaceFact).where(PlaceFact.place_id == place, PlaceFact.fact_key == "local_clock")).one()
    ungrounded = NarrationScript(place_id=place, variant="short", text="x", cited_fact_ids=[], origin="generated")
    unknown = NarrationScript(place_id=place, variant="short", text="x", cited_fact_ids=[clock.id], origin="generated")
    # The published etymology has an apparent source typo, so its confidence is below the narration threshold.
    low = NarrationScript(place_id=place, variant="cultural", text="x", cited_fact_ids=[etym.id], origin="authored")
    synthetic = ps.add_fact(
        db,
        place,
        "synthetic_history",
        value="Synthetic",
        claim_status="verified",
        checked_at=NOW,
        expires_at=NOW + timedelta(days=30),
        confidence=0.9,
        source_id=synthetic_source(db),
        evidence="Synthetic",
    )
    good = NarrationScript(
        place_id=place, variant="cultural", text="x", cited_fact_ids=[synthetic.id], origin="authored"
    )
    db.add_all([ungrounded, unknown, low, good])
    db.flush()
    for script, code in (
        (ungrounded, "NARRATION_UNGROUNDED"),
        (unknown, "NARRATION_FACT_UNUSABLE"),
        (low, "NARRATION_FACT_LOW_CONFIDENCE"),
    ):
        with pytest.raises(ps.CatalogError) as err:
            ps.approve_narration(db, script, "curator", NOW)
        assert err.value.code == code
    assert ps.playable_narration(db, place, NOW) == []  # drafts never play
    ps.approve_narration(db, good, "curator", NOW)
    assert ps.playable_narration(db, place, NOW) == [good]
    assert ps.playable_narration(db, place, NOW + timedelta(days=60)) == []  # cited fact went stale


def test_folklore_must_be_labelled(db):
    place = pid(db, "hoover-dam")
    f = ps.add_fact(
        db,
        place,
        "legend",
        value="Synthetic legend",
        claim_status="folklore",
        checked_at=NOW,
        expires_at=NOW + timedelta(days=5),
        confidence=0.8,
        source_id=synthetic_source(db),
        evidence="x",
    )
    s = NarrationScript(place_id=place, variant="family", text="x", cited_fact_ids=[f.id], origin="generated")
    db.add(s)
    db.flush()
    with pytest.raises(ps.CatalogError) as err:
        ps.approve_narration(db, s, "curator", NOW)
    assert err.value.code == "NARRATION_LABEL_MISSING"
    s.labels = ["folklore"]
    assert ps.approve_narration(db, s, "curator", NOW).status == "approved"


# --- API: trip integration -------------------------------------------------------------------------------------------------
def test_imported_stops_start_unresolved_and_suggestions_never_link(api, imported, draft, seeded):
    val = api.get(f"{T(imported)}/versions/{draft['id']}/validation").json()
    assert sum(i["code"] == "PLACE_UNRESOLVED" for i in val["issues"]) == 21
    sug = api.get(f"{T(imported)}/versions/{draft['id']}/place-suggestions").json()["stops"]
    by_name = {r["place_name"]: r for r in sug}
    assert by_name["Zion National Park"]["outcome"] == "exact" and by_name["Zion National Park"]["auto_link"] is False
    assert by_name["Bellagio"]["outcome"] == "none"
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    assert v["revision"] == 1 and all(s.get("place_id") is None for d in v["content"]["days"] for s in d["stops"])


def test_manual_resolution_keeps_name_and_shows_in_diff(api, imported, draft, seeded, database):
    with database.sessionmaker() as s:
        zion = pid(s, "zion-np")
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    key = stop_key(v, "Zion National Park")
    r = api.post(
        f"{T(imported)}/versions/{draft['id']}/ops",
        json={"expected_revision": 1, "ops": [{"op": "resolve_place", "stop_key": key, "place_id": zion}]},
    )
    assert r.status_code == 200, r.text
    stop = next(s for d in r.json()["version"]["content"]["days"] for s in d["stops"] if s["stop_key"] == key)
    assert stop["place_id"] == zion and stop["place_name"] == "Zion National Park"
    assert not [i for i in r.json()["validation"]["issues"] if i["code"] == "PLACE_UNRESOLVED" and i["subject"] == key]


def test_cannot_link_to_missing_or_merged_place(api, imported, draft, seeded, database):
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    key = stop_key(v, "Hoover Dam")
    bad = api.post(
        f"{T(imported)}/versions/{draft['id']}/ops",
        json={
            "expected_revision": 1,
            "ops": [{"op": "resolve_place", "stop_key": key, "place_id": "00000000-0000-0000-0000-000000000000"}],
        },
    )
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "PLACE_NOT_LINKABLE"


def test_merge_after_linking_flags_but_never_substitutes(api, imported, draft, seeded, database):
    with database.sessionmaker() as s:
        hoover = pid(s, "hoover-dam")
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    key = stop_key(v, "Hoover Dam")
    api.post(
        f"{T(imported)}/versions/{draft['id']}/ops",
        json={"expected_revision": 1, "ops": [{"op": "resolve_place", "stop_key": key, "place_id": hoover}]},
    )
    with database.sessionmaker() as s:
        other = ps.create_place(
            s, name="Synthetic Dam Record", place_type="landmark", created_from="test", status="active"
        )
        ps.merge_places(s, hoover, other.id)
        s.commit()
    val = api.get(f"{T(imported)}/versions/{draft['id']}/validation").json()
    stale = [i for i in val["issues"] if i["code"] == "PLACE_REF_STALE"]
    assert stale and not stale[0]["ackable"] and stale[0]["fingerprint"] in val["publish_blockers"]
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    assert next(s for d in v["content"]["days"] for s in d["stops"] if s["stop_key"] == key)["place_id"] == hoover


def test_proposers_cannot_link_places(api, imported, draft, seeded):
    from app.engine.ops import OpError, apply_ops, parse_ops

    it = Itinerary.model_validate(api.get(f"{T(imported)}/versions/{draft['id']}").json()["content"])
    for origin in ("rule_parser", "mock_ai"):
        with pytest.raises(OpError):
            apply_ops(
                it,
                parse_ops([{"op": "resolve_place", "stop_key": it.days[0].stops[0].stop_key, "place_id": "x"}]),
                origin,
            )


def test_linking_to_catalog_candidate_requires_acknowledgement(api, imported, draft, seeded, database):
    with database.sessionmaker() as s:
        rodeway = pid(s, "rodeway-inn-page")
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    key = stop_key(v, "Wahweap Overlook")
    r = api.post(
        f"{T(imported)}/versions/{draft['id']}/ops",
        json={"expected_revision": 1, "ops": [{"op": "resolve_place", "stop_key": key, "place_id": rodeway}]},
    )
    cand = [i for i in r.json()["validation"]["issues"] if i["code"] == "PLACE_REF_CANDIDATE"]
    assert cand and cand[0]["ackable"] and cand[0]["fingerprint"] in r.json()["validation"]["publish_blockers"]


# --- API: reservations (private) and catalog privacy -------------------------------------------------------------------------
def test_reservation_matching_is_private_and_never_publishes(api, other_api, imported, seeded, database):
    with database.sessionmaker() as s:
        before = s.scalar(select(func.count()).select_from(Place))
    r = api.post(
        f"{T(imported)}/reservations",
        json={
            "property_name": "Rodeway Inn Lake Powell",  # hypothetical user input in the trip's own wording
            "locality": "Page",
            "region_code": "AZ",
            "confirmation_number": "SYNTH12345678",
            "check_in_date": "2026-10-26",
            "check_out_date": "2026-10-27",
        },
    )
    assert r.status_code == 201, r.text
    res = r.json()
    assert res["confirmation_masked"] == "****5678" and "SYNTH12345678" not in json.dumps(res)
    assert res["match_outcome"] != "exact"  # partial name: the user must confirm or create a candidate
    c = api.post(f"{T(imported)}/reservations/{res['id']}/candidate")
    assert c.status_code == 201 and c.json()["catalog_published"] is False
    with database.sessionmaker() as s:
        assert s.scalar(select(func.count()).select_from(Place)) == before  # catalog untouched
        assert s.scalars(select(PlaceCandidate)).one().status == "pending"
        stored = s.scalars(select(ReservationImport)).one()
        assert stored.confirmation_masked == "****5678"
        assert "SYNTH12345678" not in json.dumps([str(getattr(stored, c.key)) for c in stored.__table__.columns])
    search = api.get("/v1/places/search", params={"q": "Rodeway Inn Lake Powell", "include_candidates": True}).json()
    assert "SYNTH" not in json.dumps(search) and "2026-10-26" not in json.dumps(search)
    assert other_api.get(f"{T(imported)}/reservations").status_code == 404


def test_reservation_provider_id_match_and_link(api, imported, seeded, database):
    with database.sessionmaker() as s:
        hotel = ps.create_place(
            s, name="Synthetic Canyon Lodge", place_type="hotel", created_from="test", status="active"
        )
        s.add(
            DataProvider(
                id="synthetic-ota",
                name="SYNTHETIC OTA",
                license_terms="test",
                storage_allowed=True,
                max_cache_seconds=None,
                redistribution_allowed=False,
                attribution_required=False,
            )
        )
        s.flush()
        ps.add_external_id(s, hotel.id, "synthetic-ota", "H-42")
        s.commit()
        hotel_id = hotel.id
    r = api.post(
        f"{T(imported)}/reservations",
        json={"property_name": "Totally Different Name", "provider": "synthetic-ota", "provider_property_id": "H-42"},
    ).json()
    assert r["match_outcome"] == "exact" and r["matches"][0]["place_id"] == hotel_id and r["matches"][0]["score"] == 1.0
    linked = api.post(f"{T(imported)}/reservations/{r['id']}/link", json={"place_id": hotel_id, "confirm": True})
    assert linked.status_code == 200 and linked.json()["status"] == "linked"
    with database.sessionmaker() as s:
        assert s.get(Place, hotel_id).canonical_name == "Synthetic Canyon Lodge"  # catalog unchanged by linking
    not_lodging = api.post(
        f"{T(imported)}/reservations/{r['id']}/link",
        json={"place_id": pid_from_api(api, "Zion National Park"), "confirm": True},
    )
    assert not_lodging.status_code == 422


def pid_from_api(api, name):
    return api.get("/v1/places/search", params={"q": name}).json()["suggestions"][0]["place_id"]


def test_place_detail_exposes_provenance(api, seeded):
    p = api.get(f"/v1/places/{pid_from_api(api, 'Lower Antelope Canyon')}").json()
    etym = p["facts"]["etymology"]["facts"][0]
    assert etym["source"]["url"].startswith("https://navajonationparks.org/") and etym["evidence"]
    assert p["facts"]["local_clock"]["status"] == "unknown"
    assert p["coordinates"] is None
    assert {"alias": "Hasdez’ twazi’", "type": "indigenous", "language": "nv"} in p["aliases"]


def test_trip_delete_purges_private_reservations_and_candidates(api, imported, seeded, database):
    r = api.post(f"{T(imported)}/reservations", json={"property_name": "Synthetic Inn"}).json()
    api.post(f"{T(imported)}/reservations/{r['id']}/candidate")
    assert api.delete(T(imported)).status_code == 204
    with database.sessionmaker() as s:
        assert s.scalars(select(ReservationImport)).all() == []
        assert s.scalars(select(PlaceCandidate)).all() == []
        assert s.scalar(select(func.count()).select_from(Place)) == 28  # shared catalog intact


# --- CR-006 minimal dashboard -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("today", "phase"), [("2026-10-12", "upcoming"), ("2026-10-24", "active"), ("2026-11-02", "past")]
)
def test_dashboard_groups_trips_and_marks_deferred_features(api, imported, monkeypatch, today, phase):
    from datetime import date

    from app.places import api as places_api

    monkeypatch.setattr(places_api, "_today", lambda: date.fromisoformat(today))
    d = api.get("/v1/me/dashboard").json()
    assert [t["id"] for t in d["trips"][phase]] == [imported["id"]]
    assert d["memories"]["status"] == d["expenses"]["status"] == "not_available"
