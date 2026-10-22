"""QA: every /v1 route that takes another user's ids returns 404 (enumerated from the OpenAPI schema
so new routes cannot silently escape this test), with no state change and no existence leak."""

from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any

import pytest

from app.services import CONSENT_POLICY_VERSION, CONSENT_TEXTS
from tests.conftest import Api

from ._util import T, get_version, grant, import_fixture, issues, new_draft, validation

PARAM_RE = re.compile(r"{(\w+)}")
# place_id is the shared catalog (not owner-scoped), so catalog routes are excluded by design.
ID_PARAMS = {"trip_id", "version_id", "booking_id", "traveler_id", "proposal_id", "reservation_id"}
LEGACY_PREFIXES = ("/v1/trips/pilot",)


def _routes(client) -> list[tuple[str, str]]:
    out = []
    for path, methods in client.app.openapi()["paths"].items():
        if not path.startswith("/v1/") or path.startswith(LEGACY_PREFIXES):
            continue
        for m in methods:
            out.append((m.upper(), path))
    return out


def _bodies(s: dict[str, Any]) -> dict[tuple[str, str], Any]:
    consent = {
        "scope": "ai_edit_proposals",
        "policy_version": CONSENT_POLICY_VERSION,
        "consent_text_sha256": hashlib.sha256(CONSENT_TEXTS["ai_edit_proposals"].encode()).hexdigest(),
    }
    base = "/v1/trips/{trip_id}"
    return {
        ("POST", f"{base}/bookings/{{booking_id}}/timezone"): {
            "iana_zone": "America/Phoenix",
            "expected_revision": s["booking_rev"],
            "confirm": True,
        },
        ("POST", f"{base}/travelers"): {"label": "intruder"},
        ("PATCH", f"{base}/travelers/{{traveler_id}}"): {"expected_revision": s["traveler_rev"], "label": "pwned"},
        ("POST", f"{base}/consents"): consent,
        ("POST", f"{base}/versions"): {"base_version_id": s["imported_version_id"]},
        ("POST", f"{base}/versions/{{version_id}}/ops"): {
            "expected_revision": s["rev"],
            "ops": [{"op": "set_note", "day_date": "2026-10-21", "text": "pwned"}],
        },
        ("POST", f"{base}/versions/{{version_id}}/acknowledgements"): {
            "fingerprints": [s["fingerprint"]],
            "resolution": "acknowledged",
        },
        ("POST", f"{base}/versions/{{version_id}}/publish"): {
            "approve": True,
            "expected_revision": s["rev"],
            "content_sha256": s["sha"],
        },
        ("POST", f"{base}/versions/{{version_id}}/reject"): {"expected_revision": s["rev"]},
        ("POST", f"{base}/versions/{{version_id}}/proposals"): {
            "text": "skip Hoover Dam",
            "expected_revision": s["rev"],
        },
        ("POST", f"{base}/proposals/{{proposal_id}}/apply"): {"expected_revision": s["rev"]},
        ("POST", f"{base}/assist"): {
            "text": "remove Hoover Dam",
            "version_id": s["version_id"],
            "expected_revision": s["rev"],
        },
        ("POST", f"{base}/reservations"): {"property_name": "Synthetic Inn"},
        ("POST", f"{base}/reservations/{{reservation_id}}/link"): {"place_id": "x", "confirm": True},
        ("POST", f"{base}/reservations/{{reservation_id}}/candidate"): {},
    }


def _alice_state(api: Api) -> dict[str, Any]:
    trip = import_fixture(api)
    tid = trip["id"]
    d = new_draft(api, tid, trip["imported_version_id"])
    trav = api.post(f"{T(tid)}/travelers", json={"label": "Kid", "allergies": ["peanut"]}).json()
    assert grant(api, tid, "ai_edit_proposals").status_code == 201
    prop = api.post(
        f"{T(tid)}/versions/{d['id']}/proposals", json={"text": "skip Hoover Dam", "expected_revision": d["revision"]}
    )
    booking = api.get(f"{T(tid)}/bookings").json()[0]
    reservation = api.post(f"{T(tid)}/reservations", json={"property_name": "Synthetic Inn"}).json()
    v = get_version(api, tid, d["id"])
    return {
        "trip_id": tid,
        "imported_version_id": trip["imported_version_id"],
        "version_id": d["id"],
        "booking_id": booking["id"],
        "booking_rev": booking["revision"],
        "traveler_id": trav["id"],
        "traveler_rev": trav["revision"],
        "proposal_id": prop.json()["id"],
        "reservation_id": reservation["id"],
        "place_id": str(uuid.uuid4()),  # catalog routes: identity is still required
        "scope": "ai_edit_proposals",
        "rev": v["revision"],
        "sha": v["content_sha256"],
        "fingerprint": issues(validation(api, tid, d["id"]), "ROUTING_UNKNOWN")[0]["fingerprint"],
    }


def _snapshot(api: Api, s: dict[str, Any]) -> Any:
    tid = s["trip_id"]
    return (
        api.get(T(tid)).json(),
        api.get(f"{T(tid)}/versions").json(),
        get_version(api, tid, s["version_id"]),
        api.get(f"{T(tid)}/bookings").json(),
        api.get(f"{T(tid)}/travelers").json(),
        api.get(f"{T(tid)}/consents").json(),
        api.get(f"{T(tid)}/audit").json(),
        api.get(f"{T(tid)}/reservations").json(),
        [i["acknowledged"] for i in validation(api, tid, s["version_id"])["issues"]],
    )


