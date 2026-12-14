"""Adversarial QA for WP-ARCH (pluggable AI providers, OIDC auth seam, usage caps, provider-bound consent, secrets).

Everything runs in-process: keys are generated locally with `cryptography`, JWKS are in-memory dicts, providers are
fakes. No test makes a network call.

The tests originally named `test_BUG_*` encoded the behaviour QA believed correct and failed against the product code
at the time. They were fixed in the WP-ARCH review round and renamed (assertions unchanged); the BUG-n notes next to
each one record what they caught.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import itertools
import json
import logging
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import jwt
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from jwt.algorithms import ECAlgorithm, RSAAlgorithm
from sqlalchemy import String, inspect, select, text

from app import clock
from app.ai import budget
from app.ai.provider import (
    LLMAuthError,
    LLMRateLimitedError,
    LLMRequest,
    LLMResponse,
    LLMTimeoutError,
    LLMUnavailableError,
    LLMUsage,
    ProviderUnavailableError,
)
from app.auth import (
    JWKS_REFETCH_MIN_INTERVAL,
    InvalidTokenError,
    OIDCTokenVerifier,
    VerifierUnavailableError,
    oidc_user_id,
)
from app.config import Settings, load_settings, validate_settings
from app.db import Base
from app.main import create_app
from app.models import AIConsent, AIUsage, EditProposal
from app.proposers import ai
from app.services import CONSENT_POLICY_VERSION, CONSENT_TEXTS, consent_texts_for
from tests.conftest import Api

# =====================================================================================================================
# Shared material
# =====================================================================================================================
ISS = "https://issuer.example.test/"
AUD = "trip-api"
SUB = "qa-subject-0001"
NOW = datetime(2026, 10, 21, 15, 0, tzinfo=UTC)  # trip day 1 (Las Vegas, PDT)
TS = int(NOW.timestamp())
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ATTACKER_RSA = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())
REPO_ROOT = Path(__file__).resolve().parents[4]

SENTINEL_KEY = "sk-QA-SENTINEL-AIKEY-7c1d9e"
SENTINEL_PW = "QA-SENTINEL-DBPW-55aa"
SENTINEL = "QA-SENTINEL-VALUE-0b9f"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64d(seg: str) -> bytes:
    return base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4))


def jwk_for(public_key: Any, kid: Any, alg: str | None, **extra: Any) -> dict[str, Any]:
    algo = RSAAlgorithm if isinstance(public_key, rsa.RSAPublicKey) else ECAlgorithm
    out = {**algo.to_jwk(public_key, as_dict=True), "kid": kid, "use": "sig", **extra}
    if alg is not None:
        out["alg"] = alg
    return {k: v for k, v in out.items() if v is not None}


class Jwks:
    """In-memory JWKS stand-in with call counting and optional latency/failure."""

    def __init__(self, keys: list[Any] | None = None, delay_s: float = 0.0) -> None:
        self.keys = (
            keys
            if keys is not None
            else [
                jwk_for(RSA_KEY.public_key(), "rsa-1", "RS256"),
                jwk_for(EC_KEY.public_key(), "ec-1", "ES256"),
            ]
        )
        self.calls = 0
        self.delay_s = delay_s
        self.fail = False
        self._lock = threading.Lock()

    def __call__(self) -> dict[str, Any]:
        with self._lock:
            self.calls += 1
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.fail:
            raise ConnectionError("jwks down")
        return {"keys": list(self.keys)}


class Clock:
    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def make_verifier(jwks: Jwks | None = None, clk: Clock | None = None, algs=("RS256", "ES256")) -> OIDCTokenVerifier:
    return OIDCTokenVerifier(ISS, AUD, algs, 60, jwks or Jwks(), clock=clk or Clock())


def base_claims(**over: Any) -> dict[str, Any]:
    c: dict[str, Any] = {"iss": ISS, "aud": AUD, "sub": SUB, "iat": TS, "exp": TS + 300}
    c.update(over)
    return {k: v for k, v in c.items() if v is not None}


def good_token(key: Any = RSA_KEY, alg: str = "RS256", kid: Any = "rsa-1", headers: dict | None = None, **over) -> str:
    h = {"kid": kid} if kid is not None else {}
    h.update(headers or {})
    return jwt.encode(base_claims(**over), key, algorithm=alg, headers=h)


def raw_signed(header: dict[str, Any], payload_text: str, key: Any = RSA_KEY) -> str:
    """Sign an arbitrary (possibly non-standard) JSON payload text with RS256 - lets us place Infinity, NaN, huge ints
    and duplicate keys inside a token that carries a genuinely valid issuer signature."""
    signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(payload_text.encode())}"
    sig = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input}.{_b64(sig)}"


RS_HDR = {"alg": "RS256", "kid": "rsa-1", "typ": "JWT"}
BASE_TXT = f'"iss":"{ISS}","aud":"{AUD}","sub":"{SUB}"'


def ptxt(*members: str) -> str:
    """Raw JSON object text: the base claims plus extra members (may repeat names or use Infinity/NaN)."""
    return "{" + ",".join([BASE_TXT, *members]) + "}"


def rejected(v: OIDCTokenVerifier, tok: str) -> bool:
    """True iff the verifier refuses with InvalidTokenError. Any other exception type propagates (and fails the test)."""
    try:
        v.verify(tok)
    except InvalidTokenError:
        return True
    return False


# =====================================================================================================================
# 1. JWT verification - property-based tampering
# =====================================================================================================================
_VALID = good_token()
_VALID_PARTS = _VALID.split(".")
_B64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


@settings(max_examples=250, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(segment=st.integers(0, 2), pos=st.integers(0, 10_000), ch=st.sampled_from(_B64_ALPHABET))
def test_any_single_char_flip_in_header_payload_or_signature_is_rejected(segment, pos, ch):
    """Flip one base64url character anywhere. Either the token is refused with InvalidTokenError, or (base64 slack
    bits only) the decoded bytes are identical to the original - never a different accepted token, never a crash."""
    parts = list(_VALID_PARTS)
    seg = parts[segment]
    i = pos % len(seg)
    if seg[i] == ch:
        return
    parts[segment] = seg[:i] + ch + seg[i + 1 :]
    tampered = ".".join(parts)
    v = make_verifier()
    try:
        ident = v.verify(tampered)
    except InvalidTokenError:
        return
    # Accepted: only legitimate if the bytes are unchanged (non-canonical base64 of the same bytes).
    assert all(_b64d(a) == _b64d(b) for a, b in zip(parts, _VALID_PARTS, strict=True)), "tampered token accepted"
    assert ident.user_id == oidc_user_id(ISS, SUB)


@settings(max_examples=200, deadline=None)
@given(data=st.binary(min_size=0, max_size=400))
def test_random_bytes_and_text_never_crash_the_verifier(data):
    v = make_verifier()
    for candidate in (data.decode("latin-1"), _b64(data), f"{_b64(data)}.{_b64(data)}.{_b64(data)}"):
        assert rejected(v, candidate)


@settings(max_examples=120, deadline=None)
@given(alg=st.one_of(st.text(max_size=12), st.sampled_from(
    ["none", "None", "NONE", "nOnE", "HS256", "HS384", "HS512", "hs256", "RS256 ", " RS256", "rs256", "EdDSA",
     "PS256", "ES512", "RS1", "ES256K"])))  # fmt: skip
def test_header_alg_outside_the_allow_list_is_refused_before_any_key_fetch(alg):
    jwks = Jwks()
    v = make_verifier(jwks, algs=("RS256", "ES256"))
    tok = f"{_b64(json.dumps({'alg': alg, 'kid': 'rsa-1'}).encode())}.{_b64(json.dumps(base_claims()).encode())}.AAAA"
    if alg in ("RS256", "ES256"):
        return
    assert rejected(v, tok)
    assert jwks.calls == 0


def _hmac_token(alg: str, secret: bytes, kid: str = "rsa-1") -> str:
    digest = {"HS256": hashlib.sha256, "HS384": hashlib.sha384, "HS512": hashlib.sha512}[alg]
    si = f"{_b64(json.dumps({'alg': alg, 'kid': kid}).encode())}.{_b64(json.dumps(base_claims()).encode())}"
    return f"{si}.{_b64(hmac.new(secret, si.encode(), digest).digest())}"


@pytest.mark.parametrize("alg", ["HS256", "HS384", "HS512"])
@pytest.mark.parametrize("secret_kind", ["pem", "jwk_json", "n_value"])
def test_hmac_key_confusion_with_any_public_key_encoding_is_refused(alg, secret_kind):
    pub = RSA_KEY.public_key()
    jwk = jwk_for(pub, "rsa-1", "RS256")
    secret = {
        "pem": pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo),
        "jwk_json": json.dumps(jwk).encode(),
        "n_value": jwk["n"].encode(),
    }[secret_kind]
    jwks = Jwks()
    # Even a verifier misconfigured to list every allowed asymmetric alg must never accept HS*.
    v = make_verifier(jwks, algs=("RS256", "RS384", "RS512", "PS256", "ES256", "ES384"))
    assert rejected(v, _hmac_token(alg, secret))
    assert jwks.calls == 0


def test_alg_none_with_and_without_signature_is_refused():
    v = make_verifier()
    body = _b64(json.dumps(base_claims()).encode())
    for alg in ("none", "None"):
        head = _b64(json.dumps({"alg": alg, "kid": "rsa-1"}).encode())
        for sig in ("", "AAAA", _VALID_PARTS[2]):
            assert rejected(v, f"{head}.{body}.{sig}")
        assert rejected(v, f"{head}.{body}")


@pytest.mark.parametrize(
    "alg,key,kid",
    [
        ("RS256", EC_KEY, "ec-1"),  # wrong family for the kid: cannot even sign RS256 with EC; use raw below
        ("ES256", EC_KEY, "rsa-1"),  # EC signature pointing at the RSA kid
        ("PS256", RSA_KEY, "rsa-1"),  # same family, but the JWK declares RS256
        ("ES256", EC_KEY, "ec-1-typo"),
    ],
    ids=["rs256-header-ec-kid", "es256-on-rsa-kid", "ps256-on-rs256-jwk", "unknown-kid"],
)
def test_algorithm_and_key_must_agree(alg, key, kid):
    v = make_verifier(algs=("RS256", "PS256", "ES256"))
    if alg == "RS256" and isinstance(key, ec.EllipticCurvePrivateKey):
        # RS256 header, signature made by the RSA key, but kid points at the EC JWK (declared ES256).
        tok = good_token(RSA_KEY, "RS256", kid)
    else:
        tok = good_token(key, alg, kid)
    assert rejected(v, tok)


def test_jwks_without_alg_still_enforces_key_type():
    """Keys published without "alg" must still not let an RS256 header use an EC key (and vice versa)."""
    jwks = Jwks([jwk_for(RSA_KEY.public_key(), "rsa-1", None), jwk_for(EC_KEY.public_key(), "ec-1", None)])
    v = make_verifier(jwks, algs=("RS256", "PS256", "ES256"))
    assert v.verify(good_token(RSA_KEY, "RS256", "rsa-1")).user_id == oidc_user_id(ISS, SUB)
    assert v.verify(good_token(RSA_KEY, "PS256", "rsa-1")).user_id == oidc_user_id(ISS, SUB)  # RSA family, no alg pin
    assert rejected(v, good_token(EC_KEY, "ES256", "rsa-1"))
    assert rejected(v, good_token(RSA_KEY, "RS256", "ec-1"))


@pytest.mark.parametrize(
    "kid",
    [
        "",
        None,
        123,
        0,
        True,
        ["rsa-1"],
        {"k": "rsa-1"},
        "../../../etc/passwd",
        "rsa-1\x00",
        "RSA-1",
        " rsa-1",
        "x" * 10_000,
    ],
    ids=["empty", "missing", "int", "zero", "bool", "list", "dict", "path", "nul", "case", "space", "huge"],
)
def test_bad_kid_values_are_invalid_never_errors(kid):
    jwks = Jwks()
    v = make_verifier(jwks)
    head = {"alg": "RS256", "typ": "JWT"}
    if kid is not None:
        head["kid"] = kid
    tok = raw_signed(head, json.dumps(base_claims()))
    assert rejected(v, tok)
    assert jwks.calls <= 1  # at most the initial fetch (non-string kids never reach the key lookup)
    if not isinstance(kid, str) or not kid:
        assert jwks.calls == 0


@pytest.mark.parametrize(
    "aud,ok",
    [
        ([AUD], True),
        (["other", AUD], True),
        (["other"], False),
        ([], False),
        ("", False),
        (AUD.upper(), False),
        (AUD + " ", False),
        ([AUD.upper()], False),
    ],
)
def test_audience_variants(aud, ok):
    v = make_verifier()
    tok = good_token(aud=aud)
    if ok:
        assert v.verify(tok).user_id == oidc_user_id(ISS, SUB)
    else:
        assert rejected(v, tok)


@pytest.mark.parametrize(
    "iss",
    [
        ISS.rstrip("/"),
        ISS + "/",
        ISS.upper(),
        "https://ISSUER.example.test/",
        " " + ISS,
        ISS + " ",
        "http://issuer.example.test/",
        "https://issuer.example.test:443/",
        "https://issuer.example.test/.",
        [ISS],
        "https://issuer.example.test%2F",
    ],
)
def test_issuer_must_match_exactly(iss):
    # raw_signed: PyJWT's encoder itself refuses a non-string iss, so sign the payload text directly.
    assert rejected(make_verifier(), raw_signed(RS_HDR, json.dumps(base_claims(iss=iss))))


@pytest.mark.parametrize(
    "over",
    [
        {"exp": str(TS + 300)},
        {"iat": str(TS)},
        {"nbf": str(TS)},
        {"exp": True},
        {"iat": False},
        {"exp": None},
        {"iat": None},
        {"exp": [TS + 300]},
        {"exp": {"v": TS + 300}},
        {"nbf": TS + 61},  # beyond leeway
        {"iat": TS + 61},  # issued in the future beyond leeway
        {"exp": TS - 60},  # expired: now >= exp + leeway
    ],
    ids=lambda o: json.dumps(o)[:40],
)
def test_time_claim_shapes_and_bounds_rejected(over):
    assert rejected(make_verifier(), good_token(**over))


@pytest.mark.parametrize(
    "over",
    [
        {"exp": TS + 300.5, "iat": TS - 0.25},
        {"nbf": TS + 60},  # exactly at the leeway edge is still acceptable
        {"iat": TS + 60},
        {"exp": TS - 59},
    ],
    ids=["floats", "nbf-edge", "iat-edge", "exp-edge"],
)
def test_time_claims_within_bounds_accepted(over):
    assert make_verifier().verify(good_token(**over)).user_id == oidc_user_id(ISS, SUB)


@settings(max_examples=150, deadline=None)
@given(offset=st.integers(-10_000, 10_000))
def test_expiry_property_matches_the_documented_rule(offset):
    """Accepted iff now < exp + leeway (60 s), with iat at now."""
    v = make_verifier()
    tok = good_token(exp=TS + offset)
    assert (not rejected(v, tok)) == (TS < TS + offset + 60)


# --- BUG-1: time claims that are not finite numbers -----------------------------------------------------------------
# A token carrying a *valid issuer signature* but exp/nbf as an integer too large for a float makes `_time_claim`'s
# float() raise OverflowError, which is not InvalidTokenError: verify() crashes and the HTTP layer answers 500.
# exp/nbf/iat given as JSON Infinity/NaN (Python's json accepts them) pass every comparison, so exp=Infinity or NaN
# produces a token that never expires. Exploiting either requires the issuer to sign such a token (low severity,
# defence in depth), but the verifier's contract is "anything not acceptable -> InvalidTokenError".
@pytest.mark.parametrize(
    "payload",
    [
        ptxt(f'"iat":{TS}', '"exp":1' + "0" * 400),
        ptxt(f'"iat":{TS}', f'"exp":{TS + 300}', '"nbf":9' + "9" * 400),
        ptxt('"iat":1' + "0" * 400, f'"exp":{TS + 300}'),
    ],
    ids=["exp-huge-int", "nbf-huge-int", "iat-huge-int"],
)
def test_huge_integer_time_claims_are_invalid_tokens_not_overflow(payload):
    assert rejected(make_verifier(), raw_signed(RS_HDR, payload))


@pytest.mark.parametrize(
    "payload",
    [
        ptxt(f'"iat":{TS}', '"exp":Infinity'),
        ptxt(f'"iat":{TS}', '"exp":NaN'),
        ptxt('"iat":NaN', f'"exp":{TS + 300}'),
        ptxt(f'"iat":{TS}', f'"exp":{TS + 300}', '"nbf":NaN'),
    ],
    ids=["exp-inf", "exp-nan", "iat-nan", "nbf-nan"],
)
def test_non_finite_time_claims_are_rejected(payload):
    assert rejected(make_verifier(), raw_signed(RS_HDR, payload))


def test_duplicate_claims_use_one_consistent_value():
    """RFC 7519 s4: duplicate member names must be rejected or the lexically last one used. The verifier uses Python's
    json (last wins) for every check, so the identity is the last `sub` and an expired first `exp` is overridden."""
    v = make_verifier()
    dup_sub = raw_signed(RS_HDR, ptxt(f'"iat":{TS}', f'"exp":{TS + 300}', '"sub":"second"'))
    assert v.verify(dup_sub).user_id == oidc_user_id(ISS, "second")
    dup_iss = raw_signed(RS_HDR, ptxt(f'"iat":{TS}', f'"exp":{TS + 300}', '"iss":"https://evil/"'))
    assert rejected(v, dup_iss)  # last iss is the evil one: refused, not "first one matched"


def test_crit_header_is_refused():
    v = make_verifier()
    assert rejected(v, raw_signed({**RS_HDR, "crit": ["x-ext"], "x-ext": 1}, json.dumps(base_claims())))
    assert rejected(v, raw_signed({**RS_HDR, "crit": ["b64"], "b64": False}, json.dumps(base_claims())))


def test_missing_typ_is_accepted():
    assert make_verifier().verify(raw_signed({"alg": "RS256", "kid": "rsa-1"}, json.dumps(base_claims())))


@pytest.mark.parametrize("field", ["jwk", "jku", "x5u", "x5c"])
def test_embedded_or_remote_key_headers_are_ignored(field):
    """An attacker signs with their own key and points the header at it; the verifier must only use the JWKS."""
    atk_jwk = jwk_for(ATTACKER_RSA.public_key(), "rsa-1", "RS256")
    value = {
        "jwk": atk_jwk,
        "jku": "https://attacker.example/jwks.json",
        "x5u": "https://attacker.example/cert.pem",
        "x5c": ["MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA"],
    }[field]
    jwks = Jwks()
    v = make_verifier(jwks)
    tok = jwt.encode(base_claims(), ATTACKER_RSA, algorithm="RS256", headers={"kid": "rsa-1", field: value})
    assert rejected(v, tok)
    assert jwks.calls == 1  # only the configured fetcher, once


def test_oversized_and_non_ascii_tokens_are_invalid():
    v = make_verifier()
    assert rejected(v, "a" * 1_000_000)
    assert rejected(v, good_token() + "A" * 200_000)
    assert rejected(v, "é.ü.ß")
    assert rejected(v, "‮" + good_token())
    big_claim = good_token(pad="x" * 300_000)  # a validly signed huge token is still only a token
    assert v.verify(big_claim).user_id == oidc_user_id(ISS, SUB)


# --- JWKS content -----------------------------------------------------------------------------------------------------
def test_jwks_keys_without_kid_or_for_encryption_are_never_used():
    enc_key = jwk_for(EC_KEY.public_key(), "ec-enc", "ES256", use="enc")
    no_kid = jwk_for(ATTACKER_RSA.public_key(), None, "RS256")
    jwks = Jwks([jwk_for(RSA_KEY.public_key(), "rsa-1", "RS256"), enc_key, no_kid])
    v = make_verifier(jwks)
    assert v.verify(good_token()).user_id == oidc_user_id(ISS, SUB)
    assert rejected(v, good_token(EC_KEY, "ES256", "ec-enc"))
    assert rejected(v, good_token(ATTACKER_RSA, "RS256", kid=None))
    assert rejected(v, good_token(ATTACKER_RSA, "RS256", kid=""))


def test_jwks_with_mixed_and_unusable_keys_keeps_the_usable_ones():
    keys = [
        "not-a-dict",
        {"kty": "RSA", "kid": "broken"},  # no key material
        {"kty": "zzz", "kid": "unknown-kty"},
        {"kty": "oct", "k": _b64(b"shared-secret"), "kid": "oct-1"},  # symmetric key published by mistake
        jwk_for(RSA_KEY.public_key(), "rsa-1", "RS256"),
        jwk_for(EC_KEY.public_key(), "ec-1", "ES256"),
    ]
    v = make_verifier(Jwks(keys))
    assert v.verify(good_token()).user_id == oidc_user_id(ISS, SUB)
    assert v.verify(good_token(EC_KEY, "ES256", "ec-1")).user_id == oidc_user_id(ISS, SUB)
    assert rejected(v, _hmac_token("HS256", b"shared-secret", kid="oct-1"))
    assert rejected(v, good_token(RSA_KEY, "RS256", "oct-1"))  # RSA header against the oct key
    assert rejected(v, good_token(RSA_KEY, "RS256", "broken"))


def test_jwks_duplicate_kid_does_not_mix_key_and_declared_alg():
    """Two entries share a kid: an EC key (ES256) after the RSA one. The verifier must not end up with the RSA key
    while trusting the EC entry's alg/kty (or vice versa) - either way an RS256 token for that kid must be consistent."""
    keys = [jwk_for(RSA_KEY.public_key(), "dup", "RS256"), jwk_for(EC_KEY.public_key(), "dup", "ES256")]
    v = make_verifier(Jwks(keys))
    rs, es = good_token(RSA_KEY, "RS256", "dup"), good_token(EC_KEY, "ES256", "dup")
    outcomes = {"rs": not rejected(v, rs), "es": not rejected(v, es)}
    assert sum(outcomes.values()) <= 1  # never both: a kid maps to exactly one key


