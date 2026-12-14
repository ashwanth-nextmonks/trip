"""WP-ARCH auth seam: OIDC bearer tokens verified locally with PyJWT against an injected, in-memory JWKS.

Keys are generated in-process with `cryptography`; nothing here touches the network."""

from __future__ import annotations

import base64
import hashlib
import hmac
import itertools
import json
import re
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm, RSAAlgorithm
from sqlalchemy import select

from app import clock
from app.auth import (
    JWKS_CACHE_TTL,
    JWKS_MAX_STALENESS,
    InvalidTokenError,
    OIDCTokenVerifier,
    VerifierUnavailableError,
    oidc_user_id,
)
from app.config import Settings
from app.main import create_app
from app.models import Trip, User
from tests.conftest import Api
from tests.test_curation import NOW, approve, place_id, propose, register
from tests.test_curation import grant as grant_role

ISS = "https://issuer.example.test/"
AUD = "trip-api"
SUB = "user-1234567890"
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())
TS = int(NOW.timestamp())


def _jwk(public_key: Any, kid: str, alg: str) -> dict[str, Any]:
    algo = RSAAlgorithm if alg.startswith(("RS", "PS")) else ECAlgorithm
    return {**algo.to_jwk(public_key, as_dict=True), "kid": kid, "alg": alg, "use": "sig"}


class FakeJwks:
    """In-memory JWKS endpoint stand-in: counts fetches and can be made to fail."""

    def __init__(self) -> None:
        self.keys = [_jwk(RSA_KEY.public_key(), "rsa-1", "RS256"), _jwk(EC_KEY.public_key(), "ec-1", "ES256")]
        self.calls = 0
        self.fail = False

    def __call__(self) -> dict[str, Any]:
        self.calls += 1
        if self.fail:
            raise ConnectionError("jwks endpoint down")
        return {"keys": list(self.keys)}


def claims(**overrides: Any) -> dict[str, Any]:
    base = {"iss": ISS, "aud": AUD, "sub": SUB, "iat": TS, "exp": TS + 300}
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not None}


def token(key: Any = RSA_KEY, alg: str = "RS256", kid: str | None = "rsa-1", **overrides: Any) -> str:
    headers = {"kid": kid} if kid is not None else {}
    return jwt.encode(claims(**overrides), key, algorithm=alg, headers=headers)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unsigned_token(header: dict[str, Any], body: dict[str, Any], signature: bytes = b"") -> str:
    return f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(body).encode())}.{_b64(signature)}"


def oidc_settings(url: str, app_env: str = "test", ai_provider: str = "mock") -> Settings:
    return Settings(
        app_env=app_env,
        database_url=url,
        auth_mode="oidc",
        ai_provider=ai_provider,
        oidc_issuer=ISS,
        oidc_audience=AUD,
        oidc_jwks_url="https://issuer.example.test/.well-known/jwks.json",
    )


@pytest.fixture
def frozen() -> Iterator[clock.FrozenClock]:
    with clock.freeze(NOW) as f:
        yield f


@pytest.fixture
def jwks() -> FakeJwks:
    return FakeJwks()


@pytest.fixture
def oidc_client(database, jwks, frozen) -> Iterator[TestClient]:
    verifier = OIDCTokenVerifier(ISS, AUD, ("RS256", "ES256"), 60, jwks)
    app = create_app(oidc_settings(str(database.engine.url)), database=database, token_verifier=verifier)
    with TestClient(app) as c:
        yield c


