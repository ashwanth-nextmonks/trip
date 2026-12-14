"""WP-ARCH startup rules: unsafe or incomplete configuration refuses to start, from the environment
(load_settings) and from a Settings object built in code (create_app)."""

from __future__ import annotations

from typing import Any

import pytest

from app.config import OIDC_DEFAULT_ALGORITHMS, Settings, load_settings
from app.main import create_app

ENV = (
    "APP_ENV",
    "AUTH_MODE",
    "AI_PROVIDER",
    "EDIT_PROPOSER_AI",
    "AI_MONTHLY_TOKEN_CAP",
    "AI_USER_REQUESTS_PER_MINUTE",
    "AI_TIMEOUT_S",
    "AI_API_KEY",
    "OIDC_ISSUER",
    "OIDC_AUDIENCE",
    "OIDC_JWKS_URL",
    "OIDC_ALGORITHMS",
    "OIDC_LEEWAY_S",
)
OIDC_OK = {
    "AUTH_MODE": "oidc",
    "OIDC_ISSUER": "https://issuer.example.test/",
    "OIDC_AUDIENCE": "trip-api",
    "OIDC_JWKS_URL": "https://issuer.example.test/jwks",
}


@pytest.fixture
def env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APP_ENV", "test")

    def set_env(**values: str) -> None:
        for k, v in values.items():
            monkeypatch.setenv(k, v)

    return set_env


def refuses(match: str) -> Any:
    return pytest.raises(RuntimeError, match=match)


def oidc_settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "app_env": "production",
        "database_url": "sqlite://",
        "auth_mode": "oidc",
        "ai_provider": "mock",
        "oidc_issuer": "https://issuer.example.test/",
        "oidc_audience": "trip-api",
        "oidc_jwks_url": "https://issuer.example.test/jwks",
    }
    return Settings(**{**base, **kw})


# --- auth -----------------------------------------------------------------------------------------------------------
@pytest.mark.usefixtures("no_fake_now")
def test_production_refuses_dev_auth(env):
    env(APP_ENV="production")
    with refuses("AUTH_MODE=dev is only allowed when APP_ENV is development or test"):
        load_settings()
    with refuses("AUTH_MODE=dev is only allowed when APP_ENV is development or test"):
        create_app(Settings(app_env="production", database_url="sqlite://", auth_mode="dev", ai_provider="mock"))


def test_unknown_auth_mode_refused(env):
    env(AUTH_MODE="bogus")
    with refuses("AUTH_MODE must be one of: dev, oidc"):
        load_settings()
    with refuses("AUTH_MODE must be one of"):
        create_app(Settings(app_env="test", database_url="sqlite://", auth_mode="bogus", ai_provider="mock"))


@pytest.mark.usefixtures("no_fake_now")
@pytest.mark.parametrize("missing", ["OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_JWKS_URL"])
def test_oidc_requires_issuer_audience_and_jwks(env, missing):
    env(**{k: v for k, v in OIDC_OK.items() if k != missing})
    with refuses(f"AUTH_MODE=oidc requires {missing}"):
        load_settings()
    field = missing.lower()
    with refuses("AUTH_MODE=oidc requires"):
        create_app(oidc_settings(**{field: None}))


@pytest.mark.usefixtures("no_fake_now")
@pytest.mark.parametrize("algs", ["none", "RS256,none", "HS256", "RS256,HS256", "hs512", "NONE"])
def test_oidc_refuses_none_and_hmac_algorithms(env, algs):
    env(**OIDC_OK, OIDC_ALGORITHMS=algs)
    with refuses("must not include 'none' or HMAC"):
        load_settings()
    with refuses("must not include 'none' or HMAC"):
        create_app(oidc_settings(oidc_algorithms=tuple(algs.split(","))))


@pytest.mark.parametrize("algs", ["RS1", "EdDSA", " , "])
def test_oidc_refuses_algorithms_outside_the_allow_list(env, algs):
    env(**OIDC_OK, OIDC_ALGORITHMS=algs)
    with pytest.raises(RuntimeError, match="OIDC_ALGORITHMS"):
        load_settings()


@pytest.mark.usefixtures("no_fake_now")
@pytest.mark.parametrize("field", ["OIDC_ISSUER", "OIDC_JWKS_URL"])
def test_production_oidc_requires_https(env, field):
    env(**OIDC_OK, APP_ENV="production")
    env(**{field: "http://issuer.example.test/x"})
    with refuses(f"{field} must be an https:// URL"):
        load_settings()
    with refuses(f"{field} must be an https:// URL"):
        create_app(oidc_settings(**{field.lower(): "http://issuer.example.test/x"}))
    env(**{field: "issuer.example.test"})  # no scheme at all
    with refuses(field):
        load_settings()


def test_dev_envs_may_use_http_oidc_urls(env):
    env(
        **{**OIDC_OK, "OIDC_ISSUER": "http://localhost:8080/realms/dev", "OIDC_JWKS_URL": "http://localhost:8080/certs"}
    )
    assert load_settings().oidc_issuer == "http://localhost:8080/realms/dev"


