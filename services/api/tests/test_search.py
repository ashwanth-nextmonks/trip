"""Workstream C: customer place search (SQL trigram prefilter + deterministic ranker) and the unified
search/change box (`/assist`), which may only use actions that already exist."""

from __future__ import annotations

import random
from typing import Any

import pytest
from sqlalchemy import func, select

from app.models import EditProposal, TripVersion
from app.places import service as ps
from app.places.matching import normalize_name, rank
from app.places.models import Place, PlaceNameGram
from app.places.search import PREFILTER_LIMIT, capabilities, search
from app.places.search_index import grams, index_place


def pid(db, slug: str) -> str:
    return db.scalars(select(Place.id).where(Place.slug == slug)).one()


QUERIES = [
    "Zion", "Zoin National Park", "Zion Natl Park", "Hover Dam", "hoover dam", "LAS", "Las Vegas airport",
    "Harry Reid", "Rodeway Inn", "Rodeway", "Lake Powel", "Lake Powell", "Antilope Canyon", "Antelope Canyon",
    "St George", "Saint George", "Seven Magic Mtns", "Horseshoe Bend", "national park", "Page", "Page AZ",
    "bellagio", "Grand Canyon", "inn", "Valley of Fire", "Narrows", "the narrows", "Bryce", "x", "Kanab",
]  # fmt: skip


# --- prefilter is an optimisation only: same results as ranking the whole catalog ------------------------------
@pytest.mark.parametrize("include_candidates", [False, True])
def test_prefiltered_search_equals_full_catalog_ranking(db, include_candidates):
    catalog = ps.load_catalog(db)
    for q in QUERIES:
        full = rank(q, catalog, include_candidates=include_candidates, limit=10)
        got = search(db, q, include_candidates=include_candidates, limit=10)
        assert got["outcome"] == full.outcome, q
        assert [(s["place_id"], s["score"]) for s in got["suggestions"]] == [
            (s.place_id, s.score) for s in full.suggestions
        ], q


def test_prefilter_recall_on_a_larger_synthetic_catalog(db):
    """2,000 synthetic places: misspelt queries find the same top result as a full scan, from <= 200 candidates."""
    rng = random.Random(7)
    words = ["red", "rock", "canyon", "mesa", "arch", "falls", "creek", "lake", "point", "ridge", "spring",
             "valley", "butte", "wash", "peak", "cove", "basin", "bluff", "gulch", "hollow"]  # fmt: skip
    names: list[str] = []
    for i in range(2000):
        name = f"{rng.choice(words).title()} {rng.choice(words).title()} {i:04d}"
        p = Place(place_type="viewpoint", canonical_name=name, normalized_name=normalize_name(name), status="active",
                  created_from="seed")  # fmt: skip
        db.add(p)
        db.flush()
        index_place(db, p.id)
        names.append(name)
    catalog = ps.load_catalog(db)
    for name in rng.sample(names, 25):
        typo = name.replace("a", "e", 1).lower()
        full = rank(typo, catalog, limit=5)
        got = search(db, typo, limit=5)
        assert got["index"]["candidates_considered"] <= PREFILTER_LIMIT
        assert [s["place_id"] for s in got["suggestions"]][:1] == [s.place_id for s in full.suggestions][:1], typo
    db.rollback()


def test_index_tracks_names_and_aliases(db):
    place = ps.create_place(db, name="Synthetic Overlook Alpha", place_type="viewpoint", created_from="test",
                            status="active")  # fmt: skip
    assert search(db, "Synthetic Overlook Alpha")["suggestions"][0]["place_id"] == place.id
    ps.add_alias(db, place.id, "Quokka Vista", "alternate")
    hit = search(db, "Quokka Vista")
    assert hit["outcome"] == "exact" and hit["suggestions"][0]["place_id"] == place.id
    stored = set(db.scalars(select(PlaceNameGram.gram).where(PlaceNameGram.place_id == place.id)))
    assert stored == grams(normalize_name("Synthetic Overlook Alpha")) | grams(normalize_name("Quokka Vista"))
    db.rollback()


def test_merged_and_retired_places_are_never_suggested(db):
    target = pid(db, "zion-np")
    dup = ps.create_place(db, name="Zion NP Duplicate Record", place_type="national_park", created_from="test",
                          status="active")  # fmt: skip
    ps.merge_places(db, dup.id, target)
    for q in ("Zion NP Duplicate Record", "Zion"):
        assert dup.id not in {s["place_id"] for s in search(db, q, include_candidates=True)["suggestions"]}
    db.rollback()


