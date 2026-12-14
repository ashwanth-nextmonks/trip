"""WP-PROVIDERS-INTEGRATION: the AI provider and OIDC seams (ADR 0005) on top of the offline security baseline
(ADR 0003 tombstones, ADR 0004 offline binding).

GET /v1/session must give the internal users.id under either auth mode, never a raw subject or an email, and only
for the caller; the mock AI provider is a test double and must not run outside development/test."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth import OIDC_USER_PREFIX, OIDCTokenVerifier, oidc_user_id
from app.config import Settings, load_settings, validate_settings
from app.main import create_app
from tests.test_auth_oidc import AUD, ISS, RSA_KEY, SUB, FakeJwks, bearer, oidc_settings, token
from tests.test_curation import NOW

# --- GET /v1/session under OIDC -------------------------------------------------------------------------------------


@pytest.fixture
def oidc(database) -> Any:
    from app import clock

    with clock.freeze(NOW):
        verifier = OIDCTokenVerifier(ISS, AUD, ("RS256", "ES256"), 60, FakeJwks())
        app = create_app(oidc_settings(str(database.engine.url)), database=database, token_verifier=verifier)
        with TestClient(app) as c:
            yield c


def test_session_under_oidc_returns_the_internal_id_and_auth_mode(oidc):
    r = oidc.get("/v1/session", headers=bearer(token(email="traveler@example.com")))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["owner_id"] == oidc_user_id(ISS, SUB)
    assert body["owner_id"].startswith(OIDC_USER_PREFIX)
    assert body["auth_mode"] == "oidc"
    assert body["server_instance_id"]
    # Never the raw subject or an email.
    assert SUB not in r.text and "traveler@example.com" not in r.text
    assert r.headers["Cache-Control"] == "no-store"


def test_session_server_instance_matches_trip_status_under_oidc(oidc):
    tok = token()
    created = oidc.post(
        "/v1/trips/import-pilot-fixture", headers={**bearer(tok), "Idempotency-Key": "integration-0001"}
    ).json()
    session = oidc.get("/v1/session", headers=bearer(tok)).json()
    status = oidc.get(f"/v1/trips/{created['id']}/status", headers=bearer(tok)).json()
    assert status["server_instance_id"] == session["server_instance_id"]


def test_same_email_different_subject_or_issuer_is_a_different_account(oidc):
    """No account is identified (or merged) by email: the id is derived from issuer + subject only."""
    a = oidc.get("/v1/session", headers=bearer(token(sub="sub-a", email="same@example.com"))).json()["owner_id"]
    b = oidc.get("/v1/session", headers=bearer(token(sub="sub-b", email="same@example.com"))).json()["owner_id"]
    assert a != b
    # Same subject at another issuer maps elsewhere (a verifier only ever trusts its own issuer, too).
    assert oidc_user_id("https://other-issuer.example/", "sub-a") != a


def test_client_supplied_identity_cannot_override_the_token(oidc):
    tok = token()
    r = oidc.get(
        "/v1/session",
        headers={**bearer(tok), "X-Dev-User": "victim", "X-Owner-Id": "victim"},
        params={"owner_id": "victim"},
    )
    assert r.status_code == 200
    assert r.json()["owner_id"] == oidc_user_id(ISS, SUB)


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Dev-User": "alice"}, {"Authorization": "Bearer not-a-jwt"}],
    ids=["none", "dev-header", "garbage"],
)
def test_session_under_oidc_without_a_valid_token_reveals_nothing(oidc, headers):
    r = oidc.get("/v1/session", headers=headers)
    assert r.status_code == 401
    assert "owner_id" not in r.text and "server_instance_id" not in r.text


def test_expired_token_is_401_not_503(oidc):
    """An ordinary credential expiry is an authoritative 401 (the app locks private data and keeps copies)."""
    r = oidc.get("/v1/session", headers=bearer(token(exp=int(NOW.timestamp()) - 3600)))
    assert r.status_code == 401 and r.json()["detail"]["code"] == "UNAUTHENTICATED"


def test_wrong_key_cannot_establish_an_identity(oidc):
    from cryptography.hazmat.primitives.asymmetric import rsa

    forged = token(key=rsa.generate_private_key(public_exponent=65537, key_size=2048))
    assert forged != token(key=RSA_KEY)
    assert oidc.get("/v1/session", headers=bearer(forged)).status_code == 401


def test_session_auth_mode_is_dev_under_dev_auth(api):
    assert api.get("/v1/session").json()["auth_mode"] == "dev"


def test_session_contract_lists_both_auth_modes():
    from app.main import create_app as make

    spec = make(Settings(app_env="test", database_url="sqlite://", auth_mode="dev", ai_provider="mock")).openapi()
    mode = spec["components"]["schemas"]["SessionIdentity"]["properties"]["auth_mode"]
    assert sorted(mode["enum"]) == ["dev", "oidc"]


# --- mock AI is a test double: never outside development/test -------------------------------------------------------
OIDC_ENV = {
    "AUTH_MODE": "oidc",
    "OIDC_ISSUER": "https://issuer.example.test/",
    "OIDC_AUDIENCE": "trip-api",
    "OIDC_JWKS_URL": "https://issuer.example.test/jwks",
}
AI_ENV = ("AI_PROVIDER", "EDIT_PROPOSER_AI", "AI_MONTHLY_TOKEN_CAP", "AI_API_KEY")


@pytest.fixture
def env(monkeypatch):
    for name in (*AI_ENV, "APP_ENV", "AUTH_MODE", "OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_JWKS_URL"):
        monkeypatch.delenv(name, raising=False)

    def set_env(**values: str) -> None:
        for k, v in values.items():
            monkeypatch.setenv(k, v)

    return set_env


@pytest.mark.parametrize("app_env", ["production", "preview", "staging"])
@pytest.mark.parametrize("variable", ["AI_PROVIDER", "EDIT_PROPOSER_AI"])
def test_mock_ai_is_refused_outside_development_and_test(env, app_env, variable):
    env(**OIDC_ENV, APP_ENV=app_env, **{variable: "mock"})
    with pytest.raises(RuntimeError, match="AI_PROVIDER=mock is a test double"):
        load_settings()


@pytest.mark.parametrize("app_env", ["production", "preview"])
def test_mock_ai_settings_built_in_code_are_refused_outside_development_and_test(app_env):
    s = oidc_settings("sqlite://", app_env=app_env)
    assert s.ai_provider == "mock"
    with pytest.raises(RuntimeError, match="AI_PROVIDER=mock is a test double"):
        validate_settings(s)


@pytest.mark.usefixtures("no_fake_now")
def test_ai_defaults_to_disabled_outside_development_and_test(env):
    env(**OIDC_ENV, APP_ENV="production")
    s = load_settings()
    assert s.ai_provider == "disabled"
    app = create_app(s)
    assert app.state.model_client is None
    with TestClient(app) as c:
        assert c.get("/health").json()["ai_provider"] == "disabled"


@pytest.mark.parametrize("app_env", ["development", "test"])
def test_mock_ai_remains_the_default_in_development_and_test(env, app_env):
    env(APP_ENV=app_env)
    assert load_settings().ai_provider == "mock"


# --- review follow-ups: injected providers obey the same startup rules; conservative in-flight estimate --------------
@pytest.mark.usefixtures("no_fake_now")
def test_an_injected_mock_provider_is_refused_outside_development_and_test(database, monkeypatch):
    from app.ai import registry
    from app.proposers.ai import MockModelClient, ModelClientProvider
    from tests.test_ai_providers import FakeProvider

    # A configured non-mock provider, so the settings themselves are valid in production.
    monkeypatch.setitem(registry.PROVIDERS, "fake", lambda _s: FakeProvider())
    s = oidc_settings(str(database.engine.url), app_env="production", ai_provider="fake")
    with pytest.raises(RuntimeError, match="test double"):
        create_app(s, database=database, model_client=ModelClientProvider(MockModelClient()))
    with pytest.raises(RuntimeError, match="disabled"):
        create_app(
            oidc_settings(str(database.engine.url), app_env="production", ai_provider="disabled"),
            database=database,
            model_client=FakeProvider(),
        )


def test_any_injected_provider_is_refused_when_ai_is_disabled(database):
    from tests.test_ai_providers import FakeProvider

    s = Settings(app_env="test", database_url=str(database.engine.url), auth_mode="dev", ai_provider="disabled")
    with pytest.raises(RuntimeError, match="disabled"):
        create_app(s, database=database, model_client=FakeProvider())


def test_in_flight_maximum_never_underestimates_multibyte_or_dense_prompts():
    from app.ai import budget
    from app.ai.provider import LLMRequest

    for prompt in ('{"a":[1,2,3]}' * 50, "日本語のテキスト" * 50, "x"):
        inp, out = budget.call_maximum(LLMRequest(prompt=prompt, max_output_tokens=7, timeout_s=1, purpose="t"))
        assert inp >= len(prompt.encode("utf-8")) and out == 7
