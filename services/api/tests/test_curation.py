"""T-CR005-C1 curation slice: sources with content hashes, licence-gated snapshots, fact proposals, the
admin review queue, explicit approval, revision history, freshness, conflicts and audit."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models import UserRole
from app.places.curation_api import clock
from app.places.models import CurationAuditEvent, DataProvider, FactProposal, Place, PlaceFact, Source, SourceSnapshot
from app.retention import purge_expired
from tests.conftest import Api

NOW = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
NNPR_URL = "https://navajonationparks.org/navajo-tribal-parks/lake-powell/"
GUIDE_QUOTE = "Tour guides are mandatory in Antelope Canyon."


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.fixture
def at(client):
    """Pin the curation clock: `at(datetime)` moves it."""
    state = {"now": NOW}
    client.app.dependency_overrides[clock] = lambda: state["now"]

    def move(now: datetime) -> None:
        state["now"] = now

    yield move
    client.app.dependency_overrides.pop(clock, None)


def grant(database, user: str, *roles: str) -> None:
    from app.models import User

    with database.sessionmaker() as s:
        if s.get(User, user) is None:
            s.add(User(id=user))
            s.flush()
        for r in roles:
            s.add(UserRole(user_id=user, role=r, granted_by="test"))
        s.commit()


@pytest.fixture
def curator(client, database, seeded, at) -> Api:
    grant(database, "cora", "curator")
    return Api(client, "cora")


@pytest.fixture
def admin(client, database, seeded, at) -> Api:
    grant(database, "ada", "curation_admin")
    return Api(client, "ada")


@pytest.fixture
def admin2(client, database, seeded, at) -> Api:
    grant(database, "abe", "curation_admin")
    return Api(client, "abe")


def place_id(database, slug: str) -> str:
    with database.sessionmaker() as s:
        return s.scalars(select(Place.id).where(Place.slug == slug)).one()


def register(api: Api, *, url: str = NNPR_URL, retrieved: datetime = NOW - timedelta(hours=1), text: str | None = None,
             provider: str = "official-web", snapshot: bool = True, **kw: Any):  # fmt: skip
    text = text if text is not None else f"Lake Powell Navajo Tribal Park. {GUIDE_QUOTE} Retrieved {retrieved}."
    body = {"provider_id": provider, "source_type": "official_web", "url": url, "title": "Lake Powell Navajo Tribal Park",
            "retrieved_at": retrieved.isoformat(), "content_sha256": sha(text), **kw}  # fmt: skip
    if snapshot:
        body["snapshot_text"] = text
    return api.post("/v1/curation/sources", json=body)


def propose(api: Api, pid: str, **kw: Any):
    body = {"key": "guided_access_required", "value": True, "claim_status": "verified", "evidence": GUIDE_QUOTE,
            "expires_at": (NOW + timedelta(days=7)).isoformat(), "confidence": 0.9, **kw}  # fmt: skip
    return api.post(f"/v1/curation/places/{pid}/fact-proposals", json=body)


def facts(api: Api, pid: str) -> dict[str, Any]:
    r = api.get(f"/v1/places/{pid}")
    assert r.status_code == 200, r.text
    return r.json()["facts"]


# --- authorization -----------------------------------------------------------------------------------------
ADMIN_ONLY = {"/v1/curation/queue", "/v1/curation/audit", "/v1/curation/fact-proposals/{proposal_id}/approve",
              "/v1/curation/fact-proposals/{proposal_id}/reject"}  # fmt: skip


def curation_routes(client) -> list[tuple[str, str]]:
    paths = client.app.openapi()["paths"]
    return [(m.upper(), path) for path, ops in paths.items() if path.startswith("/v1/curation") for m in ops]


def call(api: Api, method: str, path: str):
    url = re.sub(r"\{[^}]+\}", "00000000-0000-4000-8000-000000000000", path)
    return api.get(url) if method == "GET" else api.post(url, json={})


def test_every_curation_route_requires_a_role(client, database, seeded, at):
    routes = curation_routes(client)
    assert len(routes) == 8, routes  # new routes must be added to this enumeration deliberately
    grant(database, "cora", "curator")
    traveler, cur = Api(client, "alice"), Api(client, "cora")
    for method, path in routes:
        r = call(traveler, method, path)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "CURATION_FORBIDDEN", (method, path, r.text)
        anon = client.request(method, re.sub(r"\{[^}]+\}", "x", path), json={})
        assert anon.status_code == 401, (method, path)
        r = call(cur, method, path)
        if path in ADMIN_ONLY:
            assert r.status_code == 403, (method, path)
        else:
            assert r.status_code != 403, (method, path)


def test_roles_cannot_be_granted_over_http(client):
    assert not any("role" in p for p in client.app.openapi()["paths"])


# --- sources, hashes and snapshots ------------------------------------------------------------------------------
def test_register_source_with_hash_and_licensed_snapshot(curator):
    r = register(curator)
    assert r.status_code == 201, r.text
    body = r.json()
    assert re.fullmatch(r"[0-9a-f]{64}", body["content_sha256"])
    assert body["registered_by"] == "cora"
    snap = body["snapshot"]
    assert snap["status"] == "available" and snap["media_type"] == "text/plain"
    # official-web licence: 30-day cache, measured from retrieval
    assert snap["expires_at"] == (NOW - timedelta(hours=1) + timedelta(days=30)).isoformat()
    assert curator.get(f"/v1/curation/sources/{body['id']}").json()["content_sha256"] == body["content_sha256"]


@pytest.mark.parametrize(
    ("change", "code", "status"),
    [
        ({"content_sha256": "0" * 64}, "SNAPSHOT_HASH_MISMATCH", 422),
        ({"provider_id": "no-such-provider"}, "PROVIDER_UNKNOWN", 422),
        ({"retrieved_at": (NOW + timedelta(hours=1)).isoformat()}, "RETRIEVED_IN_FUTURE", 422),
        ({"retrieved_at": (NOW - timedelta(days=31)).isoformat()}, "SNAPSHOT_PAST_CACHE_LIMIT", 422),
    ],
)
def test_source_registration_rejections(curator, change, code, status):
    text = f"Lake Powell. {GUIDE_QUOTE}"
    body = {"provider_id": "official-web", "source_type": "official_web", "url": NNPR_URL,
            "retrieved_at": (NOW - timedelta(hours=1)).isoformat(), "content_sha256": sha(text),
            "snapshot_text": text}  # fmt: skip
    body.update(change)
    r = curator.post("/v1/curation/sources", json=body)
    assert r.status_code == status, r.text
    assert r.json()["detail"]["code"] == code


@pytest.mark.parametrize(
    "change",
    [
        {"content_sha256": "A" * 64},  # uppercase hex is not the canonical form
        {"content_sha256": "abc"},
        {"retrieved_at": "2026-10-21T10:00:00"},  # naive timestamps are ambiguous
        {"url": "javascript:alert(1)"},
        {"source_type": "rumour"},
        {"unexpected": 1},
    ],
)
def test_source_registration_schema_rejections(curator, change):
    body = {"provider_id": "official-web", "source_type": "official_web", "url": NNPR_URL,
            "retrieved_at": (NOW - timedelta(hours=1)).isoformat(), "content_sha256": sha("x"), **change}  # fmt: skip
    assert curator.post("/v1/curation/sources", json=body).status_code == 422


@pytest.fixture
def no_storage_provider(database):
    with database.sessionmaker() as s:
        s.add(DataProvider(id="no-store", name="No-store Maps", license_terms="Display only; do not store.",
                           storage_allowed=False, max_cache_seconds=None, redistribution_allowed=False,
                           attribution_required=True, attribution_text="No-store Maps"))  # fmt: skip
        s.commit()


def test_snapshot_refused_when_licence_forbids_storage_but_hash_is_kept(curator, no_storage_provider, database):
    r = register(curator, provider="no-store", url="https://maps.example/x")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "SNAPSHOT_NOT_PERMITTED"
    r = register(curator, provider="no-store", url="https://maps.example/x", snapshot=False)
    assert r.status_code == 201 and r.json()["snapshot"] is None
    with database.sessionmaker() as s:
        assert s.scalars(select(SourceSnapshot)).all() == []


def test_duplicate_retrieval_is_refused(curator):
    assert register(curator).status_code == 201
    r = register(curator)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "SOURCE_EXISTS"


def test_snapshot_text_is_not_stored_in_idempotency_records(curator, database):
    from app.models import IdempotencyRecord

    text = f"UNIQUE-MARKER-{'z' * 50}. {GUIDE_QUOTE}"
    assert register(curator, text=text).status_code == 201
    with database.sessionmaker() as s:
        rec = s.scalars(select(IdempotencyRecord).where(IdempotencyRecord.endpoint == "curation:source")).one()
        assert "UNIQUE-MARKER" not in str(rec.response)


# --- acceptance: re-checking a stale fact ------------------------------------------------------------------------
def test_recheck_of_stale_fact_creates_next_version_after_explicit_approval(curator, admin, database):
    pid = place_id(database, "lower-antelope-canyon")
    before = facts(curator, pid)["guided_access_required"]
    assert before["facts"][0]["freshness"] == "stale"  # seeded 2026-10-12 with a 7-day expiry
    assert before["facts"][0]["value_status"] == "unknown"  # stale facts are reported as unknown

    src = register(curator).json()
    p = propose(curator, pid, source_id=src["id"])
    assert p.status_code == 201, p.text
    p = p.json()
    assert p["status"] == "pending" and p["published"] is False
    assert p["evidence_check"] == "matched_snapshot"
    assert p["checked_at"] == src["retrieved_at"]  # server-derived, never client-set
    # Nothing is published until approval.
    assert facts(curator, pid)["guided_access_required"]["facts"][0]["freshness"] == "stale"

    r = admin.post(f"/v1/curation/fact-proposals/{p['id']}/approve", json={"note": "re-checked page"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "approved" and out["decided_by"] == "ada"
    assert out["fact"]["version"] == 2 and out["fact"]["supersedes_id"] == before["facts"][0]["id"]

    after = facts(curator, pid)["guided_access_required"]
    assert after["status"] == "known" and len(after["facts"]) == 1
    f = after["facts"][0]
    assert (f["version"], f["freshness"], f["value"]) == (2, "fresh", True)
    assert f["source"]["content_sha256"] == src["content_sha256"]  # hash in fact provenance
    assert f["evidence"] == GUIDE_QUOTE

    h = curator.get(f"/v1/curation/places/{pid}/facts/guided_access_required/history").json()
    assert [(v["version"], v["is_current"]) for v in h["versions"]] == [(1, False), (2, True)]
    assert h["versions"][0]["superseded_by_id"] == h["versions"][1]["id"]
    assert h["versions"][0]["freshness"] == "stale" and h["versions"][0]["value"] is True  # kept for audit
    assert [x["status"] for x in h["proposals"]] == ["approved"]


def test_reusing_an_old_retrieval_cannot_launder_freshness(curator, database):
    """checked_at comes from the source's retrieval time, so citing the 2026-10-12 page cannot produce a
    fact that looks checked today."""
    pid = place_id(database, "lower-antelope-canyon")
    with database.sessionmaker() as s:
        old = s.scalars(select(Source).where(Source.url == NNPR_URL)).one()
    # Access fact: the 7-day curation policy from the 2026-10-12 retrieval ended on 2026-10-19.
    r = propose(curator, pid, source_id=old.id, expires_at=(NOW + timedelta(days=60)).isoformat())
    assert r.status_code == 422 and r.json()["detail"]["code"] == "FACT_ALREADY_STALE"
    # Slower-changing key: still capped from the retrieval, never from "now".
    r = propose(curator, pid, key="name_origin", value="x", claim_status="unverified", evidence=None,
                source_id=old.id, expires_at=(NOW + timedelta(days=60)).isoformat())  # fmt: skip
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["checked_at"].startswith("2026-10-12")
    assert p["expires_at"].startswith("2026-11-11")  # 30 days from retrieval (policy and licence)


# --- proposal validation ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"evidence": None}, "FACT_EVIDENCE_REQUIRED"),
        ({"evidence": "Guides are optional."}, "EVIDENCE_NOT_IN_SNAPSHOT"),
        ({"key": "price", "claim_status": "unverified", "evidence": None}, "FACT_KEY_FORBIDDEN"),
        ({"key": "nightly_rate", "claim_status": "unverified", "evidence": None}, "FACT_KEY_FORBIDDEN"),
        ({"source_id": None}, "FACT_SOURCE_REQUIRED"),
        ({"source_id": "missing"}, "SOURCE_UNKNOWN"),
        ({"expires_at": (NOW - timedelta(days=2)).isoformat()}, "FACT_EXPIRY_ORDER"),
        ({"expires_at": (NOW - timedelta(minutes=30)).isoformat()}, "FACT_ALREADY_STALE"),
    ],
)
def test_bad_proposals_are_rejected_before_queueing(curator, database, change, code):
    pid = place_id(database, "lower-antelope-canyon")
    src = register(curator).json()
    r = propose(curator, pid, **{"source_id": src["id"], **change})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == code
    with database.sessionmaker() as s:
        assert s.scalars(select(FactProposal)).all() == []


def test_licence_forbidding_storage_rejects_facts(curator, no_storage_provider, database):
    src = register(curator, provider="no-store", url="https://maps.example/x", snapshot=False).json()
    r = propose(curator, place_id(database, "lower-antelope-canyon"), source_id=src["id"], evidence=None,
                claim_status="unverified")  # fmt: skip
    assert r.status_code == 422 and r.json()["detail"]["code"] == "LICENSE_FORBIDS_STORAGE"


def test_unsourced_known_value_is_refused_and_only_unknown_may_be_unsourced(curator, admin2, database):
    """Review H2: an unsourced '24 hours' with a 10-year expiry must never be publishable as known and fresh."""
    pid = place_id(database, "hoover-dam")
    r = propose(curator, pid, key="opening_hours", value="24 hours", claim_status="unverified", evidence=None,
                expires_at=(NOW + timedelta(days=3650)).isoformat())  # fmt: skip
    assert r.status_code == 422 and r.json()["detail"]["code"] == "FACT_SOURCE_REQUIRED"
    r = propose(curator, pid, key="opening_hours", value=None, claim_status="unverified", evidence=None,
                expires_at=None)  # fmt: skip
    assert r.status_code == 201 and r.json()["value_status"] == "unknown" and r.json()["expires_at"] is None


def test_expiry_is_capped_by_curation_policy_from_retrieval(curator, database):
    """Review H2: no 10-year expiry even when the provider licence has no cache limit."""
    pid = place_id(database, "hoover-dam")
    text = "Hoover Dam visitor information."
    src = register(curator, provider="iso3166", url="https://example.org/no-cap", text=text).json()
    far = (NOW + timedelta(days=3650)).isoformat()
    p = propose(curator, pid, key="visitor_note", value="x", claim_status="unverified", evidence=None,
                source_id=src["id"], expires_at=far).json()  # fmt: skip
    assert p["expires_at"] == (NOW - timedelta(hours=1) + timedelta(days=30)).isoformat()
    p = propose(curator, pid, key="opening_hours", value="9-5", claim_status="unverified", evidence=None,
                source_id=src["id"], expires_at=far).json()  # fmt: skip
    assert p["expires_at"] == (NOW - timedelta(hours=1) + timedelta(days=7)).isoformat()


def test_duplicate_pending_proposal_and_idempotent_replay(curator, database):
    pid = place_id(database, "lower-antelope-canyon")
    src = register(curator).json()
    body = {"key": "guided_access_required", "value": True, "claim_status": "verified", "evidence": GUIDE_QUOTE,
            "expires_at": (NOW + timedelta(days=7)).isoformat(), "confidence": 0.9, "source_id": src["id"]}  # fmt: skip
    a = curator.post(f"/v1/curation/places/{pid}/fact-proposals", json=body, key="propose-key-1")
    b = curator.post(f"/v1/curation/places/{pid}/fact-proposals", json=body, key="propose-key-1")
    assert a.status_code == b.status_code == 201 and a.json()["id"] == b.json()["id"]
    assert b.headers.get("Idempotent-Replay") == "true"
    c = curator.post(f"/v1/curation/places/{pid}/fact-proposals", json=body)
    assert c.status_code == 409 and c.json()["detail"]["code"] == "PROPOSAL_DUPLICATE"


def test_merged_place_cannot_be_curated(curator, database):
    pid = place_id(database, "lower-antelope-canyon")
    with database.sessionmaker() as s:
        target = s.scalars(select(Place).where(Place.status == "active", Place.id != pid)).first()
        p = s.get(Place, pid)
        p.status, p.merged_into_id = "merged", target.id
        s.commit()
    src = register(curator).json()
    r = propose(curator, pid, source_id=src["id"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PLACE_NOT_CURATABLE"


# --- approval rules ---------------------------------------------------------------------------------------------------
@pytest.fixture
def pending(curator, database) -> dict[str, Any]:
    pid = place_id(database, "lower-antelope-canyon")
    src = register(curator).json()
    r = propose(curator, pid, source_id=src["id"])
    assert r.status_code == 201, r.text
    return r.json()


def test_curator_cannot_approve_and_admin_cannot_approve_own_proposal(client, database, admin, admin2, seeded):
    grant(database, "cora", "curator")
    pid = place_id(database, "lower-antelope-canyon")
    src = register(admin).json()
    own = propose(admin, pid, source_id=src["id"]).json()
    r = admin.post(f"/v1/curation/fact-proposals/{own['id']}/approve", json={})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "SELF_APPROVAL_FORBIDDEN"
    r = admin.post(f"/v1/curation/fact-proposals/{own['id']}/reject", json={"note": "mine"})
    assert r.json()["detail"]["code"] == "SELF_APPROVAL_FORBIDDEN"
    assert Api(client, "cora").post(f"/v1/curation/fact-proposals/{own['id']}/approve", json={}).status_code == 403
    assert admin2.post(f"/v1/curation/fact-proposals/{own['id']}/approve", json={}).status_code == 200


def test_four_eyes_is_also_a_database_constraint(database, pending):
    with database.sessionmaker() as s:
        p = s.get(FactProposal, pending["id"])
        p.status, p.decided_by, p.decided_at = "rejected", p.proposed_by, NOW
        with pytest.raises(IntegrityError):
            s.commit()


def test_reject_needs_a_reason_and_decisions_are_final(admin, pending, curator, database):
    url = f"/v1/curation/fact-proposals/{pending['id']}"
    assert admin.post(f"{url}/reject", json={}).status_code == 422
    r = admin.post(f"{url}/reject", json={"note": "Quote is from a different canyon"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    for action, body in (("approve", {}), ("reject", {"note": "again"})):
        r = admin.post(f"{url}/{action}", json=body)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "PROPOSAL_ALREADY_DECIDED"
    pid = place_id(database, "lower-antelope-canyon")
    assert facts(curator, pid)["guided_access_required"]["facts"][0]["version"] == 1  # nothing published


def test_proposal_that_expires_before_approval_cannot_be_published(admin, pending, at):
    at(NOW + timedelta(days=8))
    r = admin.post(f"/v1/curation/fact-proposals/{pending['id']}/approve", json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PROPOSAL_STALE"


def test_unknown_proposal_is_404(admin):
    r = admin.post("/v1/curation/fact-proposals/nope/approve", json={})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "PROPOSAL_NOT_FOUND"


def test_older_retrieval_never_supersedes_a_newer_one(curator, admin, database):
    pid = place_id(database, "lower-antelope-canyon")
    old = register(curator, retrieved=NOW - timedelta(days=3)).json()
    new = register(curator, retrieved=NOW - timedelta(hours=2)).json()
    p_old = propose(curator, pid, source_id=old["id"]).json()
    p_new = propose(curator, pid, source_id=new["id"]).json()
    assert admin.post(f"/v1/curation/fact-proposals/{p_new['id']}/approve", json={}).status_code == 200
    r = admin.post(f"/v1/curation/fact-proposals/{p_old['id']}/approve", json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "FACT_OLDER_THAN_CURRENT"
    r = propose(curator, pid, source_id=old["id"], key="guided_access_required")
    assert r.status_code == 409  # still pending (duplicate) or older than current; never queued twice
    current = facts(curator, pid)["guided_access_required"]["facts"]
    assert [f["checked_at"] for f in current] == [new["retrieved_at"]]


# --- conflicts ------------------------------------------------------------------------------------------------------
def test_conflicting_source_requires_acknowledgement_and_is_shown_as_conflicting(curator, admin, database):
    pid = place_id(database, "seven-magic-mountains")  # 'artist' = 'Ugo Rondinone' from sevenmagicmountains.com
    text = "Seven Magic Mountains is a work by Someone Else."
    src = register(curator, url="https://example.org/smm-article", text=text).json()
    p = propose(curator, pid, key="artist", value="Someone Else", claim_status="disputed", evidence=None,
                source_id=src["id"], expires_at=(NOW + timedelta(days=10)).isoformat()).json()  # fmt: skip
    assert len(p["conflicts"]) == 1 and p["conflicts"][0]["value"] == "Ugo Rondinone"
    assert p["conflicts"][0]["kind"] == "conflict" and p["requires_acknowledgement"] == [p["conflicts"][0]["fact_id"]]

    q = admin.get("/v1/curation/queue").json()
    assert [x["id"] for x in q["pending_proposals"]] == [p["id"]]

    url = f"/v1/curation/fact-proposals/{p['id']}/approve"
    r = admin.post(url, json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ACKNOWLEDGEMENT_REQUIRED"
    assert r.json()["detail"]["changes"][0]["value"] == "Ugo Rondinone"
    r = admin.post(url, json={"acknowledged_fact_ids": ["some-other-fact"]})
    assert r.status_code == 409  # acknowledgement must name exactly the disagreeing facts
    r = admin.post(url, json={"acknowledged_fact_ids": p["requires_acknowledgement"],
                              "note": "both published; readers see the dispute"})  # fmt: skip
    assert r.status_code == 200 and r.json()["conflicts_acknowledged"] is True

    assert facts(curator, pid)["artist"]["status"] == "conflicting"  # never silently resolved
    q = admin.get("/v1/curation/queue").json()
    assert [(c["key"], len(c["facts"])) for c in q["conflicts"]] == [("artist", 2)]
    assert q["pending_proposals"] == []


def test_agreeing_source_is_not_a_conflict(curator, database):
    pid = place_id(database, "seven-magic-mountains")
    text = "Seven Magic Mountains by Ugo Rondinone."
    src = register(curator, url="https://example.org/agree", text=text).json()
    p = propose(curator, pid, key="artist", value="Ugo Rondinone", claim_status="unverified", evidence=None,
                source_id=src["id"], expires_at=(NOW + timedelta(days=10)).isoformat()).json()  # fmt: skip
    assert p["conflicts"] == []


# --- review queue and freshness ------------------------------------------------------------------------------------
STALE_KEYS = {
    ("Lower Antelope Canyon", "guided_access_required"),
    ("Lake Mead National Recreation Area", "seasonal_closure_policy"),
    ("Arizona Hot Springs Trail", "trail_maintenance"),
    ("Arizona Hot Springs Trail", "difficulty"),
}


def test_queue_lists_access_and_safety_facts_expiring_2026_10_19(admin, at):
    at(datetime(2026, 10, 14, tzinfo=UTC))
    q = admin.get("/v1/curation/queue").json()
    expiring = {(f["place_name"], f["key"]) for f in q["expiring_facts"]}
    assert expiring == STALE_KEYS
    assert {f["expires_at"] for f in q["expiring_facts"]} == {"2026-10-19T22:00:00+00:00"}
    assert q["stale_facts"] == []


def test_queue_lists_them_as_stale_after_expiry(admin):
    q = admin.get("/v1/curation/queue").json()
    assert {(f["place_name"], f["key"]) for f in q["stale_facts"]} == STALE_KEYS
    assert all(f["freshness"] == "stale" for f in q["stale_facts"])
    assert q["window_days"] == 7
    assert admin.get("/v1/curation/queue?window_days=30").json()["expiring_facts"]  # 2026-11-11 expiries
    assert admin.get("/v1/curation/queue?window_days=0").status_code == 422


def test_queue_never_exposes_private_user_data(admin, api, imported):
    r = api.post(f"/v1/trips/{imported['id']}/reservations", json={"property_name": "Secret Family Cabin 77",
                                                                   "confirmation_number": "ABCD123456"})  # fmt: skip
    assert r.status_code == 201
    api.post(f"/v1/trips/{imported['id']}/reservations/{r.json()['id']}/candidate")
    text = admin.get("/v1/curation/queue").text
    assert "Secret Family Cabin" not in text and "ABCD" not in text and imported["id"] not in text
    assert {c["name"] for c in admin.get("/v1/curation/queue").json()["candidate_places"]} >= {"Rodeway Inn"}


# --- audit, retention ----------------------------------------------------------------------------------------------
def test_every_curation_write_is_audited(curator, admin, database, client):
    pid = place_id(database, "lower-antelope-canyon")
    src = register(curator).json()
    p1 = propose(curator, pid, source_id=src["id"]).json()
    admin.post(f"/v1/curation/fact-proposals/{p1['id']}/approve", json={})
    src2 = register(curator, url="https://example.org/other", text="Other page.").json()
    p2 = propose(curator, pid, key="difficulty", value="easy", claim_status="unverified", evidence=None,
                 source_id=src2["id"]).json()  # fmt: skip
    admin.post(f"/v1/curation/fact-proposals/{p2['id']}/reject", json={"note": "not about this canyon"})
    log = admin.get("/v1/curation/audit").json()
    assert sorted((e["actor"], e["action"]) for e in log) == sorted([
        ("cora", "source.registered"), ("cora", "source.registered"), ("cora", "fact.proposed"),
        ("cora", "fact.proposed"), ("ada", "fact.approved"), ("ada", "fact.rejected"),
    ])  # fmt: skip
    assert sorted(e["action"] for e in admin.get(f"/v1/curation/audit?entity_id={p1['id']}").json()) == [
        "fact.approved", "fact.proposed"]  # fmt: skip
    # A failed write leaves no audit row.
    propose(curator, pid, source_id=src["id"], evidence="not in the page")
    assert len(admin.get("/v1/curation/audit").json()) == 6
    # Deleting the curator's personal account does not erase who published shared facts.
    assert curator.delete("/v1/me").status_code == 204
    assert len(admin.get("/v1/curation/audit").json()) == 6
    with database.sessionmaker() as s:
        assert s.scalars(select(UserRole).where(UserRole.user_id == "cora")).all() == []  # role removed with user


def test_snapshots_are_purged_when_the_licence_cache_ends(curator, database):
    register(curator)
    with database.sessionmaker() as s:
        assert purge_expired(s, NOW)["snapshots_deleted"] == 0
        assert purge_expired(s, NOW + timedelta(days=31))["snapshots_deleted"] == 1
        assert s.scalars(select(SourceSnapshot)).all() == []
        assert s.scalars(select(Source).where(Source.registered_by == "cora")).one().content_sha256  # hash kept


def test_policy_ttl_makes_an_old_retrieval_stale_on_arrival(curator, admin, database, at):
    pid = place_id(database, "lower-antelope-canyon")
    src = register(curator, retrieved=NOW - timedelta(days=29)).json()
    at(NOW + timedelta(days=2))  # snapshot expired (30-day licence)
    r = propose(curator, pid, source_id=src["id"], expires_at=(NOW + timedelta(days=3)).isoformat())
    assert r.status_code == 422 and r.json()["detail"]["code"] == "FACT_ALREADY_STALE"


def test_published_fact_rows_are_never_updated_in_place(curator, admin, database):
    pid = place_id(database, "lower-antelope-canyon")
    with database.sessionmaker() as s:
        v1 = s.scalars(select(PlaceFact).where(PlaceFact.place_id == pid,
                                               PlaceFact.fact_key == "guided_access_required")).one()  # fmt: skip
        snapshot_v1 = (v1.value, v1.evidence, v1.checked_at, v1.version, v1.source_id)
    p = propose(curator, pid, source_id=register(curator).json()["id"]).json()
    admin.post(f"/v1/curation/fact-proposals/{p['id']}/approve", json={})
    with database.sessionmaker() as s:
        again = s.get(PlaceFact, v1.id)
        assert (again.value, again.evidence, again.checked_at, again.version, again.source_id) == snapshot_v1
        assert again.is_current is False
        assert s.scalars(select(CurationAuditEvent)).all()


# --- regressions from the independent review (2026-10-21) ----------------------------------------------------
def approve(api, proposal: dict[str, Any], **body: Any):
    return api.post(f"/v1/curation/fact-proposals/{proposal['id']}/approve", json=body)


@pytest.mark.parametrize("tz", ["Asia/Tokyo", "America/Denver", "America/Los_Angeles", "America/Phoenix"])
def test_non_utc_offsets_are_stored_as_utc(curator, admin, database, tz):
    """H1: SQLite drops offsets; a +09:00 retrieval must not become a future-dated checked_at."""
    pid = place_id(database, "lower-antelope-canyon")
    local = (NOW - timedelta(minutes=1)).astimezone(ZoneInfo(tz))
    src = register(curator, retrieved=local).json()
    assert src["retrieved_at"] == (NOW - timedelta(minutes=1)).isoformat()
    assert src["snapshot"]["expires_at"] == (NOW - timedelta(minutes=1) + timedelta(days=30)).isoformat()
    p = propose(curator, pid, source_id=src["id"],
                expires_at=(NOW + timedelta(days=3)).astimezone(ZoneInfo(tz)).isoformat()).json()  # fmt: skip
    assert p["checked_at"] == (NOW - timedelta(minutes=1)).isoformat()
    assert p["expires_at"] == (NOW + timedelta(days=3)).isoformat()
    assert approve(admin, p).status_code == 200
    f = facts(curator, pid)["guided_access_required"]["facts"][0]
    assert f["checked_at"] == (NOW - timedelta(minutes=1)).isoformat()


def _set_provider(database, provider_id: str, **terms: Any) -> None:
    with database.sessionmaker() as s:
        prov = s.get(DataProvider, provider_id)
        for k, v in terms.items():
            setattr(prov, k, v)
        s.commit()


def test_licence_shortened_after_proposal_blocks_stale_publication(curator, admin, database, pending):
    """M1: approval re-applies the provider's *current* cap; it never publishes an already-stale fact."""
    _set_provider(database, "official-web", max_cache_seconds=1800)  # retrieval was 1 h ago
    r = approve(admin, pending)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PROPOSAL_STALE"
    _set_provider(database, "official-web", max_cache_seconds=0)
    r = approve(admin, pending)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "FACT_EXPIRY_ORDER"  # not a 500
    _set_provider(database, "official-web", storage_allowed=False, max_cache_seconds=2592000)
    r = approve(admin, pending)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "LICENSE_FORBIDS_STORAGE"
    pid = place_id(database, "lower-antelope-canyon")
    assert facts(curator, pid)["guided_access_required"]["facts"][0]["version"] == 1