# --- spelling variations, aliases, landmarks, accommodations ------------------------------------------------------
@pytest.mark.parametrize(
    ("query", "slug", "outcome"),
    [
        ("Zoin National Park", "zion-np", "weak"),
        ("Hover Dam", "hoover-dam", "weak"),
        ("Saint George", "st-george-ut", "exact"),
        ("LAS", "harry-reid-intl", "exact"),
        ("Harry Reid", "harry-reid-intl", "weak"),
        ("Lake Powel", "lake-powell-navajo-tribal-park", "weak"),
        ("Seven Magic Mtns", "seven-magic-mountains", "weak"),
        ("Horseshoe Bend", "horseshoe-bend", "exact"),
    ],
)
def test_spelling_variations_find_the_place_but_only_exact_names_are_exact(db, query, slug, outcome):
    got = search(db, query, include_candidates=True)
    assert got["suggestions"][0]["place_id"] == pid(db, slug)
    assert got["outcome"] == outcome


@pytest.mark.parametrize("query", ["Grand Canyon", "bellagio", "inn", "%%", "x"])
def test_unknown_places_return_nothing_rather_than_a_guess(db, query):
    got = search(db, query, include_candidates=True)
    assert got["suggestions"] == [] and got["selection_required"] is False


def test_results_carry_confidence_sources_and_verified_context(db):
    got = search(db, "Harry Reid", include_candidates=True)
    top = got["suggestions"][0]
    assert top["confidence"] in {"high", "medium", "low"} and 0 < top["score"] <= 1
    assert top["requires_confirmation"] is True and top["verification_status"] in {"verified", "unverified"}
    assert top["sources"] and all(s["url"] and s["retrieved_at"] and s["supports"] for s in top["sources"])
    assert [w["name"] for w in top["within"]][0] == "Las Vegas"  # nearest area first
    assert all(isinstance(w["verified"], bool) for w in top["within"])
    assert got["selected_place_id"] is None and got["auto_link"] is False


def test_unverified_containment_is_labelled_unverified(db):
    rodeway = search(db, "Rodeway Inn", include_candidates=True)["suggestions"][0]
    rel = {r["object_name"]: r["claim_status"] for r in ps.place_json(db, db.get(Place, rodeway["place_id"]),
                                                                      ps.aware(rodeway_now()), detail=True)
           ["relationships"]}  # fmt: skip
    for w in rodeway["within"]:
        if w["name"] in rel and rel[w["name"]] != "verified":
            assert w["verified"] is False


def rodeway_now():
    from app.models import utcnow

    return utcnow()


# --- never silently select an ambiguous hotel or airport --------------------------------------------------------------
def test_exact_hotel_name_still_requires_disambiguation(db):
    got = search(db, "Rodeway Inn", include_candidates=True)
    assert got["outcome"] == "exact"
    assert got["disambiguation"]["required"] is True
    assert got["disambiguation"]["check"] == ["locality", "street"]
    assert got["selected_place_id"] is None


def test_two_properties_with_one_name_are_ambiguous_and_distinguishable(db):
    first = pid(db, "rodeway-inn-page")
    st_george = pid(db, "st-george-ut")
    second = ps.create_place(db, name="Rodeway Inn", place_type="lodging", created_from="test", status="candidate",
                             parent_ids={st_george})  # fmt: skip
    ps.add_relationship(db, second.id, "located_in", st_george, claim_status="unverified")
    got = search(db, "Rodeway Inn", include_candidates=True)
    assert got["outcome"] == "ambiguous" and got["disambiguation"]["required"] is True
    ids = [s["place_id"] for s in got["suggestions"][:2]]
    assert set(ids) == {first, second.id}
    contexts = {s["place_id"]: [w["name"] for w in s["within"]] for s in got["suggestions"][:2]}
    assert "Page" in contexts[first] and "St. George" in contexts[second.id]
    db.rollback()


def test_colloquial_airport_query_is_flagged_not_resolved(db):
    got = search(db, "Las Vegas airport", include_candidates=True)
    assert got["outcome"] != "exact"
    assert got["disambiguation"]["required"] is True and "airport code" in got["disambiguation"]["check"]
    assert all(s["requires_confirmation"] for s in got["suggestions"])