def bearer(t: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {t}"}


class BearerApi(Api):
    """The shared test client, authenticating with a bearer token instead of X-Dev-User."""

    def __init__(self, client: TestClient, tok: str) -> None:
        super().__init__(client, "unused")
        self.tok = tok

    def _headers(self, key: str | None) -> dict[str, str]:
        return {**bearer(self.tok), "Idempotency-Key": key or f"oidc-test-key-{next(_keys):06d}"}

    def get(self, path: str, **kw: Any):
        return self.client.get(path, headers=bearer(self.tok), **kw)

    def delete(self, path: str):
        return self.client.delete(path, headers=bearer(self.tok))


_keys = itertools.count()


def assert_401(r, tok: str | None = None) -> None:
    assert r.status_code == 401, r.text
    assert r.json()["detail"]["code"] == "UNAUTHENTICATED"
    assert r.headers["WWW-Authenticate"].startswith("Bearer")
    if tok:
        assert tok not in r.text and all(tok not in v for v in r.headers.values())
        for part in tok.split("."):
            if len(part) > 8:
                assert part not in r.text
    assert SUB not in r.text


# --- valid tokens ---------------------------------------------------------------------------------------------------
def test_valid_rs256_token_authenticates_as_namespaced_user(oidc_client, database):
    tok = token()
    assert oidc_client.get("/v1/trips", headers=bearer(tok)).status_code == 200
    api = BearerApi(oidc_client, tok)
    r = api.post("/v1/trips/import-pilot-fixture")
    assert r.status_code == 201, r.text
    expected = oidc_user_id(ISS, SUB)
    assert len(expected) == 48 and re.fullmatch(r"oidc_[A-Za-z0-9_-]{43}", expected)
    digest = base64.urlsafe_b64encode(hashlib.sha256(f"{ISS}\n{SUB}".encode()).digest()).rstrip(b"=").decode()
    assert expected == "oidc_" + digest
    with database.sessionmaker() as s:
        assert s.get(Trip, r.json()["id"]).owner_id == expected
        assert all(SUB not in u for u in s.scalars(select(User.id)))  # raw sub is never stored


def test_valid_es256_token(oidc_client):
    r = oidc_client.get("/v1/trips", headers=bearer(token(EC_KEY, "ES256", "ec-1")))
    assert r.status_code == 200, r.text


def test_health_reports_oidc_without_urls(oidc_client):
    h = oidc_client.get("/health")
    assert h.json()["auth"] == "oidc"
    assert "issuer.example.test" not in h.text


# --- rejected tokens ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": TS - 61},  # expired beyond the 60 s leeway
        {"nbf": TS + 120},  # not yet valid
        {"iat": TS + 600},  # issued in the future
        {"aud": "someone-else"},
        {"iss": "https://evil.example.test/"},
        {"sub": None},
        {"exp": None},
        {"iat": None},
        {"aud": None},
        {"iss": None},
        {"exp": "tomorrow"},
    ],
    ids=["expired", "nbf", "iat-future", "aud", "iss", "no-sub", "no-exp", "no-iat", "no-aud", "no-iss", "exp-str"],
)
def test_claim_violations_are_401(oidc_client, overrides):
    tok = token(**overrides)
    assert_401(oidc_client.get("/v1/trips", headers=bearer(tok)), tok)


def test_expired_within_leeway_is_accepted(oidc_client):
    assert oidc_client.get("/v1/trips", headers=bearer(token(exp=TS - 30))).status_code == 200


def test_bad_signature_with_same_kid_is_401(oidc_client):
    tok = token(OTHER_RSA_KEY)  # kid rsa-1, but signed by a different key
    assert_401(oidc_client.get("/v1/trips", headers=bearer(tok)), tok)


def test_alg_none_is_refused_before_any_key_lookup(oidc_client, jwks):
    tok = unsigned_token({"alg": "none", "kid": "rsa-1", "typ": "JWT"}, claims())
    assert_401(oidc_client.get("/v1/trips", headers=bearer(tok)), tok)
    assert jwks.calls == 0


def test_hs256_signed_with_the_public_key_is_refused(oidc_client, jwks):
    pem = RSA_KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    header = {"alg": "HS256", "kid": "rsa-1", "typ": "JWT"}
    signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims()).encode())}"
    sig = hmac.new(pem, signing_input.encode(), hashlib.sha256).digest()
    tok = f"{signing_input}.{_b64(sig)}"
    assert_401(oidc_client.get("/v1/trips", headers=bearer(tok)), tok)
    assert jwks.calls == 0


def test_missing_kid_is_401(oidc_client, jwks):
    tok = token(kid=None)
    assert_401(oidc_client.get("/v1/trips", headers=bearer(tok)), tok)
    assert jwks.calls == 0


def test_algorithm_must_match_the_keys_declared_alg(oidc_client):
    tok = token(EC_KEY, "ES256", "rsa-1")  # ES256 token pointing at the RSA key
    assert_401(oidc_client.get("/v1/trips", headers=bearer(tok)), tok)