def test_many_unknown_kids_cause_at_most_one_refetch_per_interval():
    jwks, clk = Jwks(), Clock()
    v = make_verifier(jwks, clk)
    assert v.verify(good_token())
    for i in range(300):
        assert rejected(v, good_token(kid=f"unknown-{i}"))
    assert jwks.calls == 2  # initial + one unknown-kid refetch
    clk.at = NOW + JWKS_REFETCH_MIN_INTERVAL - timedelta(microseconds=1)
    assert rejected(v, good_token(kid="unknown-x", iat=TS + 59))
    assert jwks.calls == 2
    clk.at = NOW + JWKS_REFETCH_MIN_INTERVAL
    assert rejected(v, good_token(kid="unknown-y", iat=TS + 60, exp=TS + 400))
    assert jwks.calls == 3


def test_fetch_outage_with_nothing_cached_is_unavailable_and_throttled():
    jwks, clk = Jwks(), Clock()
    jwks.fail = True
    v = make_verifier(jwks, clk)
    for _ in range(50):
        with pytest.raises(VerifierUnavailableError):
            v.verify(good_token())
    assert jwks.calls == 1  # throttled: no fetch storm against a failing issuer
    jwks.fail = False
    clk.at = NOW + timedelta(seconds=61)
    assert v.verify(good_token(iat=TS + 61, exp=TS + 400))
    assert jwks.calls == 2


