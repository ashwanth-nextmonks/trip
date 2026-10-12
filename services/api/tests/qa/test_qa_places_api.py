"""QA (CR-005) over HTTP: place detail (stale / conflicting / unknown), the private reservation pipeline,
resolve_place through every edit path, and catalog privacy.

All invented places, properties, facts and confirmation numbers are "Synthetic ..." test data.
These are API/integration tests against SQLite (Postgres only when TEST_DATABASE_URL is set); they are
not device tests and say nothing about mobile behaviour.
"""

from __future__ import annotations

import itertools
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import func, select

from app.engine.content import Itinerary
from app.engine.ops import OpError, apply_ops, parse_ops
from app.models import IdempotencyRecord, utcnow
from app.places import service as ps
from app.places.models import (
    DataProvider,
    Place,
    PlaceCandidate,
    ReservationImport,
    ReservationMatch,
    Source,
)
from app.places.seed import load_fixture
from app.proposers import rule_parser
from tests.conftest import Api

from ._util import T, fresh_client, get_version, grant, import_fixture, issues, new_draft, ops, stop_key

_seq = itertools.count()
NIL = "00000000-0000-0000-0000-000000000000"


# --- fixtures / helpers --------------------------------------------------------------------------------
@pytest.fixture
def seeded(database):
    with database.sessionmaker() as s:
        load_fixture(s)
        s.commit()


def pid(s, slug):
    return s.scalars(select(Place.id).where(Place.slug == slug)).one()


def slug_id(database, slug):
    with database.sessionmaker() as s:
        return pid(s, slug)


def _provider(s, provider="synthetic-qa"):
    if s.get(DataProvider, provider) is None:
        s.add(DataProvider(id=provider, name="SYNTHETIC QA PROVIDER", license_terms="synthetic",
                           storage_allowed=True, max_cache_seconds=None, redistribution_allowed=False,
                           attribution_required=False))  # fmt: skip
        s.flush()
    return provider


def _source(s, provider="synthetic-qa"):
    src = Source(provider_id=_provider(s, provider), source_type="synthetic", url="https://example.invalid/qa",
                 retrieved_at=utcnow())  # fmt: skip
    s.add(src)
    s.flush()
    return src.id


def make_place(database, name, place_type="hotel", status="active", merge_into=None):
    with database.sessionmaker() as s:
        p = ps.create_place(s, name=name, place_type=place_type, created_from="qa", status="active")
        if merge_into:
            ps.merge_places(s, p.id, merge_into)
        elif status != "active":
            p.status = status
        s.commit()
        return p.id


def trip_id(imported):
    return imported["id"]


def catalog_count(database):
    with database.sessionmaker() as s:
        return s.scalar(select(func.count()).select_from(Place))