@pytest.mark.parametrize("terms", [{"storage_allowed": False}, {"max_cache_seconds": 600}])
def test_snapshots_follow_licence_changes(curator, database, terms):
    """M2: revoked storage or a newly shortened cap removes held snapshots."""
    src = register(curator).json()
    _set_provider(database, "official-web", **terms)
    assert curator.get(f"/v1/curation/sources/{src['id']}").json()["snapshot"]["status"] == "expired"
    with database.sessionmaker() as s:
        assert purge_expired(s, NOW)["snapshots_deleted"] == 1
        assert s.scalars(select(SourceSnapshot)).all() == []


def test_two_contents_for_one_url_at_the_same_instant_are_refused(curator):
    """M3: same retrieved_at with a different hash cannot be ordered."""
    assert register(curator, text=f"Version A. {GUIDE_QUOTE}").status_code == 201
    r = register(curator, text=f"Version B. {GUIDE_QUOTE}")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "RETRIEVAL_TIME_CLASH"


def test_same_document_value_change_requires_acknowledgement(curator, admin, database):
    """M3: a newer retrieval that flips the published value shows what it replaces and needs acknowledgement."""
    pid = place_id(database, "lower-antelope-canyon")
    first = register(curator, retrieved=NOW - timedelta(hours=3)).json()
    p1 = propose(curator, pid, source_id=first["id"]).json()
    assert approve(admin, p1).status_code == 200
    text = "Lake Powell Navajo Tribal Park. Guided tours are optional this season."
    second = register(curator, text=text).json()
    p2 = propose(curator, pid, source_id=second["id"], value=False, evidence="Guided tours are optional").json()
    assert [c["kind"] for c in p2["conflicts"]] == ["supersedes_different_value"]
    assert p2["conflicts"][0]["value"] is True
    assert approve(admin, p2).json()["detail"]["code"] == "ACKNOWLEDGEMENT_REQUIRED"
    r = approve(admin, p2, acknowledged_fact_ids=p2["requires_acknowledgement"])
    assert r.status_code == 200, r.text
    f = facts(curator, pid)["guided_access_required"]
    assert f["status"] == "known" and [x["value"] for x in f["facts"]] == [False]