def test_concurrent_verifies_with_a_slow_fetcher_fetch_once_and_all_succeed():
    jwks = Jwks(delay_s=0.3)
    v = make_verifier(jwks)
    tok = good_token()
    results: list[Any] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(16)

    def work() -> None:
        barrier.wait()
        try:
            results.append(v.verify(tok).user_id)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    assert results == [oidc_user_id(ISS, SUB)] * 16
    assert jwks.calls == 1


def test_concurrent_unknown_kids_with_a_slow_fetcher_refetch_once():
    jwks = Jwks(delay_s=0.1)
    v = make_verifier(jwks)
    assert v.verify(good_token())
    toks = [good_token(kid=f"rot-{i}") for i in range(12)]
    outcomes: list[bool] = []
    threads = [threading.Thread(target=lambda t=t: outcomes.append(rejected(v, t))) for t in toks]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert outcomes == [True] * 12
    assert jwks.calls == 2


# =====================================================================================================================
# 2. JWT at the HTTP boundary
# =====================================================================================================================
def oidc_settings(url: str, app_env: str = "test") -> Settings:
    return Settings(
        app_env=app_env,
        database_url=url,
        auth_mode="oidc",
        ai_provider="mock",
        oidc_issuer=ISS,
        oidc_audience=AUD,
        oidc_jwks_url="https://issuer.example.test/jwks",
    )