# =====================================================================================================
# GET /v1/places/{id}: stale, conflicting, unknown
# =====================================================================================================
def test_place_detail_stale_conflict_unknown(api, seeded, database):
    now = utcnow()
    with database.sessionmaker() as s:
        place = ps.create_place(s, name="Synthetic Fact Mesa", place_type="landmark", created_from="qa",
                                status="active").id  # fmt: skip
        a, b = _source(s), _source(s)
        fresh = dict(claim_status="verified", checked_at=now - timedelta(days=1),
                     expires_at=now + timedelta(days=5), confidence=0.9)  # fmt: skip
        stale = dict(claim_status="verified", checked_at=now - timedelta(days=10),
                     expires_at=now - timedelta(hours=1), confidence=0.9)  # fmt: skip
        ps.add_fact(s, place, "synthetic_conflict", value="Synthetic claim one", source_id=a,
                    evidence="Synthetic quote one", **fresh)  # fmt: skip
        ps.add_fact(s, place, "synthetic_conflict", value="Synthetic claim two", source_id=b,
                    evidence="Synthetic quote two", **fresh)  # fmt: skip
        ps.add_fact(s, place, "synthetic_stale", value="Synthetic EXPIRED-VALUE", source_id=a,
                    evidence="Synthetic EXPIRED-QUOTE", **stale)  # fmt: skip
        ps.add_fact(s, place, "synthetic_unknown", value=None, claim_status="unverified", checked_at=now,
                    confidence=0.0)  # fmt: skip
        ps.add_fact(s, place, "synthetic_mixed", value="Synthetic old", source_id=a, evidence="old", **stale)
        ps.add_fact(s, place, "synthetic_mixed", value="Synthetic new", source_id=b, evidence="new", **fresh)
        s.commit()
    r = api.get(f"/v1/places/{place}")
    assert r.status_code == 200, r.text
    facts = r.json()["facts"]
    assert facts["synthetic_conflict"]["status"] == "conflicting"
    assert {f["value"] for f in facts["synthetic_conflict"]["facts"]} == {"Synthetic claim one", "Synthetic claim two"}
    st_ = facts["synthetic_stale"]
    assert st_["status"] == "unknown"
    assert st_["facts"][0]["freshness"] == "stale" and st_["facts"][0]["value"] is None
    assert st_["facts"][0]["value_status"] == "unknown"
    assert "EXPIRED-VALUE" not in r.text and "EXPIRED-QUOTE" not in r.text
    assert facts["synthetic_unknown"]["status"] == "unknown"
    assert facts["synthetic_unknown"]["facts"][0]["value"] is None
    # a stale source does not create a conflict with a fresh one: only the fresh value is known
    assert facts["synthetic_mixed"]["status"] == "known"
    assert [f["value"] for f in facts["synthetic_mixed"]["facts"] if f["value_status"] == "known"] == ["Synthetic new"]


def test_place_detail_superseded_value_is_never_served(api, seeded, database):
    now = utcnow()
    with database.sessionmaker() as s:
        place = ps.create_place(s, name="Synthetic Version Butte", place_type="landmark", created_from="qa",
                                status="active").id  # fmt: skip
        src = _source(s)
        for v in ("Synthetic OLD-ONE", "Synthetic OLD-TWO", "Synthetic latest"):
            ps.add_fact(s, place, "synthetic_info", value=v, claim_status="verified", checked_at=now,
                        expires_at=now + timedelta(days=2), confidence=0.9, source_id=src, evidence=v)  # fmt: skip
        s.commit()
    r = api.get(f"/v1/places/{place}")
    entry = r.json()["facts"]["synthetic_info"]
    assert entry["status"] == "known" and len(entry["facts"]) == 1 and entry["facts"][0]["version"] == 3
    assert "OLD-ONE" not in r.text and "OLD-TWO" not in r.text


def test_merged_place_detail_points_to_target(api, seeded, database):
    target = slug_id(database, "hoover-dam")
    dup = make_place(database, "Synthetic Dam Duplicate", place_type="landmark", merge_into=target)
    body = api.get(f"/v1/places/{dup}").json()
    assert body["record_status"] == "merged" and body["merged_into_id"] == target


@pytest.mark.parametrize("bad", [NIL, "x" * 200, "..%2F..%2Fetc%2Fpasswd", "1' OR '1'='1", "%00", "‮"])
def test_unknown_place_ids_are_404_not_500(api, seeded, bad):
    for path in (f"/v1/places/{bad}", f"/v1/places/{bad}/narration"):
        r = api.get(path)
        assert r.status_code in (404, 422), (path, r.status_code)


def test_search_rejects_empty_and_overlong_queries(api, seeded):
    assert api.get("/v1/places/search", params={"q": ""}).status_code == 422
    assert api.get("/v1/places/search", params={"q": "x" * 201}).status_code == 422
    for q in ("!!!", "the", "   "):
        r = api.get("/v1/places/search", params={"q": q})
        assert r.status_code == 200 and r.json()["outcome"] == "none" and r.json()["auto_link"] is False


