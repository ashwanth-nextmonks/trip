"""QA: Idempotency-Key reuse across trips/endpoints/users, replays after errors, double publish,
deletion of stored responses, and a best-effort concurrent publish race (SQLite)."""

from __future__ import annotations

import threading

from sqlalchemy import select

from app.models import IdempotencyRecord, Trip
from tests.conftest import Api

from ._util import (
    T,
    ack_all,
    confirm_all_tz,
    fixture_zone,
    fresh_client,
    get_version,
    import_fixture,
    issues,
    new_draft,
    publish,
    validation,
)

ALLERGY = "QA-IDEM-ALLERGEN-3141"


def test_same_key_on_different_trips_is_rejected(api):
    a, b = import_fixture(api), import_fixture(api)
    r1 = api.post(f"{T(a['id'])}/travelers", json={"label": "P"}, key="idem-cross-trip-1")
    r2 = api.post(f"{T(b['id'])}/travelers", json={"label": "P"}, key="idem-cross-trip-1")
    assert r1.status_code == 201
    assert r2.status_code == 422 and r2.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert api.get(f"{T(b['id'])}/travelers").json() == []


def test_same_key_on_different_endpoints_is_rejected(api, imported):
    tid = imported["id"]
    d = api.post(f"{T(tid)}/versions", json={"base_version_id": imported["imported_version_id"]}, key="idem-cross-ep-1")
    assert d.status_code == 201
    r = api.post(f"{T(tid)}/versions/{d.json()['id']}/reject", json={"expected_revision": 1}, key="idem-cross-ep-1")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert get_version(api, tid, d.json()["id"])["status"] == "draft"


def test_keys_are_scoped_per_user(api, other_api):
    a = api.post("/v1/trips/import-pilot-fixture", key="shared-key-0001")
    m = other_api.post("/v1/trips/import-pilot-fixture", key="shared-key-0001")
    assert a.status_code == m.status_code == 201
    assert m.headers.get("Idempotent-Replay") is None
    assert a.json()["id"] != m.json()["id"]
    assert other_api.get(T(a.json()["id"])).status_code == 404


def test_replay_returns_identical_response_and_flags_it(api, imported):
    body = {"label": "P", "allergies": ["peanut"]}
    r1 = api.post(f"{T(imported['id'])}/travelers", json=body, key="idem-replay-001")
    r2 = api.post(f"{T(imported['id'])}/travelers", json=body, key="idem-replay-001")
    assert r1.json() == r2.json() and r2.headers.get("Idempotent-Replay") == "true"
    assert len(api.get(f"{T(imported['id'])}/travelers").json()) == 1


def test_failed_request_does_not_consume_key(api, imported, draft):
    """409 VALIDATION_BLOCKED must not be cached: after fixing the issues the same key + body publishes."""
    tid, vid = imported["id"], draft["id"]
    v = get_version(api, tid, vid)
    body = {"approve": True, "expected_revision": v["revision"], "content_sha256": v["content_sha256"]}
    first = api.post(f"{T(tid)}/versions/{vid}/publish", json=body, key="idem-publish-after-fix")
    assert first.status_code == 409 and first.json()["detail"]["code"] == "VALIDATION_BLOCKED"
    confirm_all_tz(api, tid, fixture_zone)
    ack_all(api, tid, vid)
    second = api.post(f"{T(tid)}/versions/{vid}/publish", json=body, key="idem-publish-after-fix")
    assert second.status_code == 200, second.text
    assert second.headers.get("Idempotent-Replay") is None


def test_acknowledgement_batch_is_all_or_nothing(api, imported, draft):
    tid, vid = imported["id"], draft["id"]
    fp = issues(validation(api, tid, vid), "ROUTING_UNKNOWN")[0]["fingerprint"]
    r = api.post(
        f"{T(tid)}/versions/{vid}/acknowledgements",
        json={"fingerprints": [fp, "0" * 32], "resolution": "acknowledged"},
    )
    assert r.status_code == 404
    still = next(i for i in validation(api, tid, vid)["issues"] if i["fingerprint"] == fp)
    assert still["acknowledged"] is False


def _ready_draft(api, imported, draft):
    confirm_all_tz(api, imported["id"], fixture_zone)
    ack_all(api, imported["id"], draft["id"])