@pytest.fixture
def frozen() -> Iterator[clock.FrozenClock]:
    with clock.freeze(NOW) as f:
        yield f


@pytest.fixture
def oidc_http(database, frozen) -> Iterator[TestClient]:
    v = OIDCTokenVerifier(ISS, AUD, ("RS256", "ES256"), 60, Jwks())
    app = create_app(oidc_settings(str(database.engine.url)), database=database, token_verifier=v)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.mark.parametrize(
    "fmt", ["Bearer {t}", "bearer {t}", "BEARER {t}", "bEaReR {t}", "Bearer   {t}", "Bearer {t}  "]
)
def test_bearer_scheme_is_case_insensitive_and_tolerates_extra_spaces(oidc_http, fmt):
    r = oidc_http.get("/v1/trips", headers={"Authorization": fmt.format(t=good_token())})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    "fmt",
    ["Bearer\t{t}", "Bearer{t}", "Token {t}", "Bearer {t} extra", "Bearer {t},{t}", "Basic {t}", "{t}", "Bearer: {t}"],
)
def test_malformed_bearer_forms_are_401(oidc_http, fmt):
    tok = good_token()
    r = oidc_http.get("/v1/trips", headers={"Authorization": fmt.format(t=tok)})
    assert r.status_code == 401, r.text
    assert tok not in r.text


def test_non_ascii_and_oversized_authorization_headers_are_401_not_500(oidc_http):
    r = oidc_http.get("/v1/trips", headers=[(b"authorization", "Bearer é.ü.ß".encode())])
    assert r.status_code == 401, r.text
    r = oidc_http.get("/v1/trips", headers={"Authorization": "Bearer " + "A" * 60_000})
    assert r.status_code in (401, 431), r.text


def test_multiple_authorization_headers_first_invalid_second_valid_is_not_authenticated(oidc_http):
    r = oidc_http.get(
        "/v1/trips", headers=[("Authorization", "Bearer garbage"), ("Authorization", f"Bearer {good_token()}")]
    )
    assert r.status_code == 401, r.text


# BUG-2 (low, hardening): with two Authorization headers the app silently uses the first one. Authorization is not a
# list-valued header (RFC 9110 s5.3); a proxy that checks the *last* header and this app that trusts the *first* can
# disagree about who the caller is. Expected: an ambiguous credential is refused (400/401).
def test_multiple_authorization_headers_are_ambiguous_and_refused(oidc_http):
    other = good_token(sub="someone-else")
    r = oidc_http.get(
        "/v1/trips", headers=[("Authorization", f"Bearer {good_token()}"), ("Authorization", f"Bearer {other}")]
    )
    assert r.status_code in (400, 401), r.status_code