@pytest.mark.parametrize(
    "header",
    [None, "Basic YWxpY2U6c2VjcmV0", "Bearer", "Bearer ", "Bearer a b", "bearer-token", "Bearer not.a.jwt"],
)
def test_missing_or_malformed_authorization_is_401(oidc_client, header):
    headers = {} if header is None else {"Authorization": header}
    r = oidc_client.get("/v1/trips", headers=headers)
    assert_401(r)
    if header is None:
        assert "error=" not in r.headers["WWW-Authenticate"]
    else:
        assert 'error="invalid_token"' in r.headers["WWW-Authenticate"]


def test_dev_header_is_ignored_in_oidc_mode(oidc_client):
    assert_401(oidc_client.get("/v1/trips", headers={"X-Dev-User": "alice"}))
    with_both = {"X-Dev-User": "alice", **bearer(token(sub="bob"))}
    assert oidc_client.get("/v1/trips", headers=with_both).status_code == 200  # the token decides, not the header


# --- key cache ------------------------------------------------------------------------------------------------------
def test_unknown_kid_refetches_once_then_throttles(oidc_client, jwks, frozen):
    assert oidc_client.get("/v1/trips", headers=bearer(token())).status_code == 200
    assert jwks.calls == 1
    new_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rotated = token(new_key, kid="rsa-2")
    assert_401(oidc_client.get("/v1/trips", headers=bearer(rotated)))
    assert jwks.calls == 2  # one refetch for the unknown kid
    assert_401(oidc_client.get("/v1/trips", headers=bearer(token(new_key, kid="rsa-3"))))
    assert jwks.calls == 2  # throttled: no second refetch within 60 s
    jwks.keys.append(_jwk(new_key.public_key(), "rsa-2", "RS256"))  # the issuer rotates its keys
    assert_401(oidc_client.get("/v1/trips", headers=bearer(rotated)))
    assert jwks.calls == 2
    frozen.move_to(NOW + timedelta(seconds=61))
    assert oidc_client.get("/v1/trips", headers=bearer(rotated)).status_code == 200
    assert jwks.calls == 3
    assert oidc_client.get("/v1/trips", headers=bearer(token())).status_code == 200
    assert jwks.calls == 3  # known kids come from the cache


def test_keys_are_cached_for_the_ttl(oidc_client, jwks, frozen):
    for _ in range(3):
        assert oidc_client.get("/v1/trips", headers=bearer(token())).status_code == 200
    assert jwks.calls == 1
    frozen.move_to(NOW + JWKS_CACHE_TTL + timedelta(seconds=1))
    late = token(iat=TS + 600, exp=TS + 1200)
    assert oidc_client.get("/v1/trips", headers=bearer(late)).status_code == 200
    assert jwks.calls == 2


def test_unknown_kid_on_a_stale_cache_fetches_only_once(oidc_client, jwks, frozen):
    assert oidc_client.get("/v1/trips", headers=bearer(token())).status_code == 200
    frozen.move_to(NOW + JWKS_CACHE_TTL + timedelta(seconds=1))
    tok = token(kid="never-published", iat=TS + 600, exp=TS + 1200)
    assert_401(oidc_client.get("/v1/trips", headers=bearer(tok)), tok)
    assert jwks.calls == 2  # the TTL refresh already looked for the kid; no second fetch in the same request


def test_fetch_failure_with_empty_cache_is_503(oidc_client, jwks):
    jwks.fail = True
    r = oidc_client.get("/v1/trips", headers=bearer(token()))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "AUTH_UNAVAILABLE"
    assert "jwks endpoint down" not in r.text


def test_fetch_failure_with_stale_cache_keeps_cached_keys(oidc_client, jwks, frozen):
    assert oidc_client.get("/v1/trips", headers=bearer(token())).status_code == 200
    jwks.fail = True
    frozen.move_to(NOW + JWKS_CACHE_TTL + timedelta(seconds=5))
    late = token(iat=TS + 600, exp=TS + 1200)
    assert oidc_client.get("/v1/trips", headers=bearer(late)).status_code == 200
    assert jwks.calls == 2  # it tried, failed, and kept the cached keys


