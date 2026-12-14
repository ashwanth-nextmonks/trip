"""WP-ARCH AI seam: provider registry, provider-bound consent, DB-backed usage caps and the public AI status.

Every provider here is in-process (the mock or a fake); no test makes a network call."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import clock
from app.ai import budget
from app.ai.provider import LLMRequest, LLMResponse, LLMTimeoutError, LLMUsage
from app.config import Settings, load_settings
from app.engine.content import Itinerary
from app.main import create_app
from app.models import AIConsent, AIUsage
from app.proposers import ai
from app.services import CONSENT_POLICY_VERSION, CONSENT_TEXTS, consent_texts_for
from tests.conftest import Api

AI_ENV = (
    "AI_PROVIDER",
    "EDIT_PROPOSER_AI",
    "AI_MONTHLY_TOKEN_CAP",
    "AI_USER_REQUESTS_PER_MINUTE",
    "AI_TIMEOUT_S",
    "AI_API_KEY",
    "AUTH_MODE",
)
ASK = "skip Hoover Dam"


def settings(url: str, **kw: Any) -> Settings:
    base: dict[str, Any] = {"app_env": "test", "database_url": url, "auth_mode": "dev", "ai_provider": "mock"}
    return Settings(**{**base, **kw})


@pytest.fixture
def make_client(database) -> Iterator[Any]:
    """Build an app on the shared test database; closes every client at teardown."""
    opened: list[TestClient] = []

    def make(model_client: Any = None, **kw: Any) -> TestClient:
        app = create_app(settings(str(database.engine.url), **kw), database=database, model_client=model_client)
        c = TestClient(app)
        c.__enter__()
        opened.append(c)
        return c

    yield make
    for c in opened:
        c.__exit__(None, None, None)


def T(trip: dict[str, Any]) -> str:
    return f"/v1/trips/{trip['id']}"


def setup_trip(api: Api) -> tuple[dict[str, Any], dict[str, Any]]:
    trip = api.post("/v1/trips/import-pilot-fixture").json()
    d = api.post(f"{T(trip)}/versions", json={"base_version_id": trip["imported_version_id"]}).json()
    return trip, d


def grant(api: Api, trip: dict[str, Any], scope: str = "ai_edit_proposals", text: str | None = None):
    text = text if text is not None else CONSENT_TEXTS[scope]
    return api.post(
        f"{T(trip)}/consents",
        json={
            "scope": scope,
            "policy_version": CONSENT_POLICY_VERSION,
            "consent_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        },
    )


def ask(api: Api, trip: dict[str, Any], draft: dict[str, Any], key: str | None = None, text: str = ASK):
    return api.post(
        f"{T(trip)}/versions/{draft['id']}/proposals",
        json={"text": text, "proposer": "ai", "expected_revision": draft["revision"]},
        key=key,
    )


def usage_rows(database) -> list[AIUsage]:
    with database.sessionmaker() as s:
        return list(s.scalars(select(AIUsage).order_by(AIUsage.created_at)))


class FakeProvider:
    """A different provider identity using the engine's existing AI origin. Reports its own usage."""

    provider_id = "fake-vendor"
    display_name = "Fake Vendor Inc. (test double)"
    model_id = "fake-model-1"
    op_origin = "mock_ai"

    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []
        self.mock = ai.MockModelClient()

    def complete(self, req: LLMRequest) -> LLMResponse:
        self.requests.append(req)
        return LLMResponse(self.mock.complete(req.prompt), self.model_id, LLMUsage(123, 45, "reported"))


# --- 1. mock is the default ---------------------------------------------------------------------------------------
def test_mock_is_the_default_provider_and_usage_is_recorded(monkeypatch, database):
    for name in AI_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database.engine.url.render_as_string(hide_password=False))
    s = load_settings()
    assert s.ai_provider == "mock" and s.ai_monthly_token_cap is None and s.ai_user_requests_per_minute == 6
    assert s.ai_timeout_s == 20
    with TestClient(create_app(s, database=database)) as c:
        meta = c.get("/v1/meta/ai").json()
        assert meta == {
            "status": "available",
            "provider_id": "mock",
            "display_name": ai.MOCK_DISPLAY_NAME,
            "message": None,
        }
        h = c.get("/health").json()
        assert h["ai_provider"] == "mock" and h["ai_proposer"] == "mock-llm-1"
        api = Api(c, "alice")
        trip, d = setup_trip(api)
        assert grant(api, trip).status_code == 201
        r = ask(api, trip, d)
        assert r.status_code == 201, r.text
        assert r.json()["proposer"] == "mock_ai" and r.json()["model_id"] == "mock-llm-1"
        assert r.json()["status"] == "pending"
        content = api.get(f"{T(trip)}/versions/{d['id']}").json()["content"]
    prompt = ai.build_prompt(Itinerary.model_validate(content), ASK, None)
    reply = ai.MockModelClient().complete(prompt)
    [row] = usage_rows(database)
    assert row.status == "ok" and row.usage_source == "estimated"
    assert row.provider_id == "mock" and row.model_id == "mock-llm-1" and row.user_id == "alice"
    assert row.trip_id == trip["id"]
    assert row.input_tokens == math.ceil(len(prompt) / 4) and row.output_tokens == math.ceil(len(reply) / 4)