# BUG-1 at the HTTP layer: the OverflowError escapes as an unhandled 500 (no JSON detail, no WWW-Authenticate).
def test_signed_token_with_huge_exp_is_401_not_500(oidc_http):
    tok = raw_signed(RS_HDR, ptxt(f'"iat":{TS}', '"exp":1' + "0" * 400))
    r = oidc_http.get("/v1/trips", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 401, r.status_code


def test_dev_header_alongside_bad_bearer_does_not_authenticate(oidc_http):
    r = oidc_http.get("/v1/trips", headers={"X-Dev-User": "alice", "Authorization": "Bearer x.y.z"})
    assert r.status_code == 401


# =====================================================================================================================
# 3. Configuration fuzzing
# =====================================================================================================================
CONFIG_ENV = (
    "APP_ENV", "AUTH_MODE", "AI_PROVIDER", "EDIT_PROPOSER_AI", "AI_MONTHLY_TOKEN_CAP", "AI_USER_REQUESTS_PER_MINUTE",
    "AI_TIMEOUT_S", "AI_API_KEY", "OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_JWKS_URL", "OIDC_ALGORITHMS", "OIDC_LEEWAY_S",
    "DATABASE_URL", "TRIP_FAKE_NOW",
)  # fmt: skip


@pytest.fixture
def env(monkeypatch):
    for name in CONFIG_ENV:
        monkeypatch.delenv(name, raising=False)

    def set_env(**values: str) -> None:
        for k, v in values.items():
            monkeypatch.setenv(k, v)

    return set_env


@pytest.mark.parametrize(
    "app_env",
    ["Production", "production", "prod", "PRODUCTION", "Test", "TEST", " test", "test ", "test\t", "Development",
     "DEVELOPMENT", "dev", "develop", "testing", "staging", "local", "test,development", "x"],
)  # fmt: skip
def test_dev_auth_refused_for_every_app_env_except_exact_development_or_test(env, app_env):
    env(APP_ENV=app_env, AUTH_MODE="dev")
    with pytest.raises(RuntimeError, match="AUTH_MODE=dev is only allowed"):
        load_settings()
    with pytest.raises(RuntimeError):
        create_app(Settings(app_env=app_env, database_url="sqlite://", auth_mode="dev", ai_provider="mock"))


def test_dev_auth_refused_when_app_env_is_unset(env):
    env(AUTH_MODE="dev")
    with pytest.raises(RuntimeError, match="AUTH_MODE=dev is only allowed"):
        load_settings()
    with pytest.raises(RuntimeError):
        validate_settings(Settings(app_env="", database_url="sqlite://", auth_mode="dev", ai_provider="mock"))


@settings(max_examples=300, deadline=None)
@given(app_env=st.text(max_size=20))
def test_property_dev_auth_allowed_iff_app_env_is_exactly_development_or_test(app_env):
    s = Settings(app_env=app_env, database_url="sqlite://", auth_mode="dev", ai_provider="mock")
    if app_env in ("development", "test"):
        validate_settings(s)
    else:
        with pytest.raises(RuntimeError, match="AUTH_MODE=dev is only allowed"):
            validate_settings(s)


@pytest.mark.parametrize(
    "mode", ["DEV", "Dev", " dev", "dev ", "dev\n", "OIDC", "Oidc", " oidc", "", "none", "disabled"]
)
@pytest.mark.parametrize("app_env", ["test", "production"])
def test_auth_mode_variants_fail_closed(env, mode, app_env):
    env(APP_ENV=app_env, AUTH_MODE=mode)
    if mode == "" and app_env == "test":
        # Windows deletes a variable set to "" - AUTH_MODE then defaults to dev, which test allows.
        import os

        if "AUTH_MODE" not in os.environ:
            return
    with pytest.raises(RuntimeError):
        load_settings()


@pytest.mark.parametrize(
    "value,ok",
    [("mock", "mock"), (" mock", "mock"), ("mock ", "mock"), ("disabled", "disabled"), (" disabled\t", "disabled"),
     ("MOCK", None), ("Mock", None), ("Disabled", None), ("DISABLED", None), ("off", None), ("none", None),
     ("false", None), ("mock\x0b", "mock"), ("mo ck", None), ("mock,disabled", None)],
)  # fmt: skip
def test_ai_provider_env_variants(env, value, ok):
    env(APP_ENV="test", AI_PROVIDER=value)
    if ok is None:
        with pytest.raises(RuntimeError, match="AI_PROVIDER is not a registered provider"):
            load_settings()
    else:
        assert load_settings().ai_provider == ok


@pytest.mark.parametrize(
    "name,value",
    [
        ("AI_MONTHLY_TOKEN_CAP", "-1"), ("AI_MONTHLY_TOKEN_CAP", "1.5"), ("AI_MONTHLY_TOKEN_CAP", "1e3"),
        ("AI_MONTHLY_TOKEN_CAP", "0x10"), ("AI_MONTHLY_TOKEN_CAP", "NaN"), ("AI_MONTHLY_TOKEN_CAP", "9" * 5000),
        ("AI_USER_REQUESTS_PER_MINUTE", "0"), ("AI_USER_REQUESTS_PER_MINUTE", "-5"),
        ("AI_USER_REQUESTS_PER_MINUTE", "1.0"), ("AI_USER_REQUESTS_PER_MINUTE", "true"),
        ("AI_TIMEOUT_S", "0"), ("AI_TIMEOUT_S", "-1"), ("AI_TIMEOUT_S", "nan"), ("AI_TIMEOUT_S", "inf"),
        ("AI_TIMEOUT_S", "-inf"), ("AI_TIMEOUT_S", "300.0001"), ("AI_TIMEOUT_S", "1e309"), ("AI_TIMEOUT_S", "x" * 5000),
        ("OIDC_LEEWAY_S", "301"), ("OIDC_LEEWAY_S", "-1"), ("OIDC_LEEWAY_S", "60.0"),
    ],
)  # fmt: skip
def test_numeric_settings_edge_cases_are_refused(env, name, value):
    env(APP_ENV="test", **{name: value})
    with pytest.raises(RuntimeError) as err:
        load_settings()
    assert name in str(err.value)
    assert value not in str(err.value) or len(value) < 2  # never echo the supplied value


@pytest.mark.parametrize(
    "name,value,attr,expected",
    [
        ("AI_MONTHLY_TOKEN_CAP", "0", "ai_monthly_token_cap", 0),
        ("AI_MONTHLY_TOKEN_CAP", " 42 ", "ai_monthly_token_cap", 42),
        ("AI_USER_REQUESTS_PER_MINUTE", "1", "ai_user_requests_per_minute", 1),
        ("AI_TIMEOUT_S", "300", "ai_timeout_s", 300.0),
        ("AI_TIMEOUT_S", "0.5", "ai_timeout_s", 0.5),
        ("OIDC_LEEWAY_S", "0", "oidc_leeway_s", 0),
        ("OIDC_LEEWAY_S", "300", "oidc_leeway_s", 300),
    ],
)
def test_numeric_settings_boundaries_accepted(env, name, value, attr, expected):
    env(APP_ENV="test", **{name: value})
    assert getattr(load_settings(), attr) == expected


@pytest.mark.parametrize(
    "kw",
    [
        {"ai_monthly_token_cap": True}, {"ai_monthly_token_cap": -1}, {"ai_monthly_token_cap": 1.0},
        {"ai_user_requests_per_minute": True}, {"ai_user_requests_per_minute": 0},
        {"ai_user_requests_per_minute": 2.0}, {"ai_timeout_s": float("nan")}, {"ai_timeout_s": float("inf")},
        {"ai_timeout_s": 0}, {"ai_timeout_s": True}, {"ai_timeout_s": 300.01}, {"ai_api_key": SENTINEL_KEY},
        {"ai_provider": "MOCK"}, {"auth_mode": "DEV"},
    ],
    ids=lambda kw: next(iter(kw)) + "=" + repr(next(iter(kw.values())))[:12],
)  # fmt: skip
def test_settings_built_in_code_cannot_bypass_validation(kw):
    s = Settings(**{"app_env": "test", "database_url": "sqlite://", "auth_mode": "dev", "ai_provider": "mock", **kw})
    with pytest.raises(RuntimeError) as err:
        create_app(s)
    assert SENTINEL_KEY not in "".join(traceback.format_exception(err.value))


@pytest.mark.parametrize(
    "values",
    [
        {"APP_ENV": SENTINEL},  # dev auth refused
        {"AUTH_MODE": SENTINEL},
        {"AI_PROVIDER": SENTINEL},
        {"EDIT_PROPOSER_AI": SENTINEL},
        {"AI_PROVIDER": "mock", "EDIT_PROPOSER_AI": SENTINEL},
        {"AI_MONTHLY_TOKEN_CAP": SENTINEL},
        {"AI_USER_REQUESTS_PER_MINUTE": SENTINEL},
        {"AI_TIMEOUT_S": SENTINEL},
        {"OIDC_LEEWAY_S": SENTINEL},
        {"AUTH_MODE": "oidc", "OIDC_ISSUER": f"https://{SENTINEL}.example", "OIDC_AUDIENCE": "a",
         "OIDC_JWKS_URL": SENTINEL},
        {"AUTH_MODE": "oidc", "OIDC_ISSUER": SENTINEL, "OIDC_AUDIENCE": "a", "OIDC_JWKS_URL": "https://j.example/k"},
        {"AUTH_MODE": "oidc", "OIDC_ISSUER": "https://i.example", "OIDC_AUDIENCE": "a",
         "OIDC_JWKS_URL": "https://j.example/k", "OIDC_ALGORITHMS": f"HS256{SENTINEL}"},
        {"AUTH_MODE": "oidc", "OIDC_ISSUER": "https://i.example", "OIDC_AUDIENCE": "a",
         "OIDC_JWKS_URL": "https://j.example/k", "OIDC_ALGORITHMS": SENTINEL},
        {"AUTH_MODE": "oidc", "OIDC_ISSUER": "https://i.example", "OIDC_AUDIENCE": SENTINEL},  # missing JWKS URL
    ],
    ids=lambda v: ",".join(v)[:50],
)  # fmt: skip
def test_config_errors_never_contain_supplied_values_anywhere_in_the_traceback(env, caplog, values):
    caplog.set_level(logging.DEBUG)
    env(APP_ENV="test", AI_API_KEY=SENTINEL_KEY)
    env(**values)
    with pytest.raises(RuntimeError) as err:
        load_settings()
    tb = "".join(traceback.format_exception(err.value))
    for secret in (SENTINEL, SENTINEL_KEY):
        assert secret not in tb
        assert secret not in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        f"postgresql+psycopg://trip:{SENTINEL_PW}@db:notaport/trip",
        f"postgresql+psycopg://trip:{SENTINEL_PW}@[::1/trip",
        f"nosuchdialect://trip:{SENTINEL_PW}@h/db",
        f"postgresql+psycopg://trip:{SENTINEL_PW}@h/db?sslmode=%%%",
    ],
)
def test_bad_database_url_errors_do_not_leak_the_password(url, caplog):
    caplog.set_level(logging.DEBUG)
    s = Settings(app_env="test", database_url=url, auth_mode="dev", ai_provider="mock", ai_api_key=None)
    assert SENTINEL_PW not in repr(s)
    try:
        app = create_app(s)
    except Exception as e:  # noqa: BLE001 - any error is fine; its text must not carry the password
        assert SENTINEL_PW not in "".join(traceback.format_exception(e))
    else:
        app.state.db.engine.dispose()
    assert SENTINEL_PW not in caplog.text


# =====================================================================================================================
# 4. AI caps over HTTP
# =====================================================================================================================
ASK = "skip Hoover Dam"
_k = itertools.count()


class ReportingProvider:
    """Mock identity (so the mock consent text applies) with fixed, reported token usage and switchable failures."""

    provider_id = "mock"
    display_name = ai.MOCK_DISPLAY_NAME
    model_id = "qa-reporting-1"
    op_origin = "mock_ai"

    def __init__(self, tokens_in: int = 5, tokens_out: int = 5) -> None:
        self.tokens = (tokens_in, tokens_out)
        self.calls = 0
        self.behaviour: Callable[[LLMRequest], LLMResponse] | None = None
        self.mock = ai.MockModelClient()

    def complete(self, req: LLMRequest) -> LLMResponse:
        self.calls += 1
        if self.behaviour is not None:
            return self.behaviour(req)
        return LLMResponse(self.mock.complete(req.prompt), self.model_id, LLMUsage(*self.tokens, "reported"))


class OtherVendor(ReportingProvider):
    provider_id = "other-vendor"
    display_name = "Other Vendor <b>Ltd</b> (QA double)"
    model_id = "other-1"


@pytest.fixture
def mk(database) -> Iterator[Callable[..., TestClient]]:
    opened: list[TestClient] = []

    def make(model_client: Any = None, **kw: Any) -> TestClient:
        base = {"app_env": "test", "database_url": str(database.engine.url), "auth_mode": "dev", "ai_provider": "mock"}
        app = create_app(Settings(**{**base, **kw}), database=database, model_client=model_client)
        c = TestClient(app, raise_server_exceptions=False)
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