# =====================================================================================================
# reservation pipeline
# =====================================================================================================
HOSTILE_NAMES = [
    "Robert'); DROP TABLE places;--",
    "' OR 1=1 --",
    "<script>alert('Synthetic')</script>",
    "Synthetic ‮Inn Lodge‬",
    "Synthetic Zero​Width Inn",
    "Synthetic \U0001f3e8 Inn",
    "{{7*7}} ${jndi:ldap://example.invalid/a}",
    "   ",
    "Synthetic " + "A" * 290,
    "東京 Synthetic ホテル",
    "Zion National Park",  # a real non-lodging name: must not become an exact lodging match
]


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_hostile_property_names_are_stored_verbatim_and_never_publish(api, imported, seeded, database, name):
    before = catalog_count(database)
    r = api.post(f"{T(trip_id(imported))}/reservations", json={"property_name": name})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["property_name"] == name and body["status"] == "unmatched" and body["linked_place_id"] is None
    assert body["match_outcome"] in ("none", "weak", "ambiguous")  # nothing here is an accommodation exact hit
    assert all(m["status"] == "proposed" for m in body["matches"])
    assert catalog_count(database) == before


@pytest.mark.parametrize(
    "payload",
    [
        {"property_name": ""},
        {"property_name": "x" * 301},
        {"property_name": "Synthetic Inn", "kind": "flight"},
        {"property_name": "Synthetic Inn", "linked_place_id": NIL},
        {"property_name": "Synthetic Inn", "status": "linked"},
        {"property_name": "Synthetic Inn", "confirmation_number": "9" * 65},
        {"property_name": "Synthetic Inn", "check_in_date": "2026-02-30"},
        {},
    ],
)
def test_invalid_reservation_payloads_rejected(api, imported, seeded, database, payload):
    r = api.post(f"{T(trip_id(imported))}/reservations", json=payload)
    assert r.status_code == 422
    with database.sessionmaker() as s:
        assert s.scalar(select(func.count()).select_from(ReservationImport)) == 0


def test_candidate_normalized_name_fits_its_column(api, imported, seeded, database):
    r = api.post(f"{T(trip_id(imported))}/reservations", json={"property_name": ("St " * 100).strip()})
    assert r.status_code == 201
    assert api.post(f"{T(trip_id(imported))}/reservations/{r.json()['id']}/candidate").status_code == 201
    limit = PlaceCandidate.__table__.c.normalized_name.type.length
    with database.sessionmaker() as s:
        # Unbounded text (limit None) is the fix: expansion must never be truncated or rejected.
        assert limit is None or len(s.scalars(select(PlaceCandidate)).one().normalized_name) <= limit