def test_consent_texts_name_the_provider(make_client):
    c = make_client()
    body = c.get("/v1/meta/consent-texts").json()
    assert body["provider"] == {"id": "mock", "display_name": ai.MOCK_DISPLAY_NAME}
    assert body["policy_version"] == CONSENT_POLICY_VERSION == "2026-12-13.1"
    for scope, entry in body["scopes"].items():
        assert ai.MOCK_DISPLAY_NAME in entry["text"] and entry["available"] is True
        assert entry["text"] == CONSENT_TEXTS[scope]
        assert entry["sha256"] == hashlib.sha256(entry["text"].encode()).hexdigest()


def test_grant_stores_provider_and_text_version(make_client, database):
    api = Api(make_client(), "alice")
    trip, _ = setup_trip(api)
    assert grant(api, trip).status_code == 201
    with database.sessionmaker() as s:
        [row] = s.scalars(select(AIConsent)).all()
    assert row.provider_id == "mock" and row.consent_text_version == f"mock:{CONSENT_POLICY_VERSION}"


# --- 2. disabled ----------------------------------------------------------------------------------------------------
def test_disabled_mode_refuses_ai_but_rule_editor_works(make_client, database):
    c = make_client(ai_provider="disabled")
    meta = c.get("/v1/meta/ai").json()
    assert meta == {
        "status": "disabled",
        "provider_id": None,
        "display_name": None,
        "message": "AI assistant is turned off on this server. The rule-based editor still works.",
    }
    texts = c.get("/v1/meta/consent-texts").json()
    assert texts["provider"] is None and texts["available"] is False
    assert all(v == {"text": None, "sha256": None, "available": False} for v in texts["scopes"].values())
    h = c.get("/health").json()
    assert h["ai_provider"] == "disabled" and h["ai_proposer"] == "disabled"
    for payload in (meta, texts, h):
        assert "mock" not in json.dumps(payload)  # nothing names a provider that is not running

    api = Api(c, "alice")
    trip, d = setup_trip(api)
    g = grant(api, trip)
    assert g.status_code == 503 and g.json()["detail"]["code"] == "AI_PROPOSER_UNAVAILABLE"
    assert g.json()["detail"]["reason"] == "disabled"
    r = ask(api, trip, d)
    assert r.status_code == 503 and r.json()["detail"]["reason"] == "disabled"
    assert api.get(f"{T(trip)}/consents").json() == {"ai_edit_proposals": False, "share_profiles_with_ai": False}

    rule = api.post(
        f"{T(trip)}/versions/{d['id']}/proposals",
        json={"text": "skip Horseshoe Bend", "proposer": "rule", "expected_revision": d["revision"]},
    )
    assert rule.status_code == 201 and rule.json()["status"] == "pending" and rule.json()["proposer"] == "rule_parser"
    applied = api.post(f"{T(trip)}/proposals/{rule.json()['id']}/apply", json={"expected_revision": d["revision"]})
    assert applied.status_code == 200, applied.text
    assert applied.json()["version"]["revision"] == d["revision"] + 1
    assert usage_rows(database) == []


# --- 3. caps --------------------------------------------------------------------------------------------------------
def test_monthly_cap_reached_is_503_budget_exhausted(make_client, database):
    c = make_client(ai_monthly_token_cap=1)
    api = Api(c, "alice")
    trip, d = setup_trip(api)
    grant(api, trip)
    assert ask(api, trip, d).status_code == 201  # 0 used < 1: allowed (and overshoots)
    r = ask(api, trip, d)
    assert r.status_code == 503, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "AI_PROPOSER_UNAVAILABLE" and detail["reason"] == "budget_exhausted"
    assert detail["message"] == (
        "The AI assistant has reached its usage limit for this month. The rule-based editor still works."
    )
    assert c.get("/v1/meta/ai").json()["status"] == "budget_exhausted"
    assert len(usage_rows(database)) == 1  # the refusal reserved nothing
    rule = api.post(
        f"{T(trip)}/versions/{d['id']}/proposals",
        json={"text": "skip Hoover Dam", "proposer": "rule", "expected_revision": d["revision"]},
    )
    assert rule.status_code == 201  # rule-based editing is unaffected


def test_cap_zero_is_exhausted_immediately(make_client, database):
    c = make_client(ai_monthly_token_cap=0)
    assert c.get("/v1/meta/ai").json()["status"] == "budget_exhausted"
    api = Api(c, "alice")
    trip, d = setup_trip(api)
    assert grant(api, trip).status_code == 201
    r = ask(api, trip, d)
    assert r.status_code == 503 and r.json()["detail"]["reason"] == "budget_exhausted"
    assert usage_rows(database) == []


