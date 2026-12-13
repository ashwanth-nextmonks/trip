"""Authentication seam. `AUTH_MODE=dev` trusts an `X-Dev-User` header (development/test only); `AUTH_MODE=oidc`
verifies `Authorization: Bearer <JWT>` access tokens from an OpenID Connect issuer, locally, with PyJWT.

The sign-in provider is chosen later, so no JWKS fetcher is wired: `create_app` builds the verifier with
`unwired_jwks_fetcher`, which fails closed (503 AUTH_UNAVAILABLE), until a fetcher is injected. PyJWT's own
`PyJWKClient` is deliberately not used because it performs HTTP itself.

User ids for OIDC identities are "oidc_" + base64url(sha256(issuer + "\\n" + sub)) without padding (48 characters).
The raw `sub` is never stored; the "oidc_" prefix is refused in dev mode so the two namespaces cannot collide.

Open question (ADR 0003): `typ`/`azp` are not checked yet, so an ID token whose `aud` matches is accepted like an
access token; to be decided with the chosen identity provider."""

from __future__ import annotations

import base64
import hashlib
import math
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from . import clock as app_clock

OIDC_USER_PREFIX = "oidc_"
JWKS_CACHE_TTL = timedelta(seconds=600)
JWKS_REFETCH_MIN_INTERVAL = timedelta(seconds=60)
# Cached keys keep working while fetches fail, but only this long after the last successful fetch.
JWKS_MAX_STALENESS = timedelta(hours=24)
REQUIRED_CLAIMS = ("exp", "iat", "iss", "aud", "sub")
MAX_TIME_CLAIM = 2**53  # largest integer a JSON number carries exactly; anything beyond is malformed
_KEY_FAMILY = {"RS": "RSA", "PS": "RSA", "ES": "EC"}
_EC_CURVE = {"ES256": "secp256r1", "ES384": "secp384r1", "ES512": "secp521r1", "ES256K": "secp256k1"}


class InvalidTokenError(Exception):
    """The bearer token is not acceptable. Maps to 401; never carries the token or its claims."""


class VerifierUnavailableError(Exception):
    """Keys cannot be obtained, so no token can be verified. Maps to 503 (fail closed, never open)."""


@dataclass(frozen=True)
class VerifiedIdentity:
    user_id: str
    issuer: str
    subject_hash: str


class TokenVerifier(Protocol):
    def verify(self, token: str) -> VerifiedIdentity: ...