def test_unusable_jwks_is_treated_as_unavailable(jwks, frozen):
    jwks.keys = [{"kty": "RSA", "kid": "x"}]  # no key material
    v = OIDCTokenVerifier(ISS, AUD, ("RS256",), 60, jwks)
    with pytest.raises(VerifierUnavailableError):
        v.verify(token())
    with pytest.raises(InvalidTokenError):
        v.verify("garbage")


def test_verifier_refuses_symmetric_algorithms_at_construction(jwks):
    for algs in (("HS256",), ("none",), ("RS256", "HS512")):
        with pytest.raises(ValueError):
            OIDCTokenVerifier(ISS, AUD, algs, 60, jwks)


# --- WP-ARCH review round: cache staleness, one fetch per call, no lock during fetches, header handling ------------
def test_cached_keys_survive_fetch_failures_for_at_most_24_hours(jwks, frozen):
    v = OIDCTokenVerifier(ISS, AUD, ("RS256",), 60, jwks)
    assert v.verify(token())
    jwks.fail = True
    almost = NOW + JWKS_MAX_STALENESS
    frozen.move_to(almost)
    ts = int(almost.timestamp())
    assert v.verify(token(iat=ts, exp=ts + 300))  # exactly 24 h after the last good fetch: still usable
    frozen.move_to(almost + timedelta(seconds=1))
    with pytest.raises(VerifierUnavailableError):
        v.verify(token(iat=ts, exp=ts + 300))
    jwks.fail = False
    frozen.move_to(almost + timedelta(seconds=61))  # next attempt allowed: fresh keys, accepted again
    assert v.verify(token(iat=ts + 61, exp=ts + 400))


def test_one_verify_call_fetches_at_most_once(jwks, frozen):
    v = OIDCTokenVerifier(ISS, AUD, ("RS256",), 60, jwks)
    assert v.verify(token())
    jwks.fail = True
    frozen.move_to(NOW + JWKS_CACHE_TTL + timedelta(seconds=1))  # stale cache AND an unknown kid
    late = int((NOW + JWKS_CACHE_TTL).timestamp())
    with pytest.raises(InvalidTokenError):
        v.verify(token(kid="rotated", iat=late, exp=late + 300))
    assert jwks.calls == 2  # the TTL refresh (failed); no second, unknown-kid fetch in the same call


def test_known_kids_do_not_wait_for_a_slow_unknown_kid_refetch(frozen):
    import threading
    import time

    release = threading.Event()
    first = FakeJwks()
    calls = {"n": 0}

    def fetch() -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] > 1:
            release.wait(10)  # the unknown-kid refetch hangs until released
        return first()

    v = OIDCTokenVerifier(ISS, AUD, ("RS256",), 60, fetch)
    assert v.verify(token())
    outcome: list[str] = []

    def unknown() -> None:
        try:
            v.verify(token(kid="rotated"))
        except InvalidTokenError:
            outcome.append("invalid")

    t = threading.Thread(target=unknown)
    t.start()
    deadline = time.monotonic() + 5
    while calls["n"] < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert calls["n"] == 2  # the refetch is in progress
    started = time.monotonic()
    assert v.verify(token()).user_id == oidc_user_id(ISS, SUB)  # served from the cache, no waiting on the fetch
    assert time.monotonic() - started < 2
    release.set()
    t.join(10)
    assert outcome == ["invalid"]


def test_key_family_and_curve_come_from_the_parsed_key(frozen):
    p384 = ec.generate_private_key(ec.SECP384R1())
    jwk_p384 = {**ECAlgorithm.to_jwk(p384.public_key(), as_dict=True), "kid": "ec-384", "use": "sig"}  # no alg
    jwks = FakeJwks()
    jwks.keys.append(jwk_p384)
    v = OIDCTokenVerifier(ISS, AUD, ("ES256", "ES384"), 60, jwks)
    assert v.verify(token(p384, "ES384", "ec-384")).user_id == oidc_user_id(ISS, SUB)
    # An ES256 header against a P-384 key is a mismatch, refused before any signature check.
    header = {"alg": "ES256", "kid": "ec-384", "typ": "JWT"}
    with pytest.raises(InvalidTokenError):
        v.verify(unsigned_token(header, claims(), b"x" * 64))