def test_per_user_rate_limit_is_429_with_retry_after(make_client, database):
    start = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    with clock.freeze(start) as frozen:
        c = make_client(ai_user_requests_per_minute=2)
        api, other = Api(c, "alice"), Api(c, "bob")
        trip, d = setup_trip(api)
        grant(api, trip)
        assert ask(api, trip, d).status_code == 201
        assert ask(api, trip, d).status_code == 201
        r = ask(api, trip, d, key="rate-limited-key-1")
        assert r.status_code == 429, r.text
        assert r.json()["detail"]["code"] == "AI_RATE_LIMITED"
        assert r.headers["Retry-After"] == "60" and r.json()["detail"]["retry_after_s"] == 60
        assert c.get("/v1/meta/ai").json()["status"] == "available"  # per-user limits are not public
        other_trip, other_draft = setup_trip(other)
        grant(other, other_trip)
        assert ask(other, other_trip, other_draft).status_code == 201  # the limit is per user
        frozen.move_to(start + timedelta(seconds=30))
        r = ask(api, trip, d)
        assert r.status_code == 429 and r.headers["Retry-After"] == "30"
        frozen.move_to(start + timedelta(seconds=61))
        again = ask(api, trip, d, key="rate-limited-key-1")  # the 429 was not stored as the key's response
        assert again.status_code == 201 and again.headers.get("Idempotent-Replay") is None
    assert len([u for u in usage_rows(database) if u.user_id == "alice"]) == 3


def test_monthly_budget_resets_at_the_utc_month_boundary(make_client, database):
    with clock.freeze(datetime(2026, 12, 31, 23, 58, tzinfo=UTC)) as frozen:
        c = make_client(ai_monthly_token_cap=1)
        api = Api(c, "alice")
        trip, d = setup_trip(api)
        grant(api, trip)
        frozen.move_to(datetime(2026, 12, 31, 23, 59, 30, tzinfo=UTC))
        assert ask(api, trip, d).status_code == 201
        assert ask(api, trip, d).json()["detail"]["reason"] == "budget_exhausted"
        assert c.get("/v1/meta/ai").json()["status"] == "budget_exhausted"
        frozen.move_to(datetime(2027, 1, 1, 0, 0, 30, tzinfo=UTC))
        assert c.get("/v1/meta/ai").json()["status"] == "available"
        assert ask(api, trip, d).status_code == 201
        assert ask(api, trip, d).json()["detail"]["reason"] == "budget_exhausted"


def test_failed_and_invalid_calls_are_counted_and_never_500(make_client, database):
    class Flaky:
        provider_id, display_name, model_id, op_origin = "mock", ai.MOCK_DISPLAY_NAME, "flaky-1", "mock_ai"

        def __init__(self) -> None:
            self.mode = "timeout"

        def complete(self, req: LLMRequest) -> LLMResponse:
            if self.mode == "timeout":
                raise LLMTimeoutError("upstream slow")
            if self.mode == "boom":
                raise RuntimeError("sdk exploded with secret-ish detail")
            return LLMResponse("not json at all", "flaky-1", LLMUsage(7, 3, "reported"))

    flaky = Flaky()
    c = make_client(model_client=flaky)
    api = Api(c, "alice")
    trip, d = setup_trip(api)
    assert grant(api, trip).status_code == 201  # same identity as the mock: same consent text
    r = ask(api, trip, d)
    assert r.status_code == 503 and r.json()["detail"]["reason"] == "provider_timeout"
    flaky.mode = "boom"
    r = ask(api, trip, d)
    assert r.status_code == 503 and r.json()["detail"]["reason"] == "provider_unavailable"
    assert "secret-ish" not in r.text
    flaky.mode = "garbage"
    r = ask(api, trip, d)
    assert r.status_code == 201 and r.json()["status"] == "invalid" and r.json()["parse_status"] == "invalid"
    rows = usage_rows(database)
    assert sorted(u.status for u in rows) == ["error", "error", "invalid"]
    [invalid] = [u for u in rows if u.status == "invalid"]
    assert (invalid.input_tokens, invalid.output_tokens, invalid.usage_source) == (7, 3, "reported")
    assert all(u.input_tokens == u.output_tokens == 0 and u.usage_source is None for u in rows if u.status == "error")


def test_budget_module_reasons(database):
    s = settings("sqlite://", ai_monthly_token_cap=None)
    now = datetime(2026, 12, 13, tzinfo=UTC)
    with database.sessionmaker() as db:
        with pytest.raises(budget.AIUnavailable) as err:
            budget.check_and_reserve(db, "alice", None, None, s, now)
        assert err.value.reason == "disabled" and err.value.retry_after_s is None
        assert budget.ai_status(db, None, s, now)["status"] == "disabled"
    assert budget.month_start(datetime(2027, 3, 31, 23, 0, tzinfo=UTC)) == datetime(2027, 3, 1, tzinfo=UTC)