# --- capabilities: verified, never assumed --------------------------------------------------------------------------
def test_capabilities_are_probed(db):
    caps = capabilities(db)
    assert caps["spatial_search"] == "unavailable" and caps["places_with_sourced_coordinates"] == 0
    if caps["dialect"] == "postgresql":
        assert caps["postgis"] in {"verified", "installed_unverified", "installed_broken", "available_not_installed",
                                   "absent"}  # fmt: skip
        assert caps["pg_trgm"] in {"installed", "available_not_installed", "absent"}
    else:
        assert caps["postgis"] == caps["pg_trgm"] == "not_applicable"


# --- HTTP ---------------------------------------------------------------------------------------------------------------
def test_search_endpoint_keeps_existing_fields_and_reads_no_private_data(api, imported, seeded):
    r = api.post(f"/v1/trips/{imported['id']}/reservations", json={"property_name": "Secret Family Cabin 77"})
    assert r.status_code == 201
    got = api.get("/v1/places/search", params={"q": "Secret Family Cabin 77", "include_candidates": True}).json()
    assert got["suggestions"] == []
    got = api.get("/v1/places/search", params={"q": "Zion"}).json()
    s = got["suggestions"][0]
    assert {"place_id", "canonical_name", "place_type", "record_status", "score", "reasons"} <= set(s)
    assert got["auto_link"] is False and got["selected_place_id"] is None


def test_search_endpoint_requires_identity(client, seeded):
    assert client.get("/v1/places/search", params={"q": "Zion"}).status_code == 401
    assert client.get("/v1/places/search/capabilities").status_code == 401


def test_capabilities_endpoint_is_for_curation_roles_only(api, seeded, database):
    from app.models import User, UserRole

    assert api.get("/v1/places/search/capabilities").status_code == 403  # travellers: no infrastructure details
    with database.sessionmaker() as s:
        if s.get(User, "alice") is None:
            s.add(User(id="alice"))
            s.flush()
        s.add(UserRole(user_id="alice", role="curator", granted_by="test"))
        s.commit()
    caps = api.get("/v1/places/search/capabilities").json()
    assert caps["prefilter"] == "sql_trigram_table" and caps["spatial_search"] == "unavailable"


# --- /assist: one box, existing actions only -------------------------------------------------------------------------
def _assist(api, trip: dict[str, Any], text: str, draft: dict[str, Any] | None = None, **kw: Any):
    body: dict[str, Any] = {"text": text, **kw}
    if draft is not None:
        body.setdefault("version_id", draft["id"])
        body.setdefault("expected_revision", draft["revision"])
    return api.post(f"/v1/trips/{trip['id']}/assist", json=body)


def _proposals(database) -> int:
    with database.sessionmaker() as s:
        return s.scalar(select(func.count()).select_from(EditProposal)) or 0


def test_assist_routes_parseable_change_to_the_existing_proposal_flow(api, imported, draft, seeded, database):
    r = _assist(api, imported, "remove Hoover Dam", draft)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["kind"] == "proposal" and out["requires_user_approval"] is True and out["auto_applied"] is False
    p = out["proposal"]
    assert p["status"] == "pending" and p["proposer"] == "rule_parser" and p["ops"][0]["op"] == "remove_stop"
    assert p["preview"]["diff"] is not None  # same preview as /proposals
    with database.sessionmaker() as s:  # nothing applied: the draft is unchanged
        assert s.get(TripVersion, draft["id"]).revision == draft["revision"]
    assert _proposals(database) == 1


def test_assist_place_text_is_a_search_and_writes_nothing(api, imported, draft, seeded, database):
    out = _assist(api, imported, "Hover Dam", draft).json()
    assert out["kind"] == "search" and out["proposal"] is None
    assert out["search"]["suggestions"][0]["canonical_name"] == "Hoover Dam"
    assert out["link_action"]["op"] == "resolve_place" and out["link_action"]["stop_key"] is None
    assert out["parser"]["status"] != "parsed"
    assert _proposals(database) == 0


def test_assist_never_links_a_place_even_when_asked(api, imported, draft, seeded, database):
    out = _assist(api, imported, "link Hoover Dam to Hoover Dam", draft).json()
    assert out["kind"] == "search" and _proposals(database) == 0
    with database.sessionmaker() as s:
        content = s.get(TripVersion, draft["id"]).content
    assert all(stop.get("place_id") is None for d in content["days"] for stop in d["stops"])


def test_assist_search_mode_and_no_draft(api, imported, seeded):
    out = _assist(api, imported, "remove Hoover Dam", mode="search").json()
    assert out["kind"] == "search" and out["link_action"] is None and out["parser"] is None
    out = _assist(api, imported, "Zion").json()
    assert out["kind"] == "search" and out["link_action"] is None


