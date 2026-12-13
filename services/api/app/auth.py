"""Authentication seam. `AUTH_MODE=dev` trusts an `X-Dev-User` header (development/test only); `AUTH_MODE=oidc`
verifies `Authorization: Bearer <JWT>` access tokens from an OpenID Connect issuer, locally, with PyJWT.

The sign-in provider is chosen later, so no JWKS fetcher is wired: `create_app` builds the verifier with
`unwired_jwks_fetcher`, which fails closed (503 AUTH_UNAVAILABLE), until a fetcher is injected. PyJWT's own
`PyJWKClient` is deliberately not used because it performs HTTP itself.

User ids for OIDC identities are "oidc_" + base64url(sha256(issuer + "\\n" + sub)) without padding (48 characters).
The raw `sub` is never stored; the "oidc_" prefix is refused in dev mode so the two namespaces cannot collide."""

from __future__ import annotations

import base64
import hashlib
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

import jwt

from . import clock as app_clock

OIDC_USER_PREFIX = "oidc_"
JWKS_CACHE_TTL = timedelta(seconds=600)
JWKS_REFETCH_MIN_INTERVAL = timedelta(seconds=60)
REQUIRED_CLAIMS = ("exp", "iat", "iss", "aud", "sub")
_KEY_FAMILY = {"RS": "RSA", "PS": "RSA", "ES": "EC"}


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
    value = claims.get(name)
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise InvalidTokenError("token time claims are malformed")
    return float(value)


class OIDCTokenVerifier:
    """Verifies signed OIDC access/ID tokens against a JWKS supplied by an injected `fetch_jwks()`.

    Order: the unverified header is read first and the token refused unless `alg` is on the asymmetric allow-list and
    a `kid` is present; only then is a key looked up. Claims exp, iat, iss, aud and sub are required; nbf is honoured;
    time checks use the injected clock with `leeway_s`. Keys are cached for 600 s; an unknown kid triggers at most one
    refetch per 60 s. If a fetch fails with keys cached, the cached keys keep working; with nothing cached every
    request gets VerifierUnavailableError."""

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
        self._keys: dict[str, tuple[Any, str | None, str | None]] = {}  # kid -> (public key, jwk alg, jwk kty)
        self._fetched_at: datetime | None = None  # last successful fetch
        self._attempted_at: datetime | None = None  # last fetch attempt, successful or not
        self._kid_refetch_at: datetime | None = None  # last refetch caused by an unknown kid
        self._lock = threading.Lock()

    # --- keys ------------------------------------------------------------------------------------------------------
    def _refresh(self, now: datetime) -> bool:
        """One fetch attempt. True if keys were replaced; False on failure (cache left as it was)."""
        self._attempted_at = now
        try:
            raw = self._fetch_jwks()
            jwks = jwt.PyJWKSet.from_dict(raw)
            declared = {k.get("kid"): k for k in raw.get("keys", []) if isinstance(k, dict)}
        except Exception:  # noqa: BLE001 - any fetch/parse failure is "keys unavailable", never a crash
            return False
        keys: dict[str, tuple[Any, str | None, str | None]] = {}
        for jwk in jwks:
            kid = jwk.key_id
            if not kid or jwk.public_key_use not in (None, "sig"):
                continue
            raw_key = declared.get(kid, {})
            keys[kid] = (jwk.key, raw_key.get("alg"), raw_key.get("kty"))
        if not keys:
            return False
        self._keys, self._fetched_at = keys, now
        return True

    def _key_for(self, kid: str) -> tuple[Any, str | None, str | None]:
        with self._lock:
            now = self._clock()
            can_attempt = self._attempted_at is None or now - self._attempted_at >= JWKS_REFETCH_MIN_INTERVAL
            stale = self._fetched_at is None or now - self._fetched_at >= JWKS_CACHE_TTL
            just_fetched = stale and can_attempt and self._refresh(now)
            if not self._keys:
                raise VerifierUnavailableError("signing keys are unavailable")
            kid_refetch_ok = self._kid_refetch_at is None or now - self._kid_refetch_at >= JWKS_REFETCH_MIN_INTERVAL
            if kid not in self._keys and kid_refetch_ok and not just_fetched:
                self._kid_refetch_at = now  # key rotation: at most one unknown-kid refetch per interval
                self._refresh(now)
            found = self._keys.get(kid)
        if found is None:
            raise InvalidTokenError("unknown signing key")
        return found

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
        key, jwk_alg, jwk_kty = self._key_for(kid)
        if jwk_alg is not None and jwk_alg != alg:
            raise InvalidTokenError("token algorithm does not match its key")
        if jwk_kty is not None and jwk_kty != _KEY_FAMILY[alg[:2]]:
            raise InvalidTokenError("token algorithm does not match its key")
        try:
            claims = jwt.decode(
                token,
                key=key,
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
        exp, iat, nbf = _time_claim(claims, "exp"), _time_claim(claims, "iat"), claims.get("nbf")
        if now >= exp + leeway:
            raise InvalidTokenError("token expired")
        if iat > now + leeway:
            raise InvalidTokenError("token issued in the future")
        if nbf is not None and _time_claim(claims, "nbf") > now + leeway:
            raise InvalidTokenError("token not yet valid")