# --- 4. consent is bound to the provider ----------------------------------------------------------------------------
def test_switching_provider_requires_fresh_consent(make_client, database):
    mock_client = make_client()
    alice = Api(mock_client, "alice")
    trip, d = setup_trip(alice)
    assert grant(alice, trip).status_code == 201
    assert grant(alice, trip, "share_profiles_with_ai").status_code == 201
    assert ask(alice, trip, d).status_code == 201

    fake = FakeProvider()
    fake_client = make_client(model_client=fake)  # same database, different provider identity
    alice2 = Api(fake_client, "alice")
    assert alice2.get(f"{T(trip)}/consents").json() == {"ai_edit_proposals": False, "share_profiles_with_ai": False}
    r = ask(alice2, trip, d)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"
    assert fake.requests == []

    texts = fake_client.get("/v1/meta/consent-texts").json()
    assert texts["provider"] == {"id": "fake-vendor", "display_name": FakeProvider.display_name}
    entry = texts["scopes"]["ai_edit_proposals"]
    assert FakeProvider.display_name in entry["text"] and ai.MOCK_DISPLAY_NAME not in entry["text"]
    mock_sha = hashlib.sha256(CONSENT_TEXTS["ai_edit_proposals"].encode()).hexdigest()
    assert entry["sha256"] != mock_sha
    assert entry["text"] == consent_texts_for(FakeProvider.display_name)["ai_edit_proposals"]
    assert fake_client.get("/v1/meta/ai").json()["provider_id"] == "fake-vendor"

    assert grant(alice2, trip).status_code == 422  # the mock's text is not consent to the fake provider
    assert grant(alice2, trip, text=entry["text"]).status_code == 201
    assert alice2.get(f"{T(trip)}/consents").json() == {"ai_edit_proposals": True, "share_profiles_with_ai": False}
    ok = ask(alice2, trip, d)
    assert ok.status_code == 201 and ok.json()["model_id"] == "fake-model-1" and len(fake.requests) == 1
    assert "travelers" not in json.loads(fake.requests[0].prompt)  # profile sharing was granted to the mock only
    assert fake.requests[0].timeout_s == 20 and fake.requests[0].purpose == "edit_proposal"
    [last] = [u for u in usage_rows(database) if u.provider_id == "fake-vendor"]
    assert (last.provider_id, last.usage_source, last.input_tokens, last.output_tokens) == (
        "fake-vendor",
        "reported",
        123,
        45,
    )

    # Revoking under one provider revokes every provider's grant for the scope.
    assert alice2.delete(f"{T(trip)}/consents/ai_edit_proposals").status_code == 200
    assert alice.get(f"{T(trip)}/consents").json() == {"ai_edit_proposals": False, "share_profiles_with_ai": False}


def test_legacy_consent_without_provider_does_not_count(make_client, database):
    c = make_client()
    api = Api(c, "alice")
    trip, d = setup_trip(api)
    with database.sessionmaker() as s:
        s.add(
            AIConsent(
                user_id="alice",
                trip_id=trip["id"],
                scope="ai_edit_proposals",
                policy_version=CONSENT_POLICY_VERSION,
                consent_text_sha256=hashlib.sha256(CONSENT_TEXTS["ai_edit_proposals"].encode()).hexdigest(),
                provider_id=None,
                consent_text_version=None,
            )
        )
        s.commit()
    assert api.get(f"{T(trip)}/consents").json()["ai_edit_proposals"] is False
    r = ask(api, trip, d)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"


def test_startup_refuses_a_provider_with_an_unknown_op_origin(database):
    class Rogue(FakeProvider):
        op_origin = "rogue_ai"

    with pytest.raises(RuntimeError, match="op_origin"):
        create_app(settings(str(database.engine.url)), database=database, model_client=Rogue())


@pytest.mark.parametrize("bad", [{"provider_id": "Has Spaces"}, {"provider_id": "disabled"}, {"display_name": " "}])
def test_startup_refuses_a_provider_it_cannot_record(database, bad):
    rogue = FakeProvider()
    for k, v in bad.items():
        setattr(rogue, k, v)
    with pytest.raises(RuntimeError):
        create_app(settings(str(database.engine.url)), database=database, model_client=rogue)


# --- deletion and retention -----------------------------------------------------------------------------------------
def _one_usage(make_client, user: str) -> tuple[Api, dict[str, Any]]:
    api = Api(make_client(), user)
    trip, d = setup_trip(api)
    grant(api, trip)
    assert ask(api, trip, d).status_code == 201
    return api, trip


def test_deleting_a_trip_keeps_usage_rows_and_the_rate_limit(make_client, database):
    """Usage rows hold counts only. Deleting a trip detaches them (trip_id NULL) but keeps user_id, so deleting and
    re-importing a trip cannot reset the per-user rate limit, and the tokens still count towards the monthly cap."""
    start = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    with clock.freeze(start) as frozen:
        c = make_client(ai_user_requests_per_minute=2)
        api = Api(c, "alice")
        trip, d = setup_trip(api)
        grant(api, trip)
        assert ask(api, trip, d).status_code == 201
        assert ask(api, trip, d).status_code == 201
        tokens_before = sum(u.input_tokens + u.output_tokens for u in usage_rows(database))
        assert tokens_before > 0
        assert api.delete(T(trip)).status_code == 204
        rows = usage_rows(database)
        assert len(rows) == 2
        assert all(u.trip_id is None and u.user_id == "alice" for u in rows)
        assert sum(u.input_tokens + u.output_tokens for u in rows) == tokens_before
        with database.sessionmaker() as s:
            assert budget.tokens_used_this_month(s, start) == tokens_before

        fresh, fresh_draft = setup_trip(api)  # a new trip does not reset the user's limit
        grant(api, fresh)
        frozen.move_to(start + timedelta(seconds=10))
        r = ask(api, fresh, fresh_draft)
        assert r.status_code == 429, r.text
        assert r.json()["detail"]["code"] == "AI_RATE_LIMITED" and r.json()["detail"]["retry_after_s"] == 50
        frozen.move_to(start + timedelta(seconds=61))
        assert ask(api, fresh, fresh_draft).status_code == 201