def test_provider_ref_to_unknown_provider_falls_back_to_name(api, imported, seeded):
    r = api.post(
        f"{T(trip_id(imported))}/reservations",
        json={"property_name": "Synthetic Nowhere Lodge", "provider": "synthetic-no-such-provider",
              "provider_property_id": "LAS"},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    assert all(m["score"] < 1.0 for m in r.json()["matches"])
    assert r.json()["match_outcome"] != "exact"


def test_provider_without_property_id_is_ignored(api, imported, seeded):
    r = api.post(f"{T(trip_id(imported))}/reservations", json={"property_name": "Synthetic Inn", "provider": "iata"})
    assert r.status_code == 201 and r.json()["match_outcome"] in ("none", "weak", "ambiguous")


def test_provider_id_of_merged_hotel_is_not_suggested(api, imported, seeded, database):
    keep = make_place(database, "Synthetic Keep Hotel")
    with database.sessionmaker() as s:
        gone = ps.create_place(s, name="Synthetic Gone Hotel", place_type="hotel", created_from="qa", status="active")
        _provider(s, "synthetic-ota")
        ps.add_external_id(s, gone.id, "synthetic-ota", "H-GONE")
        ps.merge_places(s, gone.id, keep)
        s.commit()
        gone_id = gone.id
    r = api.post(
        f"{T(trip_id(imported))}/reservations",
        json={"property_name": "Synthetic Unrelated", "provider": "synthetic-ota", "provider_property_id": "H-GONE"},
    ).json()
    assert gone_id not in {m["place_id"] for m in r["matches"]}


def _reservation(api, tid, name="Synthetic Linkable Inn", **extra):
    r = api.post(f"{T(tid)}/reservations", json={"property_name": name, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def test_link_rejects_non_accommodation_merged_retired_missing(api, imported, seeded, database):
    tid = trip_id(imported)
    res = _reservation(api, tid)
    keep = make_place(database, "Synthetic Keeper Hotel")
    merged = make_place(database, "Synthetic Merged Hotel", merge_into=keep)
    retired = make_place(database, "Synthetic Retired Hotel", status="retired")
    for bad in (slug_id(database, "zion-np"), slug_id(database, "harry-reid-intl"), merged, retired, NIL, "x"):
        r = api.post(f"{T(tid)}/reservations/{res['id']}/link", json={"place_id": bad, "confirm": True})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "PLACE_NOT_LINKABLE", bad
    for body in ({"place_id": keep}, {"place_id": keep, "confirm": False}, {"place_id": keep, "confirm": "yes"}):
        assert api.post(f"{T(tid)}/reservations/{res['id']}/link", json=body).status_code == 422
    assert api.get(f"{T(tid)}/reservations").json()[0]["status"] == "unmatched"


def test_link_to_catalog_candidate_never_promotes_it(api, imported, seeded, database):
    tid = trip_id(imported)
    rodeway = slug_id(database, "rodeway-inn-page")
    res = _reservation(api, tid, "Rodeway Inn", locality="Page")
    assert any("unverified catalog candidate" in m["reasons"] for m in res["matches"] if m["place_id"] == rodeway)
    r = api.post(f"{T(tid)}/reservations/{res['id']}/link", json={"place_id": rodeway, "confirm": True})
    assert r.status_code == 200, r.text
    detail = api.get(f"/v1/places/{rodeway}").json()
    assert detail["record_status"] == "candidate" and detail["verification_status"] == "unverified"


def test_idempotent_import_replay_and_key_reuse(api, imported, seeded, database):
    tid = trip_id(imported)
    body = {"property_name": "Synthetic Replay Inn", "confirmation_number": "SYNTH-REPLAY-0001"}
    first = api.post(f"{T(tid)}/reservations", json=body, key="qa-replay-1")
    again = api.post(f"{T(tid)}/reservations", json=body, key="qa-replay-1")
    assert first.status_code == again.status_code == 201
    assert again.json() == first.json() and again.headers.get("Idempotent-Replay") == "true"
    other = api.post(f"{T(tid)}/reservations", json={**body, "property_name": "Synthetic Other"}, key="qa-replay-1")
    assert other.status_code == 422 and other.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    with database.sessionmaker() as s:
        assert s.scalar(select(func.count()).select_from(ReservationImport)) == 1
        stored = json.dumps([r.response for r in s.scalars(select(IdempotencyRecord))])
        assert "SYNTH-REPLAY-0001" not in stored  # full confirmation numbers never stored, even for replay


def test_idempotent_link_and_candidate_replay(api, imported, seeded, database):
    tid = trip_id(imported)
    hotel = make_place(database, "Synthetic Idem Hotel")
    res = _reservation(api, tid)
    l1 = api.post(
        f"{T(tid)}/reservations/{res['id']}/link", json={"place_id": hotel, "confirm": True}, key="qa-link-key-1"
    )
    l2 = api.post(
        f"{T(tid)}/reservations/{res['id']}/link", json={"place_id": hotel, "confirm": True}, key="qa-link-key-1"
    )
    assert l1.status_code == l2.status_code == 200 and l1.json() == l2.json()
    # once linked, a candidate cannot also be created
    c = api.post(f"{T(tid)}/reservations/{res['id']}/candidate")
    assert c.status_code == 409
    res2 = _reservation(api, tid, "Synthetic Second Inn")
    c1 = api.post(f"{T(tid)}/reservations/{res2['id']}/candidate", key="qa-cand-key-1")
    c2 = api.post(f"{T(tid)}/reservations/{res2['id']}/candidate", key="qa-cand-key-1")
    c3 = api.post(f"{T(tid)}/reservations/{res2['id']}/candidate")
    assert c1.status_code == c2.status_code == 201 and c1.json() == c2.json() and c3.status_code == 409
    with database.sessionmaker() as s:
        assert s.scalar(select(func.count()).select_from(PlaceCandidate)) == 1
        r = s.get(ReservationImport, res["id"])
        assert r.status == "linked" and r.linked_place_id == hotel and r.candidate_id is None


def test_linking_after_candidate_keeps_state_consistent(api, imported, seeded, database):
    tid = trip_id(imported)
    hotel = make_place(database, "Synthetic Later Hotel")
    res = _reservation(api, tid)
    assert api.post(f"{T(tid)}/reservations/{res['id']}/candidate").status_code == 201
    assert (
        api.post(f"{T(tid)}/reservations/{res['id']}/link", json={"place_id": hotel, "confirm": True}).status_code
        == 200
    )
    with database.sessionmaker() as s:
        r = s.get(ReservationImport, res["id"])
        assert r.status == "linked" and r.linked_place_id == hotel
        assert s.get(PlaceCandidate, r.candidate_id).status in ("linked", "rejected")
        assert s.get(Place, hotel).canonical_name == "Synthetic Later Hotel"


def test_cross_user_cannot_touch_reservations(api, other_api, imported, seeded, database):
    tid = trip_id(imported)
    hotel = make_place(database, "Synthetic Private Hotel")
    res = _reservation(api, tid, confirmation_number="SYNTHPRIV9876")
    rid = res["id"]
    assert other_api.get(f"{T(tid)}/reservations").status_code == 404
    assert other_api.post(f"{T(tid)}/reservations", json={"property_name": "Synthetic Intruder"}).status_code == 404
    assert (
        other_api.post(f"{T(tid)}/reservations/{rid}/link", json={"place_id": hotel, "confirm": True}).status_code
        == 404
    )
    assert other_api.post(f"{T(tid)}/reservations/{rid}/candidate").status_code == 404
    assert other_api.delete(f"{T(tid)}/reservations/{rid}").status_code == 404
    # with her own trip id, she still cannot reach alice's reservation id
    own = import_fixture(other_api)["id"]
    assert (
        other_api.post(f"{T(own)}/reservations/{rid}/link", json={"place_id": hotel, "confirm": True}).status_code
        == 404
    )
    assert other_api.post(f"{T(own)}/reservations/{rid}/candidate").status_code == 404
    assert other_api.delete(f"{T(own)}/reservations/{rid}").status_code == 404
    assert "Synthetic Linkable Inn" not in json.dumps(other_api.get(f"{T(own)}/reservations").json())
    # the same Idempotency-Key used by two users does not replay across users
    a = api.post(f"{T(tid)}/reservations", json={"property_name": "Synthetic Shared Key"}, key="qa-shared-key")
    m = other_api.post(f"{T(own)}/reservations", json={"property_name": "Synthetic Shared Key"}, key="qa-shared-key")
    assert a.status_code == m.status_code == 201 and a.json()["id"] != m.json()["id"]
    with database.sessionmaker() as s:
        r = s.get(ReservationImport, rid)
        assert r.status == "unmatched" and r.owner_id == "alice"


def test_trip_delete_cascades_all_private_reservation_data(api, imported, seeded, database):
    tid = trip_id(imported)
    hotel = make_place(database, "Synthetic Cascade Hotel")
    before = catalog_count(database)
    a = _reservation(api, tid, "Synthetic Cascade Hotel")
    b = _reservation(api, tid, "Synthetic Cascade Other")
    api.post(f"{T(tid)}/reservations/{a['id']}/link", json={"place_id": hotel, "confirm": True})
    api.post(f"{T(tid)}/reservations/{b['id']}/candidate")
    with database.sessionmaker() as s:
        assert s.scalar(select(func.count()).select_from(ReservationMatch)) > 0
    assert api.delete(T(tid)).status_code == 204
    with database.sessionmaker() as s:
        for model in (ReservationImport, ReservationMatch, PlaceCandidate):
            assert s.scalar(select(func.count()).select_from(model)) == 0, model.__name__
        recs = s.scalars(select(IdempotencyRecord).where(IdempotencyRecord.endpoint.startswith("reservation"))).all()
        assert recs == []
        assert s.get(Place, hotel) is not None
    assert catalog_count(database) == before
    assert api.get(f"{T(tid)}/reservations").status_code == 404


def test_delete_single_reservation_removes_matches_and_candidate(api, imported, seeded, database):
    tid = trip_id(imported)
    res = _reservation(api, tid, "Rodeway Inn")
    api.post(f"{T(tid)}/reservations/{res['id']}/candidate", key="qa-del-cand")
    assert api.delete(f"{T(tid)}/reservations/{res['id']}").status_code == 204
    with database.sessionmaker() as s:
        for model in (ReservationImport, ReservationMatch, PlaceCandidate):
            assert s.scalar(select(func.count()).select_from(model)) == 0, model.__name__
    # replaying the old key must not resurrect a response for a deleted reservation
    replay = api.post(f"{T(tid)}/reservations/{res['id']}/candidate", key="qa-del-cand")
    assert replay.status_code == 404


# =====================================================================================================
# resolve_place through every path
# =====================================================================================================
def _names(version):
    return [(s["stop_key"], s["place_name"]) for d in version["content"]["days"] for s in d["stops"]]


def test_manual_resolve_place_matrix(api, imported, draft, seeded, database):
    tid, vid = trip_id(imported), draft["id"]
    v0 = get_version(api, tid, vid)
    key = stop_key(v0, "Hoover Dam")
    keep = make_place(database, "Synthetic Resolve Keep", place_type="landmark")
    merged = make_place(database, "Synthetic Resolve Merged", place_type="landmark", merge_into=keep)
    retired = make_place(database, "Synthetic Resolve Retired", place_type="landmark", status="retired")
    for bad in (merged, retired, NIL, "not-a-place"):
        r = ops(api, tid, vid, [{"op": "resolve_place", "stop_key": key, "place_id": bad}])
        assert r.status_code == 422 and r.json()["detail"]["code"] == "PLACE_NOT_LINKABLE", bad
    for bad in ("x" * 37, ""):
        assert ops(api, tid, vid, [{"op": "resolve_place", "stop_key": key, "place_id": bad}]).status_code == 422
    assert (
        ops(api, tid, vid, [{"op": "resolve_place", "stop_key": "no-such-stop", "place_id": keep}]).status_code == 422
    )
    assert get_version(api, tid, vid)["revision"] == v0["revision"]  # every failure left the draft untouched
    # an op list where one op is bad is rejected atomically
    hoover = slug_id(database, "hoover-dam")
    r = ops(api, tid, vid, [{"op": "resolve_place", "stop_key": key, "place_id": hoover},
                            {"op": "resolve_place", "stop_key": key, "place_id": merged}])  # fmt: skip
    assert r.status_code == 422 and get_version(api, tid, vid)["revision"] == v0["revision"]
    ok = ops(api, tid, vid, [{"op": "resolve_place", "stop_key": key, "place_id": hoover}])
    assert ok.status_code == 200
    v1 = ok.json()["version"]
    assert _names(v1) == _names(v0)
    unlink = ops(api, tid, vid, [{"op": "resolve_place", "stop_key": key, "place_id": None}])
    assert unlink.status_code == 200 and _names(unlink.json()["version"]) == _names(v0)
    assert any(i["subject"] == key for i in issues(unlink.json()["validation"], "PLACE_UNRESOLVED"))


def test_manual_resolve_to_candidate_place_is_flagged(api, imported, draft, seeded, database):
    tid, vid = trip_id(imported), draft["id"]
    key = stop_key(get_version(api, tid, vid), "Hoover Dam")
    r = ops(api, tid, vid, [{"op": "resolve_place", "stop_key": key,
                             "place_id": slug_id(database, "rodeway-inn-page")}])  # fmt: skip
    assert r.status_code == 200
    assert issues(r.json()["validation"], "PLACE_REF_CANDIDATE")


def test_resolve_place_on_imported_version_rejected(api, imported, seeded, database):
    tid, vid = trip_id(imported), imported["imported_version_id"]
    v = get_version(api, tid, vid)
    key = stop_key(v, "Hoover Dam")
    r = ops(api, tid, vid, [{"op": "resolve_place", "stop_key": key, "place_id": slug_id(database, "hoover-dam")}])
    assert r.status_code in (409, 422)
    assert get_version(api, tid, vid)["content"] == v["content"]


class ScriptedClient:
    model_id = "qa-scripted-places"

    def __init__(self, reply):
        self.reply = reply

    def complete(self, prompt: str) -> str:
        return self.reply(json.loads(prompt))


def test_ai_proposal_cannot_resolve_place():
    holder = {}

    def reply(prompt):
        key = prompt["itinerary_stops"][0]["stop_key"]
        return json.dumps({"ops": [{"op": "resolve_place", "stop_key": key, "place_id": holder["pid"]}]})

    with fresh_client(model_client=ScriptedClient(reply)) as client:
        with client.app.state.db.sessionmaker() as s:
            load_fixture(s)
            s.commit()
            holder["pid"] = pid(s, "hoover-dam")
        api = Api(client, "qa-ai")
        trip = import_fixture(api)
        tid = trip["id"]
        vid = new_draft(api, tid, trip["imported_version_id"])["id"]
        assert grant(api, tid, "ai_edit_proposals").status_code == 201
        before = get_version(api, tid, vid)
        p = api.post(f"{T(tid)}/versions/{vid}/proposals",
                     json={"text": "link the first stop to Hoover Dam", "proposer": "ai",
                           "expected_revision": before["revision"]})  # fmt: skip
        assert p.status_code == 201, p.text
        body = p.json()
        assert body["status"] != "pending" and body["ops"] == []
        assert api.post(f"{T(tid)}/proposals/{body['id']}/apply",
                        json={"expected_revision": before["revision"]}).status_code == 409  # fmt: skip
        assert get_version(api, tid, vid)["content"] == before["content"]


def test_rule_proposal_cannot_resolve_place_even_if_parser_emits_it(api, imported, draft, seeded, database,
                                                                     monkeypatch):  # fmt: skip
    tid, vid = trip_id(imported), draft["id"]
    before = get_version(api, tid, vid)
    key = stop_key(before, "Hoover Dam")
    hoover = slug_id(database, "hoover-dam")
    monkeypatch.setattr(rule_parser, "parse", lambda it, text: SimpleNamespace(
        ops=[{"op": "resolve_place", "stop_key": key, "place_id": hoover}], status="parsed", messages=[]))  # fmt: skip
    p = api.post(f"{T(tid)}/versions/{vid}/proposals",
                 json={"text": "link Hoover Dam", "proposer": "rule", "expected_revision": before["revision"]})  # fmt: skip
    assert p.status_code == 201
    assert p.json()["status"] == "invalid" and p.json()["ops"] == []
    assert get_version(api, tid, vid)["content"] == before["content"]


@pytest.mark.parametrize("text", ["link Hoover Dam to place 1", "resolve Hoover Dam", "set Hoover Dam place " + NIL])
def test_real_rule_parser_never_emits_resolve_place(api, imported, draft, seeded, text):
    it = Itinerary.model_validate(get_version(api, trip_id(imported), draft["id"])["content"])
    assert all(o.get("op") != "resolve_place" for o in rule_parser.parse(it, text).ops)


@pytest.mark.parametrize("origin", ["rule_parser", "mock_ai", "import", "unknown"])
def test_preview_and_apply_reject_resolve_place_for_non_manual_origins(api, imported, draft, seeded, origin):
    it = Itinerary.model_validate(get_version(api, trip_id(imported), draft["id"])["content"])
    with pytest.raises(OpError):
        apply_ops(it, parse_ops([{"op": "resolve_place", "stop_key": it.days[0].stops[0].stop_key,
                                  "place_id": NIL}]), origin)  # fmt: skip


def test_suggestions_endpoint_never_links(api, imported, draft, seeded):
    tid, vid = trip_id(imported), draft["id"]
    before = get_version(api, tid, vid)
    sug = api.get(f"{T(tid)}/versions/{vid}/place-suggestions").json()["stops"]
    assert sug and all(r["auto_link"] is False for r in sug)
    after = get_version(api, tid, vid)
    assert after["revision"] == before["revision"] and after["content"] == before["content"]


# =====================================================================================================
# property: /v1/places/* never leaks another user's reservation text
# =====================================================================================================
@pytest.fixture(scope="module")
def privacy_env():
    with fresh_client() as client:
        with client.app.state.db.sessionmaker() as s:
            load_fixture(s)
            s.commit()
            all_ids = list(s.scalars(select(Place.id)))
        alice, mallory = Api(client, "qa-alice"), Api(client, "qa-mallory")
        tid = import_fixture(alice)["id"]
        import_fixture(mallory)
        yield alice, mallory, tid, all_ids


_marker = st.text(alphabet="bcdfghjkmnpqrstvwxz", min_size=6, max_size=10)


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow,
                                                                   HealthCheck.function_scoped_fixture])  # fmt: skip
@given(marker=_marker, link=st.booleans(), conf=st.text(alphabet="0123456789", min_size=8, max_size=12))
def test_property_place_endpoints_never_contain_reservation_text(privacy_env, marker, link, conf):
    alice, mallory, tid, all_ids = privacy_env
    name = f"Synthetic {marker} Retreat"
    street = f"{marker} Synthetic Street"
    res = alice.post(f"{T(tid)}/reservations", json={
        "property_name": name, "street": street, "locality": f"Synthetic {marker}ville",
        "confirmation_number": conf, "check_in_date": "2026-10-24", "check_out_date": "2026-10-25",
    })  # fmt: skip
    assert res.status_code == 201, res.text
    rid = res.json()["id"]
    if link:
        hotel_like = [m["place_id"] for m in res.json()["matches"]]
        if hotel_like:
            alice.post(f"{T(tid)}/reservations/{rid}/link", json={"place_id": hotel_like[0], "confirm": True})
    else:
        alice.post(f"{T(tid)}/reservations/{rid}/candidate")
    secrets = [marker, conf, street]
    for who in (mallory, alice):
        for q, cand in itertools.product((name, marker, street), (False, True)):
            r = who.get("/v1/places/search", params={"q": q, "include_candidates": cand})
            assert r.status_code == 200
            body = {k: v for k, v in r.json().items() if k != "query"}  # the echo of the caller's own query
            text = json.dumps(body).lower()
            assert not any(s_.lower() in text for s_ in secrets), (q, text[:300])
            for sug in r.json()["suggestions"]:
                assert sug["place_id"] in all_ids  # only catalog places, never private candidates
    for place_id in all_ids[:: max(1, len(all_ids) // 8)]:
        for path in (f"/v1/places/{place_id}", f"/v1/places/{place_id}/narration"):
            text = mallory.get(path).text.lower()
            assert not any(s_.lower() in text for s_ in secrets), path
