"""Independent QA review of WP-PROVIDERS-INTEGRATION: gaps not covered by test_providers_integration.py,
test_auth_oidc.py, test_ai_providers.py, test_migration_acceptance.py or qa/test_qa_providers_*.py.

- Tombstones (ADR 0003) under OIDC identities: owner-scoped by the internal account id, never by subject or header.
- Account erasure under OIDC: the derived account id, no tombstones, GET /v1/session creates no row.
- The AI responses the mobile app parses are `additionalProperties: true` objects in packages/contracts/openapi.json,
  so nothing checks them against apps/mobile/src/api/types.ts. These tests pin the exact key sets the app relies on.
- A production-shaped OIDC server with AI unset: AI is truthfully off end to end (no provider, no consent text).

Synthetic identities and synthetic tokens only."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import clock
from app.auth import OIDCTokenVerifier, oidc_user_id
from app.main import create_app
from app.models import TripTombstone, User
from tests.conftest import Api, make_settings
from tests.test_auth_oidc import AUD, ISS, BearerApi, FakeJwks, oidc_settings, token
from tests.test_curation import NOW

SUB_A, SUB_B = "qa-int-subject-a", "qa-int-subject-b"
NOT_FOUND = {"detail": {"code": "TRIP_NOT_FOUND", "message": "Trip not found"}}

# The exact shapes apps/mobile/src/api/types.ts declares (AiStatus, ConsentTexts, ConsentScope, ConsentGrant).
AI_STATUS_KEYS = {"status", "provider_id", "display_name", "message"}
AI_STATUS_VALUES = {"available", "disabled", "budget_exhausted"}
CONSENT_TEXTS_KEYS = {"policy_version", "provider", "available", "message", "scopes"}
CONSENT_SCOPE_KEYS = {"text", "sha256", "available"}
CONSENT_GRANT_KEYS = {"scope", "provider_id", "policy_version", "granted_at", "current"}
MOBILE_SCOPES = {"ai_edit_proposals", "share_profiles_with_ai"}  # ConsentScreen TITLES


@pytest.fixture
def oidc(database) -> Iterator[TestClient]:
    with clock.freeze(NOW):
        verifier = OIDCTokenVerifier(ISS, AUD, ("RS256", "ES256"), 60, FakeJwks())
        app = create_app(oidc_settings(str(database.engine.url)), database=database, token_verifier=verifier)
        with TestClient(app) as c:
            yield c


def _import(api: Api) -> dict[str, Any]:
    r = api.post("/v1/trips/import-pilot-fixture")
    assert r.status_code == 201, r.text
    return r.json()


# --- tombstones under OIDC ------------------------------------------------------------------------------------------
def test_oidc_tombstone_is_visible_only_to_the_deleting_account(oidc, database):
    a, b = BearerApi(oidc, token(sub=SUB_A)), BearerApi(oidc, token(sub=SUB_B))
    trip = _import(a)
    assert a.delete(f"/v1/trips/{trip['id']}").status_code == 204

    mine = a.get(f"/v1/trips/{trip['id']}/status")
    assert mine.status_code == 200 and mine.json()["state"] == "deleted"
    # Stored under the internal id, never the raw subject.
    with database.sessionmaker() as s:
        owners = [t.owner_id for t in s.scalars(select(TripTombstone))]
    assert owners == [oidc_user_id(ISS, SUB_A)] and SUB_A not in str(owners)

    # Another subject of the same issuer cannot tell "deleted" from "never existed".
    theirs = b.get(f"/v1/trips/{trip['id']}/status")
    assert theirs.status_code == 404 and theirs.json() == NOT_FOUND
    # Presenting the internal id as a development header does not reach it under OIDC.
    forged = oidc.get(f"/v1/trips/{trip['id']}/status", headers={"X-Dev-User": oidc_user_id(ISS, SUB_A)})
    assert forged.status_code == 401


def test_oidc_tombstone_answer_matches_session_server_instance(oidc):
    a = BearerApi(oidc, token(sub=SUB_A))
    trip = _import(a)
    assert a.delete(f"/v1/trips/{trip['id']}").status_code == 204
    status = a.get(f"/v1/trips/{trip['id']}/status").json()
    session = a.get("/v1/session").json()
    # The mobile app removes a copy only for a tombstone of the SAME server instance it bound to.
    assert status["server_instance_id"] == session["server_instance_id"]
    assert session == {
        "owner_id": oidc_user_id(ISS, SUB_A),
        "server_instance_id": status["server_instance_id"],
        "auth_mode": "oidc",
    }


def test_oidc_account_erasure_drops_tombstones_and_session_creates_no_row(oidc, database):
    a = BearerApi(oidc, token(sub=SUB_A))
    kept, gone = _import(a), _import(a)
    assert a.delete(f"/v1/trips/{gone['id']}").status_code == 204
    assert a.get(f"/v1/trips/{gone['id']}/status").json()["state"] == "deleted"

    assert a.delete("/v1/me").status_code == 204
    # No tombstone survives the erasure: other devices get 404 and must ask before removing a copy.
    for trip in (kept, gone):
        r = a.get(f"/v1/trips/{trip['id']}/status")
        assert r.status_code == 404 and r.json() == NOT_FOUND
    with database.sessionmaker() as s:
        assert s.scalar(select(func.count()).select_from(TripTombstone)) == 0
        assert s.scalar(select(func.count()).select_from(User)) == 0

    # The same token still answers /v1/session with the derived id (documented, ADR 0005 A4) and creates no row.
    r = a.get("/v1/session")
    assert r.status_code == 200 and r.json()["owner_id"] == oidc_user_id(ISS, SUB_A)
    with database.sessionmaker() as s:
        assert s.scalar(select(func.count()).select_from(User)) == 0


# --- the AI responses the mobile app parses: exact shapes ------------------------------------------------------------
@pytest.mark.parametrize("ai", ["mock", "disabled"])
def test_meta_ai_has_exactly_the_mobile_aistatus_shape(database, ai):
    app = create_app(make_settings(str(database.engine.url), ai=ai), database=database)
    with TestClient(app) as c:
        body = c.get("/v1/meta/ai").json()
    assert set(body) == AI_STATUS_KEYS, body
    assert body["status"] in AI_STATUS_VALUES
    if ai == "disabled":
        assert body["status"] == "disabled" and body["provider_id"] is None and body["display_name"] is None
    else:
        assert body["provider_id"] == "mock"
        # The test double must say what it is wherever its name is shown (ConsentScreen shows it verbatim).
        assert "test" in body["display_name"].lower()


@pytest.mark.parametrize("ai", ["mock", "disabled"])
def test_consent_texts_and_grants_have_exactly_the_mobile_shapes(database, ai):
    app = create_app(make_settings(str(database.engine.url), ai=ai), database=database)
    with TestClient(app) as c:
        api = Api(c, "qa-int-shape")
        texts = api.get("/v1/meta/consent-texts").json()
        assert set(texts) == CONSENT_TEXTS_KEYS, texts
        assert set(texts["scopes"]) == MOBILE_SCOPES
        for scope in texts["scopes"].values():
            assert set(scope) == CONSENT_SCOPE_KEYS
            if ai == "disabled":
                assert scope == {"text": None, "sha256": None, "available": False}
        if ai == "disabled":
            assert texts["provider"] is None and texts["available"] is False and texts["message"]
            return
        assert set(texts["provider"]) == {"id", "display_name"}
        trip = _import(api)
        scope = texts["scopes"]["ai_edit_proposals"]
        r = api.post(
            f"/v1/trips/{trip['id']}/consents",
            json={"scope": "ai_edit_proposals", "policy_version": texts["policy_version"],
                  "consent_text_sha256": scope["sha256"]},
        )  # fmt: skip
        assert r.status_code in (200, 201), r.text
        grants = api.get(f"/v1/trips/{trip['id']}/consents/grants").json()
        assert len(grants) == 1 and set(grants[0]) == CONSENT_GRANT_KEYS
        assert grants[0]["current"] is True and grants[0]["provider_id"] == "mock"


# --- production-shaped OIDC server, AI not configured ----------------------------------------------------------------
@pytest.mark.usefixtures("no_fake_now")
def test_production_oidc_with_ai_unset_is_truthfully_off_end_to_end(database, monkeypatch):
    for name in ("AI_PROVIDER", "EDIT_PROPOSER_AI", "AI_MONTHLY_TOKEN_CAP", "AI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_MODE", "oidc")
    monkeypatch.setenv("OIDC_ISSUER", ISS)
    monkeypatch.setenv("OIDC_AUDIENCE", AUD)
    monkeypatch.setenv("OIDC_JWKS_URL", "https://issuer.example.test/.well-known/jwks.json")
    monkeypatch.setenv("DATABASE_URL", database.engine.url.render_as_string(hide_password=False))
    from app.config import load_settings

    settings = load_settings()
    assert settings.ai_provider == "disabled"
    with clock.freeze(NOW):
        verifier = OIDCTokenVerifier(ISS, AUD, ("RS256",), 60, FakeJwks())
        app = create_app(settings, database=database, token_verifier=verifier)
        with TestClient(app) as c:
            ai = c.get("/v1/meta/ai").json()
            assert ai["status"] == "disabled" and ai["provider_id"] is None and ai["display_name"] is None
            texts = c.get("/v1/meta/consent-texts").json()
            assert texts["provider"] is None and all(s["text"] is None for s in texts["scopes"].values())
            a = BearerApi(c, token(sub=SUB_A))
            assert a.get("/v1/session").json()["auth_mode"] == "oidc"
            # Development identity is refused outright on a production server.
            assert c.get("/v1/session", headers={"X-Dev-User": "alice"}).status_code == 401
            trip = _import(a)
            r = a.post(f"/v1/trips/{trip['id']}/versions", json={"base_version_id": trip["imported_version_id"]})
            assert r.status_code == 201, r.text
            p = a.post(
                f"/v1/trips/{trip['id']}/versions/{r.json()['id']}/proposals",
                json={"text": "skip Horseshoe Bend", "proposer": "ai", "expected_revision": r.json()["revision"]},
            )
            assert p.status_code == 503 and p.json()["detail"]["code"] == "AI_PROPOSER_UNAVAILABLE"
            assert p.json()["detail"]["reason"] == "disabled"