def test_deleting_the_account_anonymises_usage_and_keeps_the_monthly_budget(make_client, database):
    """DELETE /v1/me leaves no usage row referencing the user, but the anonymised rows keep counting towards the global
    monthly cap, so deleting an account cannot erase spent tokens."""
    start = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    with clock.freeze(start):
        c = make_client(ai_monthly_token_cap=1)
        alice, bob = Api(c, "alice"), Api(c, "bob")
        trip, d = setup_trip(alice)
        grant(alice, trip)
        assert ask(alice, trip, d).status_code == 201
        assert c.get("/v1/meta/ai").json()["status"] == "budget_exhausted"
        with database.sessionmaker() as s:
            tokens_before = budget.tokens_used_this_month(s, start)
        assert tokens_before > 0

        assert alice.delete("/v1/me").status_code == 204
        rows = usage_rows(database)
        assert len(rows) == 1
        assert all(u.user_id is None and u.trip_id is None for u in rows)
        assert all(u.user_id != "alice" for u in rows)
        assert rows[0].status == "ok" and rows[0].provider_id == "mock"
        with database.sessionmaker() as s:
            assert budget.tokens_used_this_month(s, start) == tokens_before
        assert c.get("/v1/meta/ai").json()["status"] == "budget_exhausted"

        bob_trip, bob_draft = setup_trip(bob)
        grant(bob, bob_trip)
        r = ask(bob, bob_trip, bob_draft)
        assert r.status_code == 503 and r.json()["detail"]["reason"] == "budget_exhausted"


def test_retention_purges_old_usage_rows(make_client, database):
    from app.retention import purge_expired

    created = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    with clock.freeze(created):
        _one_usage(make_client, "carol")  # still owned by a user and a trip
        alice, trip = _one_usage(make_client, "alice")
        bob, _ = _one_usage(make_client, "bob")
        assert alice.delete(T(trip)).status_code == 204  # detached rows (trip_id NULL) are purged too
        assert bob.delete("/v1/me").status_code == 204  # and anonymised ones (user_id NULL)
    rows = usage_rows(database)
    assert sorted((u.user_id or "", u.trip_id is None) for u in rows) == [
        ("", True),
        ("alice", True),
        ("carol", False),
    ]
    with database.sessionmaker() as s:
        assert purge_expired(s, created + timedelta(days=399))["ai_usage_deleted"] == 0
        assert purge_expired(s, created + timedelta(days=401))["ai_usage_deleted"] == 3
    assert usage_rows(database) == []


# --- 5. secrets never leak ------------------------------------------------------------------------------------------
SENTINEL = "sk-SENTINEL-do-not-leak-8f3a2b"


def test_secret_is_redacted_everywhere(monkeypatch, database, caplog):
    from app.config import Secret

    caplog.set_level("DEBUG")
    secret = Secret(SENTINEL)
    assert secret.reveal() == SENTINEL
    assert SENTINEL not in repr(secret) and SENTINEL not in str(secret) and SENTINEL not in f"{secret}"
    s = settings(
        "postgresql+psycopg://trip:hunter2-db-password@db.internal/trip",
        ai_api_key=secret,
    )
    for text in (repr(s), str(s), f"{s}", f"{s!r}"):
        assert SENTINEL not in text and "hunter2-db-password" not in text
    with pytest.raises(TypeError):
        import pickle

        pickle.dumps(secret)

    app = create_app(settings(str(database.engine.url), ai_api_key=secret), database=database)
    with TestClient(app) as c:
        for path in ("/health", "/v1/meta/ai", "/v1/meta/consent-texts", "/openapi.json"):
            r = c.get(path)
            assert r.status_code == 200 and SENTINEL not in r.text, path
    assert SENTINEL not in caplog.text