def _subject_digest(issuer: str, subject: str) -> str:
    digest = hashlib.sha256(f"{issuer}\n{subject}".encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def oidc_user_id(issuer: str, subject: str) -> str:
    """Namespaced, non-reversible user id for an (issuer, sub) pair. 48 characters of [A-Za-z0-9_-]."""
    return OIDC_USER_PREFIX + _subject_digest(issuer, subject)


def unwired_jwks_fetcher() -> dict[str, Any]:
    raise VerifierUnavailableError("JWKS fetching is not wired until a sign-in provider is chosen")


def _time_claim(claims: dict[str, Any], name: str) -> float:
    """A NumericDate: a finite JSON number within +-2^53. Booleans, NaN, Infinity and huge integers are malformed."""
    value = claims.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise InvalidTokenError("token time claims are malformed")
    if isinstance(value, float) and not math.isfinite(value):
        raise InvalidTokenError("token time claims are malformed")
    if abs(value) > MAX_TIME_CLAIM:  # int compared exactly, before any float() conversion can overflow
        raise InvalidTokenError("token time claims are malformed")
    return float(value)


@dataclass(frozen=True)
class _Key:
    """One usable signing key. Everything here comes from the same parsed JWK entry."""

    key: Any
    family: str  # "RSA" | "EC", from the parsed public key object
    curve: str | None  # EC curve name, from the parsed public key object
    alg: str | None  # "alg" the JWK declares, if any


def _parse_jwk(entry: Any) -> tuple[str, _Key] | None:
    """(kid, key) for a usable public signing key; None for anything else (no kid, encryption key, symmetric or
    private key material, unknown type, unparseable)."""
    if not isinstance(entry, dict):
        return None
    try:
        jwk = jwt.PyJWK(entry)
    except Exception:  # noqa: BLE001 - an unusable entry is skipped, never a crash
        return None
    kid = jwk.key_id
    if not isinstance(kid, str) or not kid or jwk.public_key_use not in (None, "sig"):
        return None
    key = jwk.key
    if isinstance(key, rsa.RSAPublicKey):
        family, curve = "RSA", None
    elif isinstance(key, ec.EllipticCurvePublicKey):
        family, curve = "EC", key.curve.name
    else:
        return None
    return kid, _Key(key=key, family=family, curve=curve, alg=jwk.algorithm_name if "alg" in entry else None)


class OIDCTokenVerifier:
    """Verifies signed OIDC access/ID tokens against a JWKS supplied by an injected `fetch_jwks()`.

    Order: the unverified header is read first and the token refused unless `alg` is on the asymmetric allow-list and
    a `kid` is present; only then is a key looked up. Claims exp, iat, iss, aud and sub are required; nbf is honoured;
    time claims must be finite JSON numbers within +-2^53 (anything else is an invalid token); time checks use the
    injected clock with `leeway_s`. The key family (RSA/EC, and the EC curve) is taken from the parsed key itself.

    Keys are cached for 600 s; an unknown kid triggers at most one refetch per 60 s, and one verify call fetches at
    most once. If a fetch fails with keys cached, the cached keys keep working for up to 24 h after the last
    successful fetch; after that, or with nothing cached, every request gets VerifierUnavailableError. Fetches run
    outside the lock and are single-flight: concurrent callers that need keys wait for the fetch in progress."""

    def __init__(
        self,
        issuer: str,
        audience: str,
        algorithms: Iterable[str],
        leeway_s: int,
        fetch_jwks: Callable[[], dict[str, Any]],
        clock: Callable[[], datetime] = app_clock.utcnow,
    ) -> None:
        algs = tuple(algorithms)
        for alg in algs:
            if alg.lower() == "none" or alg.upper().startswith("HS") or alg[:2] not in _KEY_FAMILY:
                raise ValueError("only asymmetric RS*, PS* and ES* algorithms can be allowed")
        self.issuer, self.audience, self.algorithms = issuer, audience, algs
        self.leeway = timedelta(seconds=leeway_s)
        self._fetch_jwks, self._clock = fetch_jwks, clock
        self._keys: dict[str, _Key] = {}
        self._fetched_at: datetime | None = None  # last successful fetch
        self._attempted_at: datetime | None = None  # last fetch attempt, successful or not
        self._kid_refetch_at: datetime | None = None  # last refetch caused by an unknown kid
        self._fetching = False  # single-flight: at most one fetch in progress, run outside the lock
        self._cond = threading.Condition()

    # --- keys ------------------------------------------------------------------------------------------------------
    def _load(self) -> dict[str, _Key] | None:
        """One fetch + parse (called without the lock). The usable keys, or None on any failure."""
        try:
            raw = self._fetch_jwks()
            entries = raw.get("keys") if isinstance(raw, dict) else None
        except Exception:  # noqa: BLE001 - any fetch failure is "keys unavailable", never a crash
            return None
        if not isinstance(entries, list):
            return None
        keys: dict[str, _Key] = {}
        for entry in entries:
            parsed = _parse_jwk(entry)
            if parsed is not None:
                kid, key = parsed
                keys[kid] = key  # a repeated kid: the later entry wins whole (key and declared alg together)
        return keys or None

    def _key_for(self, kid: str) -> _Key:
        fetched = False  # at most one fetch per verify call
        while True:
            with self._cond:
                now = self._clock()
                can_attempt = self._attempted_at is None or now - self._attempted_at >= JWKS_REFETCH_MIN_INTERVAL
                stale = self._fetched_at is None or now - self._fetched_at >= JWKS_CACHE_TTL
                kid_refetch_ok = self._kid_refetch_at is None or now - self._kid_refetch_at >= JWKS_REFETCH_MIN_INTERVAL
                need_ttl = stale and can_attempt
                need_kid = bool(self._keys) and kid not in self._keys and kid_refetch_ok
                too_old = self._fetched_at is None or now - self._fetched_at > JWKS_MAX_STALENESS
                usable_now = kid in self._keys and not too_old
                if not fetched and self._fetching and not usable_now:
                    self._cond.wait()  # another caller is fetching keys we need: decide again once it is done
                    continue
                if fetched or self._fetching or not (need_ttl or need_kid):
                    # Served from the cache (a fetch in progress elsewhere never blocks a cached, usable kid).
                    if not self._keys or too_old:
                        raise VerifierUnavailableError("signing keys are unavailable")
                    found = self._keys.get(kid)
                    if found is None:
                        raise InvalidTokenError("unknown signing key")
                    return found
                self._fetching = True
                self._attempted_at = now
                if not need_ttl:
                    self._kid_refetch_at = now  # key rotation: at most one unknown-kid refetch per interval
            keys: dict[str, _Key] | None = None
            try:
                keys = self._load()
            finally:
                with self._cond:
                    if keys:
                        self._keys, self._fetched_at = keys, now
                    self._fetching = False
                    self._cond.notify_all()
            fetched = True

    # --- tokens ----------------------------------------------------------------------------------------------------
    def verify(self, token: str) -> VerifiedIdentity:
        try:
            header = jwt.get_unverified_header(token)
        except Exception as err:  # noqa: BLE001 - malformed tokens of any kind are just invalid
            raise InvalidTokenError("malformed token") from err
        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in self.algorithms:
            raise InvalidTokenError("token algorithm not allowed")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise InvalidTokenError("token has no key id")
        key = self._key_for(kid)
        if key.alg is not None and key.alg != alg:
            raise InvalidTokenError("token algorithm does not match its key")
        if key.family != _KEY_FAMILY[alg[:2]] or (key.family == "EC" and key.curve != _EC_CURVE.get(alg)):
            raise InvalidTokenError("token algorithm does not match its key")
        try:
            claims = jwt.decode(
                token,
                key=key.key,
                algorithms=[alg],
                audience=self.audience,
                issuer=self.issuer,
                options={
                    "require": list(REQUIRED_CLAIMS),
                    # Time claims are checked below against the app clock (deterministic in tests).
                    "verify_exp": False,
                    "verify_nbf": False,
                    "verify_iat": False,
                },
            )
        except Exception as err:  # noqa: BLE001 - signature, audience, issuer, shape: all simply invalid
            raise InvalidTokenError("token rejected") from err
        self._check_times(claims)
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise InvalidTokenError("token has no subject")
        return VerifiedIdentity(
            user_id=oidc_user_id(self.issuer, subject),
            issuer=self.issuer,
            subject_hash=_subject_digest(self.issuer, subject),
        )

    def _check_times(self, claims: dict[str, Any]) -> None:
        now = self._clock().timestamp()
        leeway = self.leeway.total_seconds()
        exp, iat = _time_claim(claims, "exp"), _time_claim(claims, "iat")
        nbf = _time_claim(claims, "nbf") if "nbf" in claims else None
        if now >= exp + leeway:
            raise InvalidTokenError("token expired")
        if iat > now + leeway:
            raise InvalidTokenError("token issued in the future")
        if nbf is not None and nbf > now + leeway:
            raise InvalidTokenError("token not yet valid")