def _call(actor: Api, method: str, url: str, body: Any):
    if method == "GET":
        return actor.get(url)
    if method == "DELETE":
        return actor.delete(url)
    if method == "PATCH":
        return actor.patch(url, json=body)
    return actor.post(url, json=body)


def test_every_route_with_foreign_ids_returns_404(api, other_api, client):
    s = _alice_state(api)
    before = _snapshot(api, s)
    bodies = _bodies(s)
    covered = 0
    for method, path in _routes(client):
        params = set(PARAM_RE.findall(path))
        if path.startswith("/v1/curation/"):
            continue  # role-gated shared-catalog routes, not owner-scoped: covered by tests/test_curation.py
        if not params & ID_PARAMS:
            continue
        unknown = params - ID_PARAMS - {"scope", "part"}
        assert not unknown, f"QA table needs ids for {unknown} in {method} {path}"
        if (
            method in ("POST", "PATCH")
            and (method, path) not in bodies
            and not path.endswith("/proposals/{proposal_id}/reject")
        ):
            pytest.fail(f"New write route {method} {path} is not covered by the QA authorization table")
        # Offline package parts: a real part name and a well-formed package id, so only ownership can fail.
        url = path.format(**{p: ("bookings" if p == "part" else s[p]) for p in params})
        if path.endswith("/offline-package/parts/{part}"):
            url += "?package_id=" + "0" * 64
        r = _call(other_api, method, url, bodies.get((method, path)))
        assert r.status_code == 404, (method, path, r.status_code, r.text)
        assert "peanut" not in r.text and s["trip_id"] not in r.text.replace(url, "")
        covered += 1
    assert covered >= 25
    assert _snapshot(api, s) == before


def test_own_trip_with_foreign_sub_ids_returns_404(api, other_api, client):
    s = _alice_state(api)
    mine = _alice_state(other_api)  # mallory's own, fully valid trip
    before = _snapshot(api, s)
    bodies = _bodies(s)
    for method, path in _routes(client):
        params = set(PARAM_RE.findall(path))
        sub = params & (ID_PARAMS - {"trip_id"})
        if "trip_id" not in params or not sub:
            continue
        ids = {p: s[p] for p in params}
        ids["trip_id"] = mine["trip_id"]
        if "scope" in params:
            ids["scope"] = "ai_edit_proposals"
        r = _call(other_api, method, path.format(**ids), bodies.get((method, path)))
        assert r.status_code == 404, (method, path, r.status_code, r.text)
    assert _snapshot(api, s) == before


def test_cross_trip_ids_of_same_user_return_404(api, client):
    a = _alice_state(api)
    b = _alice_state(api)
    for method, path in _routes(client):
        params = set(PARAM_RE.findall(path))
        sub = params & (ID_PARAMS - {"trip_id"})
        if "trip_id" not in params or not sub:
            continue
        ids = {p: a[p] for p in params}
        ids["trip_id"] = b["trip_id"]
        r = _call(api, method, path.format(**ids), _bodies(a).get((method, path)))
        assert r.status_code == 404, (method, path, r.status_code, r.text)


def test_foreign_ids_via_body_and_query_return_404(api, other_api):
    s = _alice_state(api)
    mine = _alice_state(other_api)
    r = other_api.post(f"{T(mine['trip_id'])}/versions", json={"base_version_id": s["version_id"]})
    assert r.status_code == 404
    r = other_api.get(f"{T(mine['trip_id'])}/versions/{mine['version_id']}/diff", params={"against": s["version_id"]})
    assert r.status_code == 404
    fp = s["fingerprint"]  # same fixture => same fingerprint text, but acks are per trip
    r = other_api.post(
        f"{T(mine['trip_id'])}/versions/{mine['version_id']}/acknowledgements",
        json={"fingerprints": [fp], "resolution": "acknowledged"},
    )
    assert r.status_code == 200
    alice_issue = next(i for i in validation(api, s["trip_id"], s["version_id"])["issues"] if i["fingerprint"] == fp)
    assert alice_issue["acknowledged"] is False


def test_not_owned_is_indistinguishable_from_missing(api, other_api):
    s = _alice_state(api)
    foreign = other_api.get(T(s["trip_id"]))
    missing = other_api.get(T(str(uuid.uuid4())))
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


def test_every_v1_route_requires_identity(client, api):
    s = _alice_state(api)
    bodies = _bodies(s)
    bodies[("POST", "/v1/trips/import")] = {"source_label": "x", "payload_text": "{}"}
    for method, path in _routes(client):
        if path.startswith("/v1/meta/") or path == "/v1/emergency/us":
            continue
        params = set(PARAM_RE.findall(path))
        url = path.format(**{p: s.get(p, "00000000-0000-4000-8000-000000000000") for p in params})
        headers = {"Idempotency-Key": f"anon-{uuid.uuid4()}"}
        r = client.request(method, url, json=bodies.get((method, path)), headers=headers)
        assert r.status_code == 401, (method, path, r.status_code)
    r = client.get("/v1/trips", headers={"X-Dev-User": "alice' OR '1'='1"})
    assert r.status_code == 422


def test_legacy_endpoints_expose_no_user_data(client, api):
    s = _alice_state(api)
    for url in ("/v1/trips/pilot", "/v1/trips/pilot/validation", "/v1/emergency/us"):
        r = client.get(url)
        assert r.status_code == 200 and s["trip_id"] not in r.text and "peanut" not in r.text
    em = client.get("/v1/emergency/us").json()
    assert em["automatic_dispatch"] is False and em["last_known_location"] is None