@pytest.mark.parametrize(
    "env",
    [
        {"AUTH_MODE": "bogus"},
        {"AI_PROVIDER": SENTINEL},  # a key pasted into the wrong variable is not echoed back
        {"AI_MONTHLY_TOKEN_CAP": SENTINEL},
        {
            "AUTH_MODE": "oidc",
            "OIDC_ISSUER": "https://i.example",
            "OIDC_AUDIENCE": "a",
            "OIDC_JWKS_URL": "https://i.example/jwks",
            "OIDC_ALGORITHMS": f"RS256,{SENTINEL}",
        },
        {
            "AUTH_MODE": "oidc",
            "OIDC_ISSUER": f"http://{SENTINEL}.example",
            "OIDC_AUDIENCE": "a",
            "OIDC_JWKS_URL": "https://x.example/jwks",
            "APP_ENV": "production",
        },
    ],  # fmt: skip
)
def test_startup_errors_never_contain_secrets(monkeypatch, caplog, env):
    caplog.set_level("DEBUG")
    for name in (*AI_ENV, "OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_JWKS_URL", "OIDC_ALGORITHMS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("AI_API_KEY", SENTINEL)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(RuntimeError) as err:
        load_settings()
    assert SENTINEL not in str(err.value) and SENTINEL not in repr(err.value) and SENTINEL not in caplog.text


# --- WP-ARCH review round: consent bound to the exact text, no revival, stale AI proposals ------------------------
class RenamedFake(FakeProvider):
    """Same provider id as FakeProvider, different consent display name (so a different consent text)."""

    display_name = "Fake Vendor Inc. via a new sub-processor (test double)"


class OtherModelFake(FakeProvider):
    """Same provider id and display name as FakeProvider (consent still current), different model."""

    model_id = "fake-model-2"


def fake_grant(api: Api, trip: dict[str, Any], cls: type = FakeProvider, scope: str = "ai_edit_proposals"):
    return grant(api, trip, scope, consent_texts_for(cls.display_name)[scope])


def grants(api: Api, trip: dict[str, Any]) -> list[dict[str, Any]]:
    r = api.get(f"{T(trip)}/consents/grants")
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def test_consent_is_bound_to_the_exact_text_not_only_the_provider_id(make_client):
    alice = Api(make_client(model_client=FakeProvider()), "alice")
    trip, d = setup_trip(alice)
    assert fake_grant(alice, trip).status_code == 201
    assert alice.get(f"{T(trip)}/consents").json()["ai_edit_proposals"] is True

    renamed = RenamedFake()
    alice2 = Api(make_client(model_client=renamed), "alice")  # same provider_id, new display name
    assert alice2.get(f"{T(trip)}/consents").json() == {"ai_edit_proposals": False, "share_profiles_with_ai": False}
    r = ask(alice2, trip, d)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"
    assert renamed.requests == []
    [row] = grants(alice2, trip)
    assert row["provider_id"] == "fake-vendor" and row["current"] is False
    assert fake_grant(alice2, trip, RenamedFake).status_code == 201
    assert ask(alice2, trip, d).status_code == 201


def test_granting_under_b_revokes_a_so_switching_back_cannot_revive_it(make_client, database):
    alice = Api(make_client(), "alice")
    trip, _ = setup_trip(alice)
    assert grant(alice, trip).status_code == 201
    assert grant(alice, trip, "share_profiles_with_ai").status_code == 201

    alice_b = Api(make_client(model_client=FakeProvider()), "alice")
    assert fake_grant(alice_b, trip).status_code == 201
    assert [(g["scope"], g["provider_id"], g["current"]) for g in grants(alice_b, trip)] == [
        ("ai_edit_proposals", "fake-vendor", True)
    ]
    # Back on the mock (A): A's grants were revoked when B was granted; nothing is revived.
    assert alice.get(f"{T(trip)}/consents").json() == {"ai_edit_proposals": False, "share_profiles_with_ai": False}
    assert [(g["provider_id"], g["current"]) for g in grants(alice, trip)] == [("fake-vendor", False)]
    with database.sessionmaker() as s:
        mock_rows = s.scalars(select(AIConsent).where(AIConsent.provider_id == "mock")).all()
        assert len(mock_rows) == 2 and all(r.revoked_at is not None for r in mock_rows)
    audit = [e for e in alice.get(f"{T(trip)}/audit").json() if e["action"] == "consent.superseded"]
    assert len(audit) == 1
    assert audit[0]["payload"] == {
        "scopes": ["ai_edit_proposals", "share_profiles_with_ai"],
        "provider_ids": ["mock"],
        "by_provider_id": "fake-vendor",
    }


def test_grants_endpoint_is_per_user_and_withdraw_works_while_ai_is_off(make_client, database):
    from app.models import EditProposal

    alice = Api(make_client(), "alice")
    trip, d = setup_trip(alice)
    assert grant(alice, trip).status_code == 201
    prop = ask(alice, trip, d).json()
    assert prop["status"] == "pending"
    assert Api(make_client(), "mallory").get(f"{T(trip)}/consents/grants").status_code == 404

    off = Api(make_client(ai_provider="disabled"), "alice")
    [g] = grants(off, trip)
    assert set(g) == {"scope", "provider_id", "policy_version", "granted_at", "current"}
    assert (g["scope"], g["provider_id"], g["policy_version"], g["current"]) == (
        "ai_edit_proposals",
        "mock",
        CONSENT_POLICY_VERSION,
        False,
    )
    assert g["granted_at"].endswith("+00:00")
    assert off.get(f"{T(trip)}/consents").json() == {"ai_edit_proposals": False, "share_profiles_with_ai": False}
    assert off.delete(f"{T(trip)}/consents/ai_edit_proposals").status_code == 200
    assert grants(off, trip) == []
    with database.sessionmaker() as s:
        assert s.get(EditProposal, prop["id"]).status == "rejected"


def test_applying_an_ai_proposal_needs_the_running_providers_consent_and_model(make_client, database):
    from app.models import EditProposal

    fake = Api(make_client(model_client=FakeProvider()), "alice")
    trip, d = setup_trip(fake)
    assert fake_grant(fake, trip).status_code == 201
    prop = ask(fake, trip, d).json()
    assert prop["status"] == "pending" and prop["model_id"] == "fake-model-1"
    rule = fake.post(
        f"{T(trip)}/versions/{d['id']}/proposals", json={"text": "skip Horseshoe Bend", "expected_revision": 1}
    ).json()
    assert rule["status"] == "pending" and rule["proposer"] == "rule_parser"

    def apply(api: Api, p: dict[str, Any]):
        return api.post(f"{T(trip)}/proposals/{p['id']}/apply", json={"expected_revision": d["revision"]})

    # Consent no longer current (display name changed): 403, status untouched.
    r = apply(Api(make_client(model_client=RenamedFake()), "alice"), prop)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"
    # AI turned off: the proposal is stale.
    r = apply(Api(make_client(ai_provider="disabled"), "alice"), prop)
    assert r.status_code == 409 and r.json()["detail"] == {
        "code": "AI_PROPOSAL_STALE",
        "message": "This suggestion was made by an AI assistant that is no longer active; ask again or edit manually.",
    }
    # Consent still current but a different model is running: stale too.
    r = apply(Api(make_client(model_client=OtherModelFake()), "alice"), prop)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "AI_PROPOSAL_STALE"
    with database.sessionmaker() as s:
        assert s.get(EditProposal, prop["id"]).status == "pending"
    # Rule-parser proposals never depend on the AI provider.
    r = apply(Api(make_client(ai_provider="disabled"), "alice"), rule)
    assert r.status_code == 200, r.text


# --- malformed provider responses -----------------------------------------------------------------------------------
def _reply(text: str, model_id: Any = "fake-model-1", usage: Any = None) -> LLMResponse:
    return LLMResponse(text, model_id, LLMUsage(1, 1, "reported") if usage is None else usage)


@pytest.mark.parametrize(
    "make",
    [
        lambda t: _reply(t, model_id=""),
        lambda t: _reply(t, model_id="m" * 81),
        lambda t: _reply(t, model_id=5),
        lambda t: _reply(t, usage=LLMUsage(1, 1, "guessed")),  # type: ignore[arg-type]
        lambda t: _reply(t, usage=LLMUsage(1.5, 1, "reported")),  # type: ignore[arg-type]
        lambda t: _reply(t, usage=LLMUsage(float("inf"), 1, "reported")),  # type: ignore[arg-type]
        lambda t: _reply(t, usage=LLMUsage(True, 1, "reported")),
        lambda t: _reply(t, usage=(1, 1, "reported")),
        lambda t: LLMResponse(t.encode(), "fake-model-1", LLMUsage(1, 1, "reported")),  # type: ignore[arg-type]
        lambda t: {"text": t},
    ],
    ids=["model-empty", "model-81", "model-int", "source", "float", "inf", "bool", "tuple", "bytes", "dict"],
)
def test_malformed_provider_response_is_503_and_settled_as_error(make_client, database, make):
    class Malformed(FakeProvider):
        def complete(self, req: LLMRequest) -> LLMResponse:
            return make(self.mock.complete(req.prompt))  # type: ignore[no-any-return]

    api = Api(make_client(model_client=Malformed()), "alice")
    trip, d = setup_trip(api)
    assert fake_grant(api, trip).status_code == 201
    r = ask(api, trip, d)
    assert r.status_code == 503 and r.json()["detail"]["reason"] == "provider_unavailable", r.text
    [row] = usage_rows(database)
    assert row.status == "error" and row.input_tokens == row.output_tokens == 0


def test_huge_reported_usage_is_clamped(make_client, database):
    class Huge(FakeProvider):
        def complete(self, req: LLMRequest) -> LLMResponse:
            return _reply(self.mock.complete(req.prompt), usage=LLMUsage(2**70, 10**7 + 1, "reported"))

    api = Api(make_client(model_client=Huge()), "alice")
    trip, d = setup_trip(api)
    assert fake_grant(api, trip).status_code == 201
    assert ask(api, trip, d).status_code == 201
    [row] = usage_rows(database)
    assert (row.status, row.input_tokens, row.output_tokens) == ("ok", ai.MAX_REPORTED_TOKENS, ai.MAX_REPORTED_TOKENS)


def test_wrapped_provider_errors_carry_only_the_exception_type():
    class Leaky(FakeProvider):
        def complete(self, req: LLMRequest) -> LLMResponse:
            raise ValueError(f"bad key {SENTINEL}")

    req = LLMRequest(prompt="{}", max_output_tokens=10, timeout_s=1, purpose="edit_proposal")
    with pytest.raises(ai.ProviderUnavailableError) as err:
        ai.call_model(Leaky(), req)
    assert str(err.value) == "provider raised ValueError" and SENTINEL not in str(err.value)


# --- reservation durability and concurrency -------------------------------------------------------------------------
def test_reservation_is_committed_before_the_call_and_the_request_holds_no_write_lock(make_client, database):
    from app.models import User

    seen: list[tuple[str, int]] = []

    class Probe(FakeProvider):
        def complete(self, req: LLMRequest) -> LLMResponse:
            with database.sessionmaker() as s:  # another connection, while the request is in flight
                seen.extend((u.status, u.input_tokens) for u in s.scalars(select(AIUsage)))
                s.add(User(id="probe-writer"))  # SQLite: "database is locked" if the request held a write lock
                s.commit()
            return super().complete(req)

    api = Api(make_client(model_client=Probe()), "alice")
    trip, d = setup_trip(api)
    assert fake_grant(api, trip).status_code == 201
    r = ask(api, trip, d)
    assert r.status_code == 201, r.text
    # The in-flight reservation holds the call's maximum (prompt estimate + output limit), so concurrent calls cannot
    # all pass a nearly exhausted monthly cap (WP-PROVIDERS-INTEGRATION QA finding).
    assert len(seen) == 1 and seen[0][0] == "reserved" and seen[0][1] > 0
    [row] = usage_rows(database)
    assert (row.status, row.input_tokens, row.output_tokens) == ("ok", 123, 45)


def _users(database, *ids: str) -> None:
    from app.models import User

    with database.sessionmaker() as s:
        for i in ids:
            s.add(User(id=i))
        s.commit()


def test_an_unsettled_reservation_survives_and_keeps_counting(database):
    """A crash between reserve and settle leaves a committed "reserved" row: one call for the rate limit, one token
    for the monthly budget."""
    _users(database, "alice", "bob")
    now = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    url = str(database.engine.url)
    capped = settings(url, ai_user_requests_per_minute=1, ai_monthly_token_cap=1)
    row_id = budget.reserve(database, "alice", None, FakeProvider(), capped, now)  # never settled
    with database.sessionmaker() as s:
        row = s.get(AIUsage, row_id)
        assert row is not None and row.status == "reserved"
        assert budget.tokens_used_this_month(s, now) == 1
    with pytest.raises(budget.AIUnavailable) as err:
        budget.reserve(database, "alice", None, FakeProvider(), settings(url, ai_user_requests_per_minute=1), now)
    assert err.value.reason == "rate_limited"
    with pytest.raises(budget.AIUnavailable) as err:
        budget.reserve(database, "bob", None, FakeProvider(), capped, now)
    assert err.value.reason == "budget_exhausted"


@pytest.mark.parametrize("same_user", [True, False], ids=["rate-limit", "monthly-cap"])
def test_concurrent_reservations_are_serialized(database, same_user):
    import threading

    users = ["alice"] * 12 if same_user else [f"user{i}" for i in range(12)]
    _users(database, *sorted(set(users)))
    capped = settings(
        str(database.engine.url),
        ai_user_requests_per_minute=3 if same_user else 100,
        ai_monthly_token_cap=None if same_user else 2,
    )
    now = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    barrier = threading.Barrier(len(users))
    outcomes: list[str] = []
    lock = threading.Lock()

    def work(user: str) -> None:
        barrier.wait()
        try:
            budget.reserve(database, user, None, FakeProvider(), capped, now)
            result = "reserved"
        except budget.AIUnavailable as refusal:
            result = refusal.reason
        except Exception as e:  # noqa: BLE001 - recorded so the assertion shows it
            result = type(e).__name__
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=work, args=(u,)) for u in users]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    expected_ok = 3 if same_user else 2  # cap 2: each unsettled reservation counts 1 token
    assert len(outcomes) == len(users)
    assert outcomes.count("reserved") == expected_ok, outcomes
    assert set(outcomes) == {"reserved", "rate_limited" if same_user else "budget_exhausted"}, outcomes
    assert len(usage_rows(database)) == expected_ok