@pytest.mark.parametrize("evidence", ["a", "Tour", "   guides  "])
def test_trivial_evidence_is_refused(curator, database, evidence):
    """M4: a one-letter quote 'matches' any page."""
    src = register(curator).json()
    r = propose(curator, place_id(database, "lower-antelope-canyon"), source_id=src["id"], evidence=evidence)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "EVIDENCE_TOO_SHORT"


def test_html_snapshot_is_matched_on_visible_text(curator, database):
    """M4: markup and entities neither break nor fake a match."""
    page = (
        "<html><body><p>Tour guides are <b>mandatory</b> in Antelope&nbsp;Canyon.</p>"
        "<script>var s = 'Guides are optional';</script></body></html>"
    )
    src = register(curator, text=page, snapshot_media_type="text/html").json()
    pid = place_id(database, "lower-antelope-canyon")
    ok = propose(curator, pid, source_id=src["id"], evidence="Tour guides are mandatory in Antelope Canyon.")
    assert ok.status_code == 201 and ok.json()["evidence_check"] == "matched_snapshot"
    bad = propose(curator, pid, key="difficulty", value="easy", source_id=src["id"], evidence="Guides are optional")
    assert bad.json()["detail"]["code"] == "EVIDENCE_NOT_IN_SNAPSHOT"