def grant(api: Api, trip: dict[str, Any], scope: str = "ai_edit_proposals", text_: str | None = None):
    body = text_ if text_ is not None else CONSENT_TEXTS[scope]
    return api.post(
        f"{T(trip)}/consents",
        json={
            "scope": scope,
            "policy_version": CONSENT_POLICY_VERSION,
            "consent_text_sha256": hashlib.sha256(body.encode()).hexdigest(),
        },
    )


def ask(api: Api, trip: dict[str, Any], d: dict[str, Any], key: str | None = None, text_: str = ASK):
    return api.post(
        f"{T(trip)}/versions/{d['id']}/proposals",
        json={"text": text_, "proposer": "ai", "expected_revision": d["revision"]},
        key=key,
    )


def assist(api: Api, trip: dict[str, Any], d: dict[str, Any], mode: str = "change", key: str | None = None):
    return api.post(
        f"{T(trip)}/assist",
        json={"text": ASK, "mode": mode, "version_id": d["id"], "expected_revision": d["revision"], "proposer": "ai"},
        key=key,
    )


def rows(database) -> list[AIUsage]:
    with database.sessionmaker() as s:
        return list(s.scalars(select(AIUsage).order_by(AIUsage.created_at)))


def test_rate_limit_boundary_is_exactly_60_seconds(mk, database):
    t0 = datetime(2026, 10, 22, 16, 0, tzinfo=UTC)
    with clock.freeze(t0) as f:
        api = Api(mk(ai_user_requests_per_minute=1), "alice")
        trip, d = setup_trip(api)
        grant(api, trip)
        assert ask(api, trip, d).status_code == 201
        f.move_to(t0 + timedelta(seconds=59, microseconds=999_000))
        r = ask(api, trip, d)
        assert r.status_code == 429 and r.headers["Retry-After"] == "1" and r.json()["detail"]["retry_after_s"] == 1
        f.move_to(t0 + timedelta(seconds=60))
        assert ask(api, trip, d).status_code == 201
    assert len(rows(database)) == 2


def test_rate_limit_retry_after_counts_from_the_oldest_call_that_must_expire(mk):
    t0 = datetime(2026, 10, 23, 18, 0, tzinfo=UTC)
    with clock.freeze(t0) as f:
        api = Api(mk(ai_user_requests_per_minute=3), "alice")
        trip, d = setup_trip(api)
        grant(api, trip)
        for sec in (0, 10, 20):
            f.move_to(t0 + timedelta(seconds=sec))
            assert ask(api, trip, d).status_code == 201
        f.move_to(t0 + timedelta(seconds=25))
        assert ask(api, trip, d).json()["detail"]["retry_after_s"] == 35
        f.move_to(t0 + timedelta(seconds=60))
        assert ask(api, trip, d).status_code == 201  # the t0 call left the window


def test_rate_limits_are_independent_per_user(mk):
    with clock.freeze(NOW):
        c = mk(ai_user_requests_per_minute=2)
        users = [Api(c, u) for u in ("alice", "bob", "carol")]
        setups = [setup_trip(u) for u in users]
        for u, (trip, _) in zip(users, setups, strict=True):
            grant(u, trip)
        for u, (trip, d) in zip(users, setups, strict=True):
            assert ask(u, trip, d).status_code == 201
            assert ask(u, trip, d).status_code == 201
        for u, (trip, d) in zip(users, setups, strict=True):
            assert ask(u, trip, d).status_code == 429


@pytest.mark.parametrize("cap,third_allowed", [(20, False), (21, True), (19, False)])
def test_budget_at_exactly_the_cap(mk, database, cap, third_allowed):
    p = ReportingProvider(5, 5)  # 10 tokens per call
    with clock.freeze(NOW):
        api = Api(mk(model_client=p, ai_monthly_token_cap=cap, ai_user_requests_per_minute=100), "alice")
        trip, d = setup_trip(api)
        grant(api, trip)
        assert ask(api, trip, d).status_code == 201  # 0 used
        second = ask(api, trip, d)  # 10 used
        assert second.status_code == (201 if cap > 10 else 503)
        third = ask(api, trip, d)  # 20 used
        assert (third.status_code == 201) is third_allowed, third.text
        if not third_allowed:
            assert third.json()["detail"]["reason"] == "budget_exhausted"


@pytest.mark.parametrize(
    "local_before,local_after",
    [
        # Las Vegas (PST after 2026-11-01): Dec 31 15:59 local is Dec 31 23:59 UTC; 16:01 local is Jan 1 UTC.
        (datetime(2026, 12, 31, 15, 59, tzinfo=ZoneInfo("America/Los_Angeles")),
         datetime(2026, 12, 31, 16, 1, tzinfo=ZoneInfo("America/Los_Angeles"))),
        # Utah (MST): 16:59 / 17:01 local.
        (datetime(2026, 12, 31, 16, 59, tzinfo=ZoneInfo("America/Denver")),
         datetime(2026, 12, 31, 17, 1, tzinfo=ZoneInfo("America/Denver"))),
        # Arizona (MST all year, no DST): same as Denver in winter.
        (datetime(2026, 12, 31, 16, 59, tzinfo=ZoneInfo("America/Phoenix")),
         datetime(2026, 12, 31, 17, 1, tzinfo=ZoneInfo("America/Phoenix"))),
        # Oct -> Nov during the trip window, the night before DST ends: Denver is MDT (UTC-6), Phoenix MST (UTC-7).
        (datetime(2026, 10, 31, 17, 59, tzinfo=ZoneInfo("America/Denver")),
         datetime(2026, 10, 31, 18, 1, tzinfo=ZoneInfo("America/Denver"))),
        (datetime(2026, 10, 31, 16, 59, tzinfo=ZoneInfo("America/Phoenix")),
         datetime(2026, 10, 31, 17, 1, tzinfo=ZoneInfo("America/Phoenix"))),
    ],
    ids=["vegas-dec", "denver-dec", "phoenix-dec", "denver-oct-mdt", "phoenix-oct-mst"],
)  # fmt: skip
def test_month_rollover_follows_utc_midnight_not_local_midnight(mk, database, local_before, local_after):
    assert local_before.astimezone(UTC).month != local_after.astimezone(UTC).month  # self-check of the fixture
    assert local_before.date() == local_after.date()  # same local calendar day on both sides
    p = ReportingProvider(5, 5)
    with clock.freeze(local_before) as f:
        api = Api(mk(model_client=p, ai_monthly_token_cap=10, ai_user_requests_per_minute=100), "alice")
        trip, d = setup_trip(api)
        grant(api, trip)
        assert ask(api, trip, d).status_code == 201
        assert ask(api, trip, d).json()["detail"]["reason"] == "budget_exhausted"
        f.move_to(local_after)
        assert ask(api, trip, d).status_code == 201
    with database.sessionmaker() as s:
        # Counted from the UTC month start onward: the new month sees only its own call.
        assert budget.tokens_used_this_month(s, local_after) == 10
    assert sorted(u.created_at.month for u in rows(database)) == sorted(
        [local_before.astimezone(UTC).month, local_after.astimezone(UTC).month]
    )


def test_idempotent_replay_of_an_ai_proposal_does_not_call_or_count_again_even_when_capped(mk, database):
    p = ReportingProvider(5, 5)
    with clock.freeze(NOW):
        api = Api(mk(model_client=p, ai_monthly_token_cap=10, ai_user_requests_per_minute=1), "alice")
        trip, d = setup_trip(api)
        grant(api, trip)
        first = ask(api, trip, d, key="qa-replay-key-0001")
        assert first.status_code == 201
        # Now both the rate limit and the budget are exhausted for alice.
        for _ in range(5):
            again = ask(api, trip, d, key="qa-replay-key-0001")
            assert again.status_code == 201 and again.headers.get("Idempotent-Replay") == "true"
            assert again.json() == first.json()
        assert p.calls == 1 and len(rows(database)) == 1
        # Same key, different text: refused, and still no provider call.
        r = ask(api, trip, d, key="qa-replay-key-0001", text_="skip Horseshoe Bend")
        assert r.status_code == 422 and r.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"
        # A fresh key is subject to the caps (no bypass through the idempotency layer).
        r = ask(api, trip, d, key="qa-replay-key-0002")
        assert r.status_code in (429, 503)
        assert p.calls == 1 and len(rows(database)) == 1