def test_assist_change_mode_needs_a_draft(api, imported, seeded):
    r = _assist(api, imported, "remove Hoover Dam", mode="change")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "DRAFT_REQUIRED"


def test_assist_ai_change_keeps_the_consent_gate(api, imported, draft, seeded):
    r = _assist(api, imported, "make day 2 more relaxed", draft, mode="change", proposer="ai")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"


def test_assist_auto_mode_never_calls_the_model(api, imported, draft, seeded, client):
    class Boom:
        model_id = "boom"

        def complete(self, *a: Any, **k: Any) -> Any:  # pragma: no cover - must not be reached
            raise AssertionError("model called")

    client.app.state.model_client = Boom()
    api.post(f"/v1/trips/{imported['id']}/consents", json={"scope": "ai_edit_proposals"})
    out = _assist(api, imported, "make day 2 more relaxed", draft).json()
    assert out["kind"] == "search"


def test_assist_is_owner_scoped_and_idempotent(api, other_api, imported, draft, seeded, database):
    assert _assist(other_api, imported, "Zion").status_code == 404
    body = {"text": "remove Hoover Dam", "version_id": draft["id"], "expected_revision": draft["revision"]}
    a = api.post(f"/v1/trips/{imported['id']}/assist", json=body, key="assist-key-0001")
    b = api.post(f"/v1/trips/{imported['id']}/assist", json=body, key="assist-key-0001")
    assert a.json() == b.json() and b.headers.get("Idempotent-Replay") == "true"
    assert _proposals(database) == 1


def test_assist_on_a_published_version_offers_no_link(api, imported, seeded):
    out = _assist(api, imported, "Zion", version_id=imported["imported_version_id"]).json()
    assert out["kind"] == "search" and out["link_action"] is None


# --- regressions from the independent review (2026-10-21) ----------------------------------------------------
def _bulk(db, names: list[tuple[str, str]]) -> list[str]:
    ids = []
    for name, place_type in names:
        p = Place(place_type=place_type, canonical_name=name, normalized_name=normalize_name(name), status="active",
                  created_from="test")  # fmt: skip
        db.add(p)
        db.flush()
        index_place(db, p.id)
        ids.append(p.id)
    return ids


def _verified_in(db, place: str, area: str, days: int = 5) -> None:
    from datetime import timedelta

    from app.models import utcnow
    from app.places.models import DataProvider, Source

    if db.get(DataProvider, "t-prov") is None:
        db.add(DataProvider(id="t-prov", name="t", license_terms="t", storage_allowed=True, max_cache_seconds=None,
                            redistribution_allowed=False, attribution_required=False))  # fmt: skip
        db.flush()
    src = Source(provider_id="t-prov", source_type="t", url=f"https://example.org/{place}", retrieved_at=utcnow())
    db.add(src)
    db.flush()
    ps.add_relationship(db, place, "located_in", area, claim_status="verified", source_id=src.id,
                        evidence="Synthetic evidence", checked_at=utcnow(),
                        expires_at=utcnow() + timedelta(days=days))  # fmt: skip


def test_wrong_or_unverified_area_never_clears_hotel_disambiguation(db):
    """H1: `within` only helps when the hotel is *verifiably* inside that area."""
    for slug in ("las-vegas", "zion-np", "page-az"):
        got = search(db, "Rodeway Inn", include_candidates=True, within=pid(db, slug))
        assert got["disambiguation"]["required"] is True, slug
        assert any("verified to be inside" in r for r in got["disambiguation"]["reasons"]), slug
    got = search(db, "Rodeway Inn", include_candidates=True, within="not-a-place")
    assert got["disambiguation"]["required"] is True


def test_only_a_single_exact_hotel_verified_in_the_area_clears_disambiguation(db):
    """The one way to clear it; and an expired verification no longer counts (M2)."""
    from datetime import timedelta

    from app.models import utcnow

    page = pid(db, "page-az")
    hotel = _bulk(db, [("Quokka Lodge Unique", "lodging")])[0]
    _verified_in(db, hotel, page)
    got = search(db, "Quokka Lodge Unique", within=page)
    assert got["outcome"] == "exact" and got["disambiguation"]["required"] is False
    assert got["selected_place_id"] is None and got["suggestions"][0]["requires_confirmation"] is True
    assert got["suggestions"][0]["within"][0] == {"place_id": page, "name": "Page", "type": "city", "verified": True}
    later = search(db, "Quokka Lodge Unique", within=page, now=utcnow() + timedelta(days=6))
    assert later["disambiguation"]["required"] is True
    assert all(w["verified"] is False for w in later["suggestions"][0]["within"])
    db.rollback()


