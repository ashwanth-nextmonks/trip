"""API contract + integration tests for M1 (SQLite by default; TEST_DATABASE_URL for PostgreSQL)."""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import select, update

from app.config import FIXTURE_PATH
from app.models import ImmutableRecordError, RawImport, TripVersion
from app.services import CONSENT_POLICY_VERSION, CONSENT_TEXTS

FIXTURE_BYTES = FIXTURE_PATH.read_bytes()


def T(trip):
    return f"/v1/trips/{trip['id']}"


def stop_key(version, name):
    return next(s["stop_key"] for d in version["content"]["days"] for s in d["stops"] if s["place_name"] == name)


def grant(api, trip, scope):
    text = CONSENT_TEXTS[scope]
    return api.post(
        f"{T(trip)}/consents",
        json={
            "scope": scope,
            "policy_version": CONSENT_POLICY_VERSION,
            "consent_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        },
    )


# --- auth / isolation ---------------------------------------------------------------------------
def test_requires_dev_user(client):
    assert client.get("/v1/trips").status_code == 401


def test_other_users_cannot_see_trip(api, other_api, imported):
    assert other_api.get(T(imported)).status_code == 404
    assert other_api.get(f"{T(imported)}/versions").status_code == 404
    assert other_api.get(f"{T(imported)}/raw-imports").status_code == 404


def test_writes_require_idempotency_key(client, imported):
    r = client.post(f"{T(imported)}/travelers", json={"label": "A"}, headers={"X-Dev-User": "alice"})
    assert r.status_code == 422


# --- import immutability ------------------------------------------------------------------------
def test_raw_import_byte_identical(api, imported):
    raw = api.get(f"{T(imported)}/raw-imports").json()
    assert len(raw) == 1
    assert raw[0]["payload_text"].encode("utf-8") == FIXTURE_BYTES
    assert raw[0]["payload_sha256"] == hashlib.sha256(FIXTURE_BYTES).hexdigest()
    assert raw[0]["intact"] is True


def test_raw_import_and_imported_version_cannot_be_modified(api, imported, database):
    with database.sessionmaker() as s:
        row = s.scalars(select(RawImport)).one()
        row.payload_text = "{}"
        with pytest.raises(ImmutableRecordError):
            s.flush()
        s.rollback()
        v1 = s.get(TripVersion, imported["imported_version_id"])
        v1.content = {"tampered": True}
        with pytest.raises(ImmutableRecordError):
            s.flush()
        s.rollback()
        s.delete(s.scalars(select(RawImport)).one())
        with pytest.raises(ImmutableRecordError):
            s.flush()


def test_tampered_raw_import_blocks_publish(api, imported, draft, database):
    with database.sessionmaker() as s:  # simulate out-of-band DB tampering (bypasses ORM guard)
        s.execute(update(RawImport).values(payload_text="{}"))
        s.commit()
    v = api.get(f"{T(imported)}/versions/{draft['id']}/validation").json()
    assert any(i["code"] == "RAW_IMPORT_HASH_MISMATCH" and i["severity"] == "critical" for i in v["issues"])


def test_import_rejects_bad_payloads(api):
    assert api.post("/v1/trips/import", json={"source_label": "x", "payload_text": "not json"}).status_code == 422
    r = api.post("/v1/trips/import", json={"source_label": "x", "payload_text": '{"days": []}'})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "IMPORT_SCHEMA_INVALID"


def test_imported_bookings_are_user_declared_with_unknown_zone(api, imported):
    bookings = api.get(f"{T(imported)}/bookings").json()
    assert len(bookings) == 5
    assert all(
        b["status"] == "user_declared"
        and b["planned_tz"] is None
        and b["tz_status"] == "unknown"
        and b["time_provenance"] == "user_provided"
        for b in bookings
    )


# --- idempotency & concurrency ------------------------------------------------------------------
def test_idempotent_replay_and_key_reuse(api, imported):
    body = {"label": "Parent", "pace": "moderate"}
    a = api.post(f"{T(imported)}/travelers", json=body, key="idem-key-001")
    b = api.post(f"{T(imported)}/travelers", json=body, key="idem-key-001")
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    assert b.headers.get("Idempotent-Replay") == "true"
    assert len(api.get(f"{T(imported)}/travelers").json()) == 1
    c = api.post(f"{T(imported)}/travelers", json={"label": "Other"}, key="idem-key-001")
    assert c.status_code == 422 and c.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_import_idempotent(api):
    a = api.post("/v1/trips/import-pilot-fixture", key="import-key-1").json()
    b = api.post("/v1/trips/import-pilot-fixture", key="import-key-1").json()
    assert a["id"] == b["id"] and len(api.get("/v1/trips").json()) == 1


def test_revision_conflict(api, imported, draft):
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    op = {"op": "set_note", "day_date": "2026-10-22", "text": "x"}
    assert (
        api.post(f"{T(imported)}/versions/{draft['id']}/ops", json={"expected_revision": 1, "ops": [op]}).status_code
        == 200
    )
    r = api.post(f"{T(imported)}/versions/{draft['id']}/ops", json={"expected_revision": v["revision"], "ops": [op]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "REVISION_CONFLICT"


# --- travelers & consent ------------------------------------------------------------------------
def test_traveler_crud_and_hard_delete(api, imported):
    r = api.post(f"{T(imported)}/travelers", json={"label": "Dog", "is_pet": True, "pet_species": "dog"})
    assert r.status_code == 201
    p = r.json()
    r = api.patch(f"{T(imported)}/travelers/{p['id']}", json={"expected_revision": 1, "pace": "relaxed"})
    assert r.status_code == 200 and r.json()["pace"] == "relaxed" and r.json()["revision"] == 2
    assert (
        api.patch(f"{T(imported)}/travelers/{p['id']}", json={"expected_revision": 1, "pace": "packed"}).status_code
        == 409
    )
    assert api.delete(f"{T(imported)}/travelers/{p['id']}").status_code == 204
    assert api.get(f"{T(imported)}/travelers").json() == []
    audit = api.get(f"{T(imported)}/audit").json()
    assert all("dog" not in str(e["payload"]).lower() for e in audit)  # no profile content in audit log


def test_traveler_rejects_unknown_fields(api, imported):
    r = api.post(f"{T(imported)}/travelers", json={"label": "A", "ssn": "123"})
    assert r.status_code == 422


def test_ai_proposal_requires_consent_and_revocation_is_immediate(api, imported, draft):
    url = f"{T(imported)}/versions/{draft['id']}/proposals"
    body = {"text": "let's skip Horseshoe Bend", "proposer": "ai", "expected_revision": 1}
    r = api.post(url, json=body)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"
    assert grant(api, imported, "share_profiles_with_ai").status_code == 409  # prerequisite
    assert grant(api, imported, "ai_edit_proposals").status_code == 201
    assert api.post(url, json=body).status_code == 201
    assert api.delete(f"{T(imported)}/consents/ai_edit_proposals").status_code == 200
    assert api.post(url, json=body).status_code == 403


def test_consent_must_match_exact_text(api, imported):
    r = api.post(
        f"{T(imported)}/consents",
        json={"scope": "ai_edit_proposals", "policy_version": CONSENT_POLICY_VERSION, "consent_text_sha256": "0" * 64},
    )
    assert r.status_code == 422


def test_rule_parser_needs_no_ai_consent(api, imported, draft):
    r = api.post(
        f"{T(imported)}/versions/{draft['id']}/proposals",
        json={"text": "skip Horseshoe Bend", "proposer": "rule", "expected_revision": 1},
    )
    assert r.status_code == 201 and r.json()["status"] == "pending"


# --- proposals ----------------------------------------------------------------------------------
def test_proposal_preview_does_not_mutate_and_apply_requires_fresh_revision(api, imported, draft):
    url = f"{T(imported)}/versions/{draft['id']}/proposals"
    p = api.post(url, json={"text": "skip Horseshoe Bend", "expected_revision": 1}).json()
    assert p["requires_user_approval"] is True
    assert p["preview"]["diff"]["lines"][0].startswith("Day 7 (2026-10-27): removed Horseshoe Bend")
    assert "22:00 (zone unknown) flight" in p["preview"]["diff"]["lines"][0]
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    assert v["revision"] == 1 and stop_key(v, "Horseshoe Bend")  # unchanged
    # a manual edit makes the proposal stale
    api.post(
        f"{T(imported)}/versions/{draft['id']}/ops",
        json={"expected_revision": 1, "ops": [{"op": "set_note", "day_date": "2026-10-21", "text": "n"}]},
    )
    r = api.post(f"{T(imported)}/proposals/{p['id']}/apply", json={"expected_revision": 2})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "PROPOSAL_STALE"


def test_apply_and_reject_proposal(api, imported, draft):
    url = f"{T(imported)}/versions/{draft['id']}/proposals"
    p = api.post(url, json={"text": "skip Horseshoe Bend", "expected_revision": 1}).json()
    r = api.post(f"{T(imported)}/proposals/{p['id']}/apply", json={"expected_revision": 1})
    assert r.status_code == 200
    v = r.json()["version"]
    assert v["status"] == "draft" and v["revision"] == 2  # applied to draft, not published
    assert all(s["place_name"] != "Horseshoe Bend" for s in v["content"]["days"][6]["stops"])
    assert api.post(f"{T(imported)}/proposals/{p['id']}/apply", json={"expected_revision": 2}).status_code == 409
    q = api.post(url, json={"text": "skip Hoover Dam", "expected_revision": 2}).json()
    assert api.post(f"{T(imported)}/proposals/{q['id']}/reject").json()["status"] == "rejected"


def test_unparsed_and_ambiguous_requests_change_nothing(api, imported, draft):
    url = f"{T(imported)}/versions/{draft['id']}/proposals"
    for text, status in (("make it more fun", "unparsed"), ("skip St. George", "ambiguous")):
        p = api.post(url, json={"text": text, "expected_revision": 1}).json()
        assert p["status"] == "no_changes" and p["parse_status"] == status and p["ops"] == []


def test_ai_proposer_disabled_returns_503(database):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import Api, make_settings

    app = create_app(make_settings(str(database.engine.url), ai="disabled"), database=database)
    with TestClient(app) as c:
        api = Api(c, "alice")
        trip = api.post("/v1/trips/import-pilot-fixture").json()
        d = api.post(f"/v1/trips/{trip['id']}/versions", json={"base_version_id": trip["imported_version_id"]}).json()
        grant(api, trip, "ai_edit_proposals")
        r = api.post(
            f"/v1/trips/{trip['id']}/versions/{d['id']}/proposals",
            json={"text": "skip Horseshoe Bend", "proposer": "ai", "expected_revision": 1},
        )
        assert r.status_code == 503
        assert c.get("/health").json()["ai_proposer"] == "disabled"


# --- manual edits -------------------------------------------------------------------------------
def test_manual_ops_return_diff_and_validation(api, imported, draft):
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    r = api.post(
        f"{T(imported)}/versions/{draft['id']}/ops",
        json={
            "expected_revision": 1,
            "ops": [
                {"op": "set_time", "stop_key": stop_key(v, "Riverside Walk"), "planned_local_time": "10:00"},
                {"op": "set_timezone", "stop_key": stop_key(v, "Riverside Walk"), "iana_zone": "America/Denver"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert "Riverside Walk: no time → 10:00 (America/Denver)" in body["diff"]["lines"][0]
    assert body["version"]["revision"] == 2


def test_cannot_edit_imported_version(api, imported):
    r = api.post(
        f"{T(imported)}/versions/{imported['imported_version_id']}/ops",
        json={"expected_revision": 1, "ops": [{"op": "set_note", "day_date": "2026-10-21", "text": "x"}]},
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "VERSION_NOT_EDITABLE"


def test_ops_schema_errors_are_422(api, imported, draft):
    r = api.post(
        f"{T(imported)}/versions/{draft['id']}/ops",
        json={"expected_revision": 1, "ops": [{"op": "move_booking", "booking_id": "x"}]},
    )
    assert r.status_code == 422


# --- publish gate -------------------------------------------------------------------------------
def _resolve_all(api, trip, version_id):
    """Simulate the user doing everything the app asks: confirm zones, then acknowledge."""
    for b in api.get(f"{T(trip)}/bookings").json():
        if b["tz_status"] == "user_confirmed":
            continue  # confirmed clocks are immutable
        # Arbitrary test input, not a statement about which clock any real operator uses.
        zone = "America/Phoenix" if b["kind"] == "tour" else "America/Los_Angeles"
        r = api.post(
            f"{T(trip)}/bookings/{b['id']}/timezone",
            json={"iana_zone": zone, "expected_revision": b["revision"], "confirm": True},
        )
        assert r.status_code == 200, r.text
    val = api.get(f"{T(trip)}/versions/{version_id}/validation").json()
    by_res = {"WEEKDAY_MISMATCH": "calendar_date_confirmed", "TZ_ARIZONA_DST_ADVISORY": "operator_clock_confirmed"}
    for code in {i["code"] for i in val["issues"] if i["ackable"] and i["blocking"]}:
        fps = [i["fingerprint"] for i in val["issues"] if i["code"] == code]
        r = api.post(
            f"{T(trip)}/versions/{version_id}/acknowledgements",
            json={"fingerprints": fps, "resolution": by_res.get(code, "acknowledged")},
        )
        assert r.status_code == 200, r.text
    return api.get(f"{T(trip)}/versions/{version_id}/validation").json()


def publish(api, trip, version_id):
    v = api.get(f"{T(trip)}/versions/{version_id}").json()
    return api.post(
        f"{T(trip)}/versions/{version_id}/publish",
        json={"approve": True, "expected_revision": v["revision"], "content_sha256": v["content_sha256"]},
    )


def test_fixture_cannot_publish_until_user_resolves_blockers(api, imported, draft):
    r = publish(api, imported, draft["id"])
    assert r.status_code == 409
    blocked = {b["code"] for b in r.json()["detail"]["blockers"]}
    assert {"WEEKDAY_MISMATCH", "TZ_UNRESOLVED", "ROUTING_UNKNOWN"} <= blocked
    tz = [b for b in r.json()["detail"]["blockers"] if b["code"] == "TZ_UNRESOLVED"]
    assert tz and not any(b["ackable"] for b in tz)  # zones must be confirmed, not just acknowledged


def test_non_ackable_issue_cannot_be_acknowledged(api, imported, draft):
    val = api.get(f"{T(imported)}/versions/{draft['id']}/validation").json()
    fp = next(i["fingerprint"] for i in val["issues"] if i["code"] == "TZ_UNRESOLVED")
    r = api.post(
        f"{T(imported)}/versions/{draft['id']}/acknowledgements",
        json={"fingerprints": [fp], "resolution": "acknowledged"},
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ISSUE_NOT_ACKABLE"


def test_weekday_ack_requires_explicit_date_confirmation(api, imported, draft):
    val = api.get(f"{T(imported)}/versions/{draft['id']}/validation").json()
    fp = next(i["fingerprint"] for i in val["issues"] if i["code"] == "WEEKDAY_MISMATCH")
    r = api.post(
        f"{T(imported)}/versions/{draft['id']}/acknowledgements",
        json={"fingerprints": [fp], "resolution": "acknowledged"},
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ACK_RESOLUTION_INVALID"


def test_full_flow_publishes_as_unverified_never_travel_ready(api, imported, draft):
    val = _resolve_all(api, imported, draft["id"])
    assert val["publishable"] is True and val["travel_ready"] is False
    bookings_before = api.get(f"{T(imported)}/bookings").json()
    r = publish(api, imported, draft["id"])
    assert r.status_code == 200, r.text
    assert r.json()["version"]["status"] == "published_unverified"
    approval = r.json()["version"]["approval"]
    assert approval["approved_by"] == "alice" and approval["bookings_sha256"]
    assert api.get(T(imported)).json()["published_version_id"] == draft["id"]
    assert api.get(f"{T(imported)}/bookings").json() == bookings_before
    # published version is frozen
    r = api.post(
        f"{T(imported)}/versions/{draft['id']}/ops",
        json={
            "expected_revision": r.json()["version"]["revision"],
            "ops": [{"op": "set_note", "day_date": "2026-10-21", "text": "x"}],
        },
    )
    assert r.status_code == 409


def test_publish_requires_explicit_approval_and_matching_hash(api, imported, draft):
    _resolve_all(api, imported, draft["id"])
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    url = f"{T(imported)}/versions/{draft['id']}/publish"
    assert (
        api.post(
            url, json={"approve": False, "expected_revision": v["revision"], "content_sha256": v["content_sha256"]}
        ).status_code
        == 422
    )
    r = api.post(url, json={"approve": True, "expected_revision": v["revision"], "content_sha256": "f" * 64})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CONTENT_MISMATCH"


def test_second_publish_supersedes_and_stale_draft_rejected(api, imported, draft):
    _resolve_all(api, imported, draft["id"])
    stale = api.post(f"{T(imported)}/versions", json={"base_version_id": imported["imported_version_id"]}).json()
    assert publish(api, imported, draft["id"]).status_code == 200
    r = publish(api, imported, stale["id"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "STALE_BASE"
    nxt = api.post(f"{T(imported)}/versions", json={"base_version_id": draft["id"]}).json()
    v = api.get(f"{T(imported)}/versions/{nxt['id']}").json()
    api.post(
        f"{T(imported)}/versions/{nxt['id']}/ops",
        json={"expected_revision": 1, "ops": [{"op": "remove_stop", "stop_key": stop_key(v, "Horseshoe Bend")}]},
    )
    _resolve_all(api, imported, nxt["id"])
    assert publish(api, imported, nxt["id"]).status_code == 200
    statuses = {x["id"]: x["status"] for x in api.get(f"{T(imported)}/versions").json()}
    assert statuses[draft["id"]] == "superseded" and statuses[nxt["id"]] == "published_unverified"
    assert statuses[imported["imported_version_id"]] == "imported"
    assert list(statuses.values()).count("published_unverified") == 1


def test_routing_ack_does_not_carry_to_new_leg(api, imported, draft):
    _resolve_all(api, imported, draft["id"])
    v = api.get(f"{T(imported)}/versions/{draft['id']}").json()
    api.post(
        f"{T(imported)}/versions/{draft['id']}/ops",
        json={
            "expected_revision": v["revision"],
            "ops": [{"op": "add_stop", "day_date": "2026-10-22", "place_name": "Synthetic Viewpoint"}],
        },
    )
    r = publish(api, imported, draft["id"])
    assert r.status_code == 409
    assert {b["code"] for b in r.json()["detail"]["blockers"]} == {"ROUTING_UNKNOWN"}


def test_reject_version(api, imported, draft):
    r = api.post(f"{T(imported)}/versions/{draft['id']}/reject", json={"expected_revision": 1})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert publish(api, imported, draft["id"]).status_code == 409


def test_booking_timezone_confirmation_never_changes_time_or_date(api, imported):
    b = api.get(f"{T(imported)}/bookings").json()[-1]
    r = api.post(
        f"{T(imported)}/bookings/{b['id']}/timezone",
        json={"iana_zone": "America/Los_Angeles", "expected_revision": 1, "confirm": True},
    )
    after = r.json()
    assert (after["planned_local_time"], after["day_date"], after["raw_text"]) == (
        b["planned_local_time"],
        b["day_date"],
        b["raw_text"],
    )
    assert after["tz_status"] == "user_confirmed"
    again = api.post(
        f"{T(imported)}/bookings/{b['id']}/timezone",
        json={"iana_zone": "America/Denver", "expected_revision": 2, "confirm": True},
    )
    assert again.status_code == 409 and again.json()["detail"]["code"] == "BOOKING_ALREADY_CONFIRMED"
    other = api.get(f"{T(imported)}/bookings").json()[0]
    bad = api.post(
        f"{T(imported)}/bookings/{other['id']}/timezone",
        json={"iana_zone": "Vegas/Strip", "expected_revision": 1, "confirm": True},
    )
    assert bad.status_code == 422


# --- deletion -----------------------------------------------------------------------------------
def test_delete_trip_purges_everything(api, imported, database):
    api.post(f"{T(imported)}/travelers", json={"label": "Kid", "age_years": 9, "allergies": ["peanut"]})
    assert api.delete(T(imported)).status_code == 204
    assert api.get(T(imported)).status_code == 404
    with database.sessionmaker() as s:
        assert s.scalars(select(RawImport)).all() == []
        assert s.scalars(select(TripVersion)).all() == []


def test_delete_me(api, other_api, imported):
    other = other_api.post("/v1/trips/import-pilot-fixture").json()
    assert api.delete("/v1/me").status_code == 204
    assert api.get("/v1/trips").json() == []
    assert other_api.get(f"/v1/trips/{other['id']}").status_code == 200


# --- meta / health ------------------------------------------------------------------------------
def test_health_reports_modes(client):
    h = client.get("/health").json()
    assert h["routing_provider"] == "none" and h["live_services"] is False and h["auth"] == "dev_stub"


def test_meta_endpoints(client):
    assert "items" in client.get("/v1/meta/edit-ops-schema").json()
    assert client.get("/v1/meta/parser-commands").json()["commands"]
    li = client.get("/v1/meta/live-intel-schema").json()
    assert li["status"] == "contracts_only_no_integrations" and "RouteLegFact" in li["models"]


def test_repeated_publishes_keep_exactly_one_published(api, imported):
    # Regression: superseding and publishing in one flush violated the partial unique index
    # whenever the new version's UUID sorted before the old one's.
    base = imported["imported_version_id"]
    for _ in range(8):
        d = api.post(f"{T(imported)}/versions", json={"base_version_id": base}).json()
        _resolve_all(api, imported, d["id"])
        assert publish(api, imported, d["id"]).status_code == 200
        base = d["id"]
    statuses = [v["status"] for v in api.get(f"{T(imported)}/versions").json()]
    assert statuses.count("published_unverified") == 1 and statuses.count("superseded") == 7