def test_idempotency_key_after_a_provider_error_is_not_stored_and_retry_is_counted(mk, database):
    p = ReportingProvider()

    def boom(_req: LLMRequest) -> LLMResponse:
        raise LLMUnavailableError("down")

    p.behaviour = boom
    with clock.freeze(NOW):
        api = Api(mk(model_client=p, ai_user_requests_per_minute=100), "alice")
        trip, d = setup_trip(api)
        grant(api, trip)
        assert ask(api, trip, d, key="qa-err-key-00001").status_code == 503
        p.behaviour = None
        r = ask(api, trip, d, key="qa-err-key-00001")
        assert r.status_code == 201 and r.headers.get("Idempotent-Replay") is None
    assert sorted(u.status for u in rows(database)) == ["error", "ok"]


def test_assist_change_with_ai_requires_consent_and_obeys_caps(mk, database):
    p = ReportingProvider(5, 5)
    t0 = NOW
    with clock.freeze(t0) as f:
        api = Api(mk(model_client=p, ai_monthly_token_cap=20, ai_user_requests_per_minute=1), "alice")
        trip, d = setup_trip(api)
        r = assist(api, trip, d)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"
        assert p.calls == 0 and rows(database) == []
        grant(api, trip)
        r = assist(api, trip, d)
        assert r.status_code == 200, r.text
        assert r.json()["kind"] == "proposal" and r.json()["auto_applied"] is False
        assert r.json()["proposal"]["proposer"] == "mock_ai"
        r = assist(api, trip, d)
        assert r.status_code == 429 and r.json()["detail"]["code"] == "AI_RATE_LIMITED"
        f.move_to(t0 + timedelta(seconds=61))
        assert assist(api, trip, d).status_code == 200  # 10 used < 20
        f.move_to(t0 + timedelta(seconds=122))
        r = assist(api, trip, d)  # 20 used >= 20
        assert r.status_code == 503 and r.json()["detail"]["reason"] == "budget_exhausted"
    assert p.calls == 2 and len(rows(database)) == 2


def test_assist_auto_mode_with_ai_proposer_never_calls_the_model(mk, database):
    p = ReportingProvider()
    api = Api(mk(model_client=p), "alice")
    trip, d = setup_trip(api)  # no consent at all
    r = assist(api, trip, d, mode="auto")
    assert r.status_code == 200 and r.json()["kind"] == "search"
    assert p.calls == 0 and rows(database) == []


def test_assist_with_ai_disabled_is_503_disabled(mk, database):
    api = Api(mk(ai_provider="disabled"), "alice")
    trip, d = setup_trip(api)
    r = assist(api, trip, d)
    assert r.status_code == 503 and r.json()["detail"]["reason"] == "disabled"
    assert rows(database) == []


@pytest.mark.parametrize(
    "exc,reason",
    [
        (LLMTimeoutError("t"), "provider_timeout"),
        (TimeoutError("t"), "provider_timeout"),
        (LLMAuthError(f"401 key {SENTINEL_KEY}"), "provider_unavailable"),
        (LLMRateLimitedError("429"), "provider_unavailable"),
        (LLMUnavailableError("down"), "provider_unavailable"),
        (ProviderUnavailableError("generic"), "provider_unavailable"),
        (ValueError(f"sdk raised ValueError {SENTINEL_KEY}"), "provider_unavailable"),
        (KeyError("choices"), "provider_unavailable"),
        (RecursionError("deep"), "provider_unavailable"),
        (ConnectionResetError("reset"), "provider_unavailable"),
    ],
    ids=lambda x: type(x).__name__ if isinstance(x, BaseException) else x,
)
def test_every_provider_exception_is_503_with_an_error_usage_row(mk, database, caplog, exc, reason):
    caplog.set_level(logging.DEBUG)
    p = ReportingProvider()

    def raise_it(_req: LLMRequest) -> LLMResponse:
        raise exc

    p.behaviour = raise_it
    api = Api(mk(model_client=p), "alice")
    trip, d = setup_trip(api)
    grant(api, trip)
    r = ask(api, trip, d)
    assert r.status_code == 503, r.text
    assert r.json()["detail"] == {
        "code": "AI_PROPOSER_UNAVAILABLE",
        "message": "The AI assistant is unavailable. Try again or use the rule parser.",
        "reason": reason,
    }
    assert SENTINEL_KEY not in r.text and SENTINEL_KEY not in caplog.text
    [row] = rows(database)
    assert row.status == "error" and row.input_tokens == row.output_tokens == 0
    with database.sessionmaker() as s:
        assert s.scalars(select(EditProposal)).all() == []


@pytest.mark.parametrize(
    "reply",
    [
        "not json",
        "[]",
        "{}",
        '{"ops": {}}',
        '{"ops": [], "extra": 1}',
        json.dumps({"ops": [{}] * 51}),
        "null",
        "Infinity",
    ],
)
def test_invalid_provider_output_is_counted_and_stored_as_invalid(mk, database, reply):
    p = ReportingProvider()
    p.behaviour = lambda _req: LLMResponse(reply, "qa-reporting-1", LLMUsage(11, 4, "reported"))
    api = Api(mk(model_client=p), "alice")
    trip, d = setup_trip(api)
    grant(api, trip)
    r = ask(api, trip, d)
    assert r.status_code == 201 and r.json()["status"] == "invalid", r.text
    [row] = rows(database)
    assert (row.status, row.input_tokens, row.output_tokens) == ("invalid", 11, 4)


def test_negative_reported_usage_is_clamped_to_zero(mk, database):
    p = ReportingProvider(-1000, -5)
    api = Api(mk(model_client=p), "alice")
    trip, d = setup_trip(api)
    grant(api, trip)
    assert ask(api, trip, d).status_code == 201
    [row] = rows(database)
    assert row.input_tokens == 0 and row.output_tokens == 0


# --- BUG-3: malformed provider *responses* become 500 and the call is not counted ----------------------------------
# `call_model` only checks that the reply is an LLMResponse with str text. A provider/adapter that returns a
# model_id that is not a str, usage None, a non-finite or huge token count makes `_ai_ops` crash *after* the provider
# was called (TypeError / AttributeError / ValueError / OverflowError) -> unhandled 500, the session rolls back and the
# reserved usage row is lost, so the call is neither refused nor counted against the rate limit or the monthly budget.
# Expected: 503 AI_PROPOSER_UNAVAILABLE (or 201 invalid) and one usage row recorded.
@pytest.mark.parametrize(
    "make_reply",
    [
        lambda t: LLMResponse(t, None, LLMUsage(1, 1, "reported")),  # type: ignore[arg-type]
        lambda t: LLMResponse(t, "m", None),  # type: ignore[arg-type]
        lambda t: LLMResponse(t, "m", LLMUsage(float("nan"), 1, "reported")),  # type: ignore[arg-type]
        lambda t: LLMResponse(t, "m", LLMUsage(2**70, 1, "reported")),
    ],
    ids=["model_id-None", "usage-None", "usage-nan", "usage-2^70"],
)
def test_malformed_provider_response_is_503_and_counted(mk, database, make_reply):
    p = ReportingProvider()
    p.behaviour = lambda req: make_reply(p.mock.complete(req.prompt))
    api = Api(mk(model_client=p), "alice")
    trip, d = setup_trip(api)
    grant(api, trip)
    r = ask(api, trip, d)
    assert r.status_code in (201, 503), r.status_code
    assert len(rows(database)) == 1