def test_more_than_200_tied_names_cannot_hide_a_second_same_named_hotel(db):
    """H2: exact-name hits are never cut off; ambiguity matches a full-catalog ranking."""
    a, b = _bulk(db, [("Hampton Inn", "lodging"), ("Hampton Inn", "lodging")])
    # Long aliases inflate b's trigram count, so on similarity alone it would rank below the filler names and fall
    # outside the 200-candidate cut. Exact-name hits must be included regardless.
    from app.places.models import PlaceAlias

    db.add(PlaceAlias(place_id=b, alias="x", normalized_alias="quokka wombat platypus echidna kookaburra bilby",
                      alias_type="alternate"))  # fmt: skip
    db.flush()
    index_place(db, b)
    _bulk(db, [(f"Hampton Inn & Suites Town {i:03d}", "lodging") for i in range(250)])
    full = rank("Hampton Inn", ps.load_catalog(db), include_candidates=True, limit=10)
    got = search(db, "Hampton Inn", include_candidates=True)
    assert full.outcome == got["outcome"] == "ambiguous"
    assert {a, b} <= {s["place_id"] for s in got["suggestions"]}
    assert got["index"]["truncated"] is True and got["disambiguation"]["required"] is True
    assert any("closest 200" in r for r in got["disambiguation"]["reasons"])
    db.rollback()


def test_typed_search_is_not_starved_by_other_types(db):
    """M1: an airport is still found when hundreds of other places share the words."""
    _bulk(db, [(f"Las Vegas Strip Hotel {i:03d}", "lodging") for i in range(250)])
    full = rank("Las Vegas", ps.load_catalog(db), allowed_types={"airport"}, include_candidates=True, limit=10)
    got = search(db, "Las Vegas", types={"airport"}, include_candidates=True)
    assert [s["place_id"] for s in got["suggestions"]][:3] == [s.place_id for s in full.suggestions][:3]
    assert "airport" in {s["place_type"] for s in got["suggestions"]}
    db.rollback()


def test_airport_intent_is_never_resolved_to_the_wrong_kind_of_place(db):
    """M3 / L5."""
    got = search(db, "Las Vegas airport", include_candidates=True)
    assert got["outcome"] != "exact" and got["disambiguation"]["required"] is True
    assert any("airport code" in r for r in got["disambiguation"]["reasons"])
    got = search(db, "St George airport", include_candidates=True)
    assert got["disambiguation"]["required"] is True
    assert any("No airport in the catalog" in r for r in got["disambiguation"]["reasons"])
    assert "airport code" in got["disambiguation"]["check"]


def test_sources_carry_licensing_and_only_verified_location_evidence(db):
    """L1."""
    for q in ("Rodeway Inn", "Harry Reid", "Zion"):
        for sug in search(db, q, include_candidates=True)["suggestions"]:
            assert sug["confidence_basis"] == "name_match_only"
            for src in sug["sources"]:
                assert isinstance(src["redistribution_allowed"], bool)
                if "location" in src["supports"]:
                    assert any(w["verified"] for w in sug["within"]), (q, sug["canonical_name"])


def test_assist_does_not_echo_search_text(api, imported, seeded, database):
    """L3: the stored idempotency response must not contain the free text."""
    from app.models import IdempotencyRecord

    out = _assist(api, imported, "Hover Dam unique-marker-xyz").json()
    assert out["kind"] == "search" and "query" not in out["search"]
    with database.sessionmaker() as s:
        rec = s.scalars(select(IdempotencyRecord).where(IdempotencyRecord.endpoint.startswith("assist"))).one()
        assert "unique-marker" not in str(rec.response)


def test_reindex_script_detects_and_repairs_stale_index(database, seeded, monkeypatch):
    """L4."""
    import importlib.util
    from pathlib import Path

    from sqlalchemy import delete

    path = Path(__file__).resolve().parents[1] / "scripts" / "reindex_search.py"
    spec = importlib.util.spec_from_file_location("reindex_search", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database.engine.url.render_as_string(hide_password=False))
    assert mod.main(["--check"]) == 0
    with database.sessionmaker() as s:
        s.execute(delete(PlaceNameGram).where(PlaceNameGram.gram == "  z"))
        s.commit()
    assert mod.main(["--check"]) == 1
    assert mod.main([]) == 0
    assert mod.main(["--check"]) == 0