def test_valid_production_oidc_settings_load(env):
    env(**OIDC_OK, APP_ENV="production", OIDC_ALGORITHMS="ES256, PS256", OIDC_LEEWAY_S="0")
    s = load_settings()
    assert s.auth_mode == "oidc" and s.oidc_algorithms == ("ES256", "PS256") and s.oidc_leeway_s == 0


def test_oidc_defaults(env):
    env(**OIDC_OK)
    s = load_settings()
    assert s.oidc_algorithms == OIDC_DEFAULT_ALGORITHMS == ("RS256", "ES256") and s.oidc_leeway_s == 60


@pytest.mark.parametrize("value", ["-1", "301", "1.5", "soon"])
def test_oidc_leeway_bounds(env, value):
    env(**OIDC_OK, OIDC_LEEWAY_S=value)
    with refuses("OIDC_LEEWAY_S must be a whole number between 0 and 300"):
        load_settings()


# --- AI provider ----------------------------------------------------------------------------------------------------
def test_unknown_ai_provider_refused_and_lists_registered(env):
    env(AI_PROVIDER="bogus")
    with refuses("registered: disabled, mock"):
        load_settings()
    with refuses("registered: disabled, mock"):
        create_app(Settings(app_env="test", database_url="sqlite://", auth_mode="dev", ai_provider="bogus"))


def test_conflicting_ai_provider_and_legacy_alias_refused(env):
    env(AI_PROVIDER="mock", EDIT_PROPOSER_AI="disabled")
    with refuses("AI_PROVIDER and the deprecated EDIT_PROPOSER_AI"):
        load_settings()


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, "mock"),
        ({"EDIT_PROPOSER_AI": "disabled"}, "disabled"),  # deprecated alias still honoured alone
        ({"AI_PROVIDER": "disabled"}, "disabled"),
        ({"AI_PROVIDER": "mock", "EDIT_PROPOSER_AI": "mock"}, "mock"),  # agreeing values are fine
        ({"AI_PROVIDER": "", "EDIT_PROPOSER_AI": "disabled"}, "disabled"),  # empty means unset
    ],
)
def test_ai_provider_resolution(env, values, expected):
    env(**values)
    assert load_settings().ai_provider == expected


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("AI_MONTHLY_TOKEN_CAP", "-1", "AI_MONTHLY_TOKEN_CAP must be a whole number >= 0"),
        ("AI_MONTHLY_TOKEN_CAP", "lots", "AI_MONTHLY_TOKEN_CAP must be a whole number >= 0"),
        ("AI_MONTHLY_TOKEN_CAP", "1e6", "AI_MONTHLY_TOKEN_CAP must be a whole number >= 0"),
        ("AI_USER_REQUESTS_PER_MINUTE", "0", "AI_USER_REQUESTS_PER_MINUTE must be a whole number >= 1"),
        ("AI_USER_REQUESTS_PER_MINUTE", "six", "AI_USER_REQUESTS_PER_MINUTE must be a whole number >= 1"),
        ("AI_TIMEOUT_S", "0", "AI_TIMEOUT_S must be a number of seconds greater than 0"),
        ("AI_TIMEOUT_S", "-3", "AI_TIMEOUT_S must be a number of seconds greater than 0"),
        ("AI_TIMEOUT_S", "nan", "AI_TIMEOUT_S must be a number of seconds greater than 0"),
        ("AI_TIMEOUT_S", "inf", "AI_TIMEOUT_S must be a number of seconds greater than 0"),
        ("AI_TIMEOUT_S", "fast", "AI_TIMEOUT_S must be a number of seconds greater than 0"),
    ],
)
def test_invalid_numbers_refuse_to_start(env, name, value, message):
    env(**{name: value})
    with refuses(message):
        load_settings()


def test_numeric_settings_parse(env):
    env(AI_MONTHLY_TOKEN_CAP="0", AI_USER_REQUESTS_PER_MINUTE="12", AI_TIMEOUT_S="7.5")
    s = load_settings()
    assert (s.ai_monthly_token_cap, s.ai_user_requests_per_minute, s.ai_timeout_s) == (0, 12, 7.5)


@pytest.mark.parametrize(
    "kw",
    [
        {"ai_monthly_token_cap": -5},
        {"ai_user_requests_per_minute": 0},
        {"ai_timeout_s": 0.0},
        {"ai_api_key": "plain-string-not-wrapped"},
    ],
)
def test_create_app_rechecks_ai_settings(kw):
    with pytest.raises(RuntimeError):
        create_app(Settings(app_env="test", database_url="sqlite://", auth_mode="dev", ai_provider="mock", **kw))


def test_ai_api_key_is_wrapped(env):
    env(AI_API_KEY="  sk-test-value  ")
    s = load_settings()
    assert s.ai_api_key is not None and s.ai_api_key.reveal() == "sk-test-value"
    assert "sk-test-value" not in repr(s)