# =====================================================================================================================
# 5. Consent bound to the provider
# =====================================================================================================================
def test_pending_proposal_from_provider_a_after_switch_to_provider_b(mk, database):
    """WP-ARCH review decision (supersedes the earlier observed behaviour): a pending proposal made under provider A
    cannot be applied once the server runs provider B - without B's consent it is 403 CONSENT_REQUIRED, and with B's
    consent it is 409 AI_PROPOSAL_STALE because B's model did not make it. Its status stays pending either way, and B
    never sees the trip."""
    a = Api(mk(), "alice")
    trip, d = setup_trip(a)
    grant(a, trip)
    prop = ask(a, trip, d)
    assert prop.status_code == 201 and prop.json()["status"] == "pending"
    vendor = OtherVendor()
    b = Api(mk(model_client=vendor), "alice")
    assert b.get(f"{T(trip)}/consents").json() == {"ai_edit_proposals": False, "share_profiles_with_ai": False}
    r = b.post(f"{T(trip)}/proposals/{prop.json()['id']}/apply", json={"expected_revision": d["revision"]})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED", r.text
    assert vendor.calls == 0
    # A new AI request under B still needs B's consent.
    assert ask(b, trip, d).status_code == 403
    assert grant(b, trip, text_=consent_texts_for(OtherVendor.display_name)["ai_edit_proposals"]).status_code == 201
    r = b.post(f"{T(trip)}/proposals/{prop.json()['id']}/apply", json={"expected_revision": d["revision"]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "AI_PROPOSAL_STALE", r.text
    assert vendor.calls == 0
    with database.sessionmaker() as s:
        assert s.get(EditProposal, prop.json()["id"]).status == "pending"


def test_revoking_under_provider_b_voids_provider_a_pending_proposals_and_grants(mk, database):
    a = Api(mk(), "alice")
    trip, d = setup_trip(a)
    grant(a, trip)
    grant(a, trip, "share_profiles_with_ai")
    prop = ask(a, trip, d).json()
    b = Api(mk(model_client=OtherVendor()), "alice")
    assert b.delete(f"{T(trip)}/consents/share_profiles_with_ai").status_code == 200
    with database.sessionmaker() as s:
        assert s.get(EditProposal, prop["id"]).status == "rejected"
        active = s.scalars(select(AIConsent).where(AIConsent.revoked_at.is_(None))).all()
    assert [(c.scope, c.provider_id) for c in active] == [("ai_edit_proposals", "mock")]
    assert b.delete(f"{T(trip)}/consents/ai_edit_proposals").status_code == 200
    assert a.get(f"{T(trip)}/consents").json() == {"ai_edit_proposals": False, "share_profiles_with_ai": False}


def test_consent_sha_for_one_provider_is_refused_by_another(mk):
    vendor_texts = consent_texts_for(OtherVendor.display_name)
    a = Api(mk(), "alice")  # mock server
    trip, _ = setup_trip(a)
    r = grant(a, trip, text_=vendor_texts["ai_edit_proposals"])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "CONSENT_TEXT_MISMATCH"
    b = Api(mk(model_client=OtherVendor()), "alice")
    assert grant(b, trip).status_code == 422  # mock's text on the vendor server
    assert grant(b, trip, text_=vendor_texts["ai_edit_proposals"]).status_code == 201
    # The vendor display name (with markup) is reproduced verbatim, never interpreted.
    body = b.get("/v1/meta/consent-texts").json()
    assert "<b>Ltd</b>" in body["scopes"]["ai_edit_proposals"]["text"]


def test_disabled_server_refuses_grant_but_still_revokes(mk, database):
    a = Api(mk(), "alice")
    trip, _ = setup_trip(a)
    grant(a, trip)
    off = Api(mk(ai_provider="disabled"), "alice")
    r = grant(off, trip)
    assert r.status_code == 503 and r.json()["detail"]["reason"] == "disabled"
    assert off.delete(f"{T(trip)}/consents/ai_edit_proposals").status_code == 200
    with database.sessionmaker() as s:
        assert all(c.revoked_at is not None for c in s.scalars(select(AIConsent)))


def test_delete_me_leaves_no_ai_row_referencing_the_user(mk, database):
    p = ReportingProvider()
    c = mk(model_client=p)
    alice, bob = Api(c, "alice"), Api(c, "bob")
    for u in (alice, bob):
        trip, d = setup_trip(u)
        grant(u, trip)
        grant(u, trip, "share_profiles_with_ai")
        assert ask(u, trip, d).status_code == 201
        trip2, d2 = setup_trip(u)
        grant(u, trip2)
        assert ask(u, trip2, d2).status_code == 201
        assert u.delete(T(trip2)).status_code == 204  # a deleted trip's detached usage row still names the user
    assert alice.delete("/v1/me").status_code == 204
    with database.sessionmaker() as s:
        assert s.scalars(select(AIConsent).where(AIConsent.user_id == "alice")).all() == []
        assert s.scalars(select(AIUsage).where(AIUsage.user_id == "alice")).all() == []
        assert len(s.scalars(select(AIUsage).where(AIUsage.user_id.is_(None))).all()) == 2  # anonymised, still counted
        assert len(s.scalars(select(AIUsage).where(AIUsage.user_id == "bob")).all()) == 2
        # bob's deleted trip took its consent with it; the two grants on his remaining trip stay.
        assert len(s.scalars(select(AIConsent).where(AIConsent.user_id == "bob")).all()) == 2
        # Every string column of every table: nothing still equals the deleted user id.
        leftovers = []
        for table in Base.metadata.sorted_tables:
            for col in table.columns:
                if isinstance(col.type, String):
                    n = s.execute(select(text("count(*)")).select_from(table).where(col == "alice")).scalar()
                    if n:
                        leftovers.append(f"{table.name}.{col.name}={n}")
        assert leftovers == []


# =====================================================================================================================
# 6. Secrets
# =====================================================================================================================
def test_sentinel_secrets_never_appear_in_any_public_surface_or_log(database, caplog):
    caplog.set_level(logging.DEBUG)
    from app.config import Secret

    class LeakyProvider(ReportingProvider):
        def complete(self, req: LLMRequest) -> LLMResponse:
            raise LLMAuthError(f"provider refused key {SENTINEL_KEY} for db {SENTINEL_PW}")

    s = Settings(
        app_env="test",
        database_url=str(database.engine.url),
        auth_mode="dev",
        ai_provider="mock",
        ai_api_key=Secret(SENTINEL_KEY),
    )
    pw_settings = Settings(
        app_env="test",
        database_url=f"postgresql+psycopg://trip:{SENTINEL_PW}@db.internal/trip",
        auth_mode="dev",
        ai_provider="mock",
        ai_api_key=Secret(SENTINEL_KEY),
    )
    for text_ in (repr(s), str(s), repr(pw_settings), f"{pw_settings}"):
        assert SENTINEL_KEY not in text_ and SENTINEL_PW not in text_
    app = create_app(s, database=database, model_client=LeakyProvider())
    with TestClient(app, raise_server_exceptions=False) as c:
        api = Api(c, "alice")
        bodies = []
        for path in ("/health", "/openapi.json", "/v1/meta/ai", "/v1/meta/consent-texts", "/v1/meta/edit-ops-schema",
                     "/v1/meta/parser-commands", "/v1/meta/live-intel-schema", "/v1/trips/nope", "/v1/does-not-exist"):  # fmt: skip
            bodies.append(api.get(path).text)
        bodies.append(c.get("/v1/trips").text)  # 401
        bodies.append(c.get("/v1/trips", headers={"X-Dev-User": "bad user!"}).text)  # 422
        trip, d = setup_trip(api)
        grant(api, trip)
        r = ask(api, trip, d)
        assert r.status_code == 503
        bodies.append(r.text)
        bodies.extend(str(v) for v in r.headers.values())
        bodies.append(api.get(f"{T(trip)}/audit").text)
    for b in bodies:
        assert SENTINEL_KEY not in b and SENTINEL_PW not in b
    assert SENTINEL_KEY not in caplog.text and SENTINEL_PW not in caplog.text
    with database.sessionmaker() as sess:
        for row in rows(database):
            assert SENTINEL_KEY not in json.dumps({k: str(v) for k, v in row.__dict__.items() if not k.startswith("_")})
        dumped = [str(r) for r in sess.execute(text("select * from audit_events")).all()]
        assert all(SENTINEL_KEY not in x for x in dumped)


def test_committed_openapi_contract_has_no_secret_settings():
    spec = (REPO_ROOT / "packages" / "contracts" / "openapi.json").read_text(encoding="utf-8")
    lowered = spec.lower()
    for needle in ("ai_api_key", "api_key", "sk-", "password", "database_url", "jwks_url", "oidc_issuer"):
        assert needle not in lowered, needle


def test_usage_table_has_no_text_columns_that_could_hold_prompts(database):
    cols = {c["name"] for c in inspect(database.engine).get_columns("ai_usage")}
    assert cols == {
        "id", "user_id", "trip_id", "provider_id", "model_id", "status", "input_tokens", "output_tokens",
        "usage_source", "created_at",
    }  # fmt: skip