def test_two_authorization_headers_are_refused(oidc_client):
    tok = token()
    r = oidc_client.get("/v1/trips", headers=[("Authorization", f"Bearer {tok}"), ("Authorization", f"Bearer {tok}")])
    assert_401(r, tok)


@pytest.mark.parametrize("dev_header", ["bad user!", "", "x" * 200, "alice"])
def test_any_dev_header_is_ignored_in_oidc_mode_even_malformed(oidc_client, dev_header):
    r = oidc_client.get("/v1/trips", headers={"X-Dev-User": dev_header, **bearer(token())})
    assert r.status_code == 200, r.text
    assert_401(oidc_client.get("/v1/trips", headers={"X-Dev-User": dev_header}))


def test_malformed_dev_header_is_still_422_in_dev_mode(client):
    r = client.get("/v1/trips", headers={"X-Dev-User": "bad user!"})
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == ["header", "x-dev-user"]
    assert "bad user!" not in r.text


# --- fail closed without an injected verifier -----------------------------------------------------------------------
@pytest.mark.usefixtures("no_fake_now")
def test_oidc_mode_without_a_wired_fetcher_fails_closed(database, frozen):
    # AI off: the mock provider is refused outside development/test (integration, ADR 0005).
    settings = oidc_settings(str(database.engine.url), app_env="production", ai_provider="disabled")
    app = create_app(settings, database=database)
    with TestClient(app) as c:
        r = c.get("/v1/trips", headers=bearer(token()))
        assert r.status_code == 503 and r.json()["detail"]["code"] == "AUTH_UNAVAILABLE"
        assert_401(c.get("/v1/trips"))
        assert c.get("/health").json()["auth"] == "oidc"


# --- dev mode cannot use the oidc_ namespace ------------------------------------------------------------------------
@pytest.mark.parametrize("user", ["oidc_abc", "OIDC_abc", oidc_user_id(ISS, SUB)])
def test_dev_header_cannot_claim_an_oidc_identity(client, user):
    r = client.get("/v1/trips", headers={"X-Dev-User": user})
    assert r.status_code == 401 and r.json()["detail"]["code"] == "UNAUTHENTICATED"


# --- curation records the auth mode ---------------------------------------------------------------------------------
def test_curation_records_oidc_auth_mode(oidc_client, database, seeded):
    cora, ada = token(sub="cora-sub"), token(sub="ada-sub")
    grant_role(database, oidc_user_id(ISS, "cora-sub"), "curator")
    grant_role(database, oidc_user_id(ISS, "ada-sub"), "curation_admin")
    curator, admin = BearerApi(oidc_client, cora), BearerApi(oidc_client, ada)
    src = register(curator)
    assert src.status_code == 201, src.text
    p = propose(curator, place_id(database, "lower-antelope-canyon"), source_id=src.json()["id"])
    assert p.status_code == 201, p.text
    r = approve(admin, p.json())
    assert r.status_code == 200, r.text
    assert r.json()["auth_mode"] == "oidc"


# --- operator script ------------------------------------------------------------------------------------------------
def test_grant_role_script_accepts_oidc_identity(database, monkeypatch, capsys):
    import importlib.util
    from pathlib import Path

    from app.models import UserRole

    path = Path(__file__).resolve().parents[1] / "scripts" / "grant_role.py"
    spec = importlib.util.spec_from_file_location("grant_role_script", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.delenv("AUTH_MODE", raising=False)
    monkeypatch.setenv("DATABASE_URL", database.engine.url.render_as_string(hide_password=False))
    argv = ["grant", "--oidc-issuer", ISS, "--oidc-sub", "ops-sub", "--role", "curator", "--by", "ticket-1"]
    assert mod.main(argv) == 0
    with database.sessionmaker() as s:
        assert s.get(UserRole, (oidc_user_id(ISS, "ops-sub"), "curator")) is not None
    assert "ops-sub" not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        mod.main(["grant", "--oidc-issuer", ISS, "--role", "curator", "--by", "t"])
    with pytest.raises(SystemExit):
        mod.main(["grant", "--user", "x", "--oidc-issuer", ISS, "--oidc-sub", "s", "--role", "curator", "--by", "t"])
    assert mod.main(["grant", "--user", "alice", "--role", "curator", "--by", "t"]) == 0  # existing CLI unchanged