def test_double_publish(api, imported, draft):
    tid, vid = imported["id"], draft["id"]
    _ready_draft(api, imported, draft)
    first = publish(api, tid, vid, key="idem-double-publish")
    assert first.status_code == 200, first.text
    replay = publish(api, tid, vid, key="idem-double-publish")
    # The draft is no longer a draft, so the body (same revision/sha) is identical -> replay.
    assert replay.status_code == 200 and replay.headers.get("Idempotent-Replay") == "true"
    again = publish(api, tid, vid)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "VERSION_NOT_EDITABLE"
    statuses = [v["status"] for v in api.get(f"{T(tid)}/versions").json()]
    assert statuses.count("published_unverified") + statuses.count("travel_ready") == 1


def test_second_draft_from_same_base_cannot_publish(api, imported, draft):
    tid = imported["id"]
    other = new_draft(api, tid, imported["imported_version_id"])
    _ready_draft(api, imported, draft)
    assert publish(api, tid, draft["id"]).status_code == 200
    ack_all(api, tid, other["id"])
    r = publish(api, tid, other["id"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "STALE_BASE"
    assert api.get(T(tid)).json()["published_version_id"] == draft["id"]


def test_deleting_trip_deletes_stored_responses(api, database):
    trip = import_fixture(api)
    tid = trip["id"]
    body = {"label": "Kid", "allergies": [ALLERGY]}
    assert api.post(f"{T(tid)}/travelers", json=body, key="idem-delete-trip-1").status_code == 201
    assert api.delete(T(tid)).status_code == 204
    with database.sessionmaker() as s:
        rows = s.scalars(select(IdempotencyRecord)).all()
        assert all(ALLERGY not in str(r.response) for r in rows)
        assert all(r.trip_id != tid for r in rows)
        assert s.get(Trip, tid) is None
    replay = api.post(f"{T(tid)}/travelers", json=body, key="idem-delete-trip-1")
    assert replay.status_code == 404 and ALLERGY not in replay.text


def test_deleting_traveler_deletes_stored_profile_responses(api, imported, database):
    tid = imported["id"]
    r = api.post(f"{T(tid)}/travelers", json={"label": "Kid", "allergies": [ALLERGY]}, key="idem-del-traveler-1")
    assert api.delete(f"{T(tid)}/travelers/{r.json()['id']}").status_code == 204
    with database.sessionmaker() as s:
        assert all(ALLERGY not in str(x.response) for x in s.scalars(select(IdempotencyRecord)))


def test_delete_me_erases_everything(api, other_api, imported, database):
    other = import_fixture(other_api)
    api.post(f"{T(imported['id'])}/travelers", json={"label": "Kid", "allergies": [ALLERGY]})
    assert api.delete("/v1/me").status_code == 204
    assert api.get("/v1/trips").json() == []
    with database.sessionmaker() as s:
        assert all(r.user_id != "alice" for r in s.scalars(select(IdempotencyRecord)))
    assert other_api.get(T(other["id"])).status_code == 200  # another user's data is untouched


def test_idempotency_key_header_validation(client, imported):
    h = {"X-Dev-User": "alice"}
    url = f"{T(imported['id'])}/travelers"
    assert client.post(url, json={"label": "x"}, headers=h).status_code == 422
    assert client.post(url, json={"label": "x"}, headers={**h, "Idempotency-Key": "short"}).status_code == 422
    assert client.post(url, json={"label": "x"}, headers={**h, "Idempotency-Key": "k" * 101}).status_code == 422


def test_concurrent_publish_race_publishes_once():
    """Best-effort race on SQLite (row locks are no-ops there); PostgreSQL behaviour is not covered here."""
    with fresh_client(raise_server_exceptions=False) as client:
        api = Api(client, "race-user")
        trip = import_fixture(api)
        tid = trip["id"]
        d1 = new_draft(api, tid, trip["imported_version_id"])
        d2 = new_draft(api, tid, trip["imported_version_id"])
        confirm_all_tz(api, tid, fixture_zone)
        ack_all(api, tid, d1["id"])
        ack_all(api, tid, d2["id"])
        results: list[int] = []
        barrier = threading.Barrier(4)

        def worker(vid: str) -> None:
            v = get_version(api, tid, vid)
            barrier.wait()
            r = api.post(
                f"{T(tid)}/versions/{vid}/publish",
                json={"approve": True, "expected_revision": v["revision"], "content_sha256": v["content_sha256"]},
            )
            results.append(r.status_code)

        threads = [threading.Thread(target=worker, args=(vid,)) for vid in (d1["id"], d2["id"], d1["id"], d2["id"])]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert set(results) <= {200, 409}, results  # never a 500 / lock error
        assert results.count(200) == 1, results
        published = [
            v for v in api.get(f"{T(tid)}/versions").json() if v["status"] in ("published_unverified", "travel_ready")
        ]
        assert len(published) == 1