def test_retention_unlinks_usage_after_24_hours_and_expires_stale_reservations(make_client, database):
    from app.retention import purge_expired

    created = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    with clock.freeze(created):
        _, trip = _one_usage(make_client, "carol")
    pending_id = budget.reserve(database, "carol", trip["id"], FakeProvider(), settings("sqlite://"), created)
    with database.sessionmaker() as s:
        result = purge_expired(s, created + timedelta(minutes=59))
        assert (result["ai_usage_unlinked"], result["ai_usage_reservations_expired"]) == (0, 0)
        result = purge_expired(s, created + timedelta(hours=1, seconds=1))
        assert (result["ai_usage_unlinked"], result["ai_usage_reservations_expired"]) == (0, 1)
        assert s.get(AIUsage, pending_id).status == "error"
        assert purge_expired(s, created + timedelta(hours=23, minutes=59))["ai_usage_unlinked"] == 0
        result = purge_expired(s, created + timedelta(hours=24, seconds=1))
        assert result["ai_usage_unlinked"] == 2 and result["ai_usage_deleted"] == 0
    rows = usage_rows(database)
    assert len(rows) == 2 and all(u.user_id is None and u.trip_id is None for u in rows)
    with database.sessionmaker() as s:
        assert budget.tokens_used_this_month(s, created) == sum(u.input_tokens + u.output_tokens for u in rows)


# --- legacy text-client injection -----------------------------------------------------------------------------------
@pytest.mark.usefixtures("no_fake_now")
def test_legacy_text_client_injection_is_test_only_and_never_overrides_disabled(database):
    url = str(database.engine.url)
    with pytest.raises(RuntimeError, match="development/test"):
        create_app(
            settings(
                url,
                app_env="production",
                ai_provider="disabled",  # mock itself is refused outside development/test (integration, ADR 0005)
                auth_mode="oidc",
                oidc_issuer="https://issuer.example",
                oidc_audience="trip-api",
                oidc_jwks_url="https://issuer.example/jwks",
            ),
            database=database,
            model_client=ai.MockModelClient(),
        )
    with pytest.raises(RuntimeError, match="disabled"):
        create_app(settings(url, ai_provider="disabled"), database=database, model_client=ai.MockModelClient())
    # A full LLMProvider, and a text client in a test environment, are still accepted.
    create_app(settings(url), database=database, model_client=FakeProvider())
    create_app(settings(url), database=database, model_client=ai.MockModelClient())