def test_admin_who_registered_the_source_cannot_approve(curator, admin, admin2, database):
    """M5: four eyes covers the evidence chain, not just the proposal."""
    pid = place_id(database, "lower-antelope-canyon")
    src = register(admin).json()
    p = propose(curator, pid, source_id=src["id"]).json()
    r = approve(admin, p)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "SELF_APPROVAL_FORBIDDEN"
    r = approve(admin2, p)
    assert r.status_code == 200 and r.json()["auth_mode"] == "dev"  # dev identities are recorded as such


def test_duplicate_pending_proposal_is_a_database_constraint(database, pending):
    """M6: the pending-duplicate check is backed by a unique index, not only application code."""
    with database.sessionmaker() as s:
        p = s.get(FactProposal, pending["id"])
        cols = {c.name: getattr(p, c.name) for c in FactProposal.__table__.columns if c.name != "id"}
        s.add(FactProposal(**cols))
        with pytest.raises(IntegrityError):
            s.commit()


def test_tracking_parameters_do_not_split_a_document(curator, admin, database):
    """L1: an older retrieval at URL?utm_source=x is the same document and cannot overtake a newer one."""
    pid = place_id(database, "lower-antelope-canyon")
    newer = register(curator, retrieved=NOW - timedelta(hours=1)).json()
    tracked = NNPR_URL + "?utm_source=x#top"
    older = register(curator, url=tracked, retrieved=NOW - timedelta(hours=5)).json()
    assert older["url"] == tracked  # stored exactly as submitted
    p_new = propose(curator, pid, source_id=newer["id"]).json()
    assert approve(admin, p_new).status_code == 200
    r = propose(curator, pid, source_id=older["id"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "FACT_OLDER_THAN_CURRENT"


def test_language_tags_are_normalised(curator, database):
    """L2: 'EN' and 'en' are the same language, so conflicts are still found."""
    pid = place_id(database, "seven-magic-mountains")
    src = register(curator, url="https://example.org/lang", text="Seven Magic Mountains.").json()
    p = propose(curator, pid, key="artist", value="Someone Else", claim_status="unverified", evidence=None,
                source_id=src["id"], language="EN").json()  # fmt: skip
    assert p["language"] == "en" and len(p["conflicts"]) == 1
    bad = propose(curator, pid, key="artist", value="x", claim_status="unverified", evidence=None,
                  source_id=src["id"], language="en_US; drop")  # fmt: skip
    assert bad.status_code == 422


def test_integral_floats_are_not_conflicts(curator, admin, database):
    """L3: 100 and 100.0 are the same value."""
    pid = place_id(database, "hoover-dam")
    a = register(curator, url="https://example.org/a", text="Height 100.").json()
    b = register(curator, url="https://example.org/b", text="Height 100.0.").json()
    pa = propose(curator, pid, key="height_m", value=100, claim_status="unverified", evidence=None,
                 source_id=a["id"]).json()  # fmt: skip
    assert approve(admin, pa).status_code == 200
    pb = propose(curator, pid, key="height_m", value=100.0, claim_status="unverified", evidence=None,
                 source_id=b["id"]).json()  # fmt: skip
    assert pb["conflicts"] == []


def test_grant_role_script_audits_only_real_changes(database, monkeypatch):
    """L6: no audit row for a no-op grant/revoke; long ids are not truncated; ids are validated."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "grant_role.py"
    spec = importlib.util.spec_from_file_location("grant_role", path)
    assert spec and spec.loader
    gr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gr)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database.engine.url.render_as_string(hide_password=False))
    user = "u" * 64
    assert gr.main(["grant", "--user", user, "--role", "curator", "--by", "t-1"]) == 0
    assert gr.main(["grant", "--user", user, "--role", "curator", "--by", "t-1"]) == 0
    assert gr.main(["revoke", "--user", "nobody", "--role", "curator", "--by", "t-2"]) == 0
    with database.sessionmaker() as s:
        events = s.scalars(select(CurationAuditEvent)).all()
        assert [(e.action, e.entity_id) for e in events] == [("role.granted", user)]
    with pytest.raises(SystemExit):
        gr.main(["grant", "--user", "bad id'", "--role", "curator", "--by", "t-3"])
