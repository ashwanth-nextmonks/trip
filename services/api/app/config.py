"""Runtime configuration from environment variables. Secrets never leave the server.

Every setting is checked by `validate_settings` both when loading from the environment and again in `create_app`, so
a Settings object built in code cannot bypass the startup rules. Error messages name the setting and the rule, never
the value (a mistyped value may be a pasted secret)."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, fields
from pathlib import Path
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE_PATH = REPO_ROOT / "fixtures" / "vegas_2026.json"

DEV_ENVS = frozenset({"development", "test"})
AUTH_MODES = ("dev", "oidc")
DEV_AUTH_REFUSED = "AUTH_MODE=dev is only allowed when APP_ENV is development or test"
# The built-in mock AI provider is a test double: its suggestions must never be presented as a real assistant.
MOCK_AI_PROVIDER = "mock"
MOCK_AI_REFUSED = "AI_PROVIDER=mock is a test double and is only allowed when APP_ENV is development or test"
# Asymmetric JWS algorithms only: "none" and HMAC (HS*) would let anyone holding the public key mint tokens.
OIDC_ALLOWED_ALGORITHMS = frozenset({"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"})
OIDC_DEFAULT_ALGORITHMS = ("RS256", "ES256")
OIDC_MAX_LEEWAY_S = 300
AI_DEFAULT_USER_REQUESTS_PER_MINUTE = 6
AI_DEFAULT_TIMEOUT_S = 20.0
AI_MAX_TIMEOUT_S = 300.0


class Secret:
    """A secret string that never prints itself. `str()`, `repr()` and f-strings give "***"; use `.reveal()` only at
    the point where the value is handed to the code that needs it."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "***"

    __str__ = __repr__

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("Secret values are not picklable")


@dataclass(frozen=True)
class Settings:
    app_env: str
    database_url: str
    auth_mode: str
    # Registered provider id (app/ai/registry.py PROVIDERS) or "disabled". Env: AI_PROVIDER (EDIT_PROPOSER_AI is a
    # deprecated alias).
    ai_provider: str
    # Global token budget per UTC calendar month; None = no cap, 0 = AI turned off by budget.
    ai_monthly_token_cap: int | None = None
    ai_user_requests_per_minute: int = AI_DEFAULT_USER_REQUESTS_PER_MINUTE
    ai_timeout_s: float = AI_DEFAULT_TIMEOUT_S
    # Reserved for a future vendor adapter. The mock provider does not read it. Never logged or returned.
    ai_api_key: Secret | None = None
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    oidc_algorithms: tuple[str, ...] = OIDC_DEFAULT_ALGORITHMS
    oidc_leeway_s: int = 60

    @property
    def dev_auth_allowed(self) -> bool:
        return self.app_env in DEV_ENVS

    def __repr__(self) -> str:
        parts = []
        for f in fields(self):
            value = getattr(self, f.name)
            if f.name == "database_url":
                value = _redact_url(value)
            parts.append(f"{f.name}={value!r}")
        return f"Settings({', '.join(parts)})"

    __str__ = __repr__


def _redact_url(url: str) -> str:
    """Database URLs may carry a password; repr shows the URL without it."""
    try:
        from sqlalchemy.engine import make_url

        return make_url(url).render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001 - an unparseable URL is shown as a placeholder, never raw
        return "<unparsed database url>"


# --- environment parsing --------------------------------------------------------------------------------------------
def _env(name: str) -> str | None:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return None
    return raw.strip()


def _int_env(name: str, default: int | None, *, minimum: int, maximum: int | None = None) -> int | None:
    raw = _env(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = None
    if value is None or value < minimum or (maximum is not None and value > maximum):
        bound = f"between {minimum} and {maximum}" if maximum is not None else f">= {minimum}"
        raise RuntimeError(f"{name} must be a whole number {bound}")
    return value


def _float_env(name: str, default: float, *, maximum: float) -> float:
    raw = _env(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value <= 0 or value > maximum:
        raise RuntimeError(f"{name} must be a number of seconds greater than 0 and at most {maximum:g}")
    return value


def _algorithms_env() -> tuple[str, ...]:
    raw = _env("OIDC_ALGORITHMS")
    if raw is None:
        return OIDC_DEFAULT_ALGORITHMS
    return tuple(a.strip() for a in raw.split(",") if a.strip())


def _ai_provider_env(app_env: str) -> str:
    """AI_PROVIDER wins; the deprecated EDIT_PROPOSER_AI is used only when AI_PROVIDER is unset, and two different
    values refuse to start. Unset: the mock test double in development/test, AI off everywhere else."""
    current, legacy = _env("AI_PROVIDER"), _env("EDIT_PROPOSER_AI")
    if current is not None and legacy is not None and current != legacy:
        raise RuntimeError(
            "AI_PROVIDER and the deprecated EDIT_PROPOSER_AI are both set and disagree; set only AI_PROVIDER"
        )
    return current or legacy or (MOCK_AI_PROVIDER if app_env in DEV_ENVS else "disabled")


def load_settings() -> Settings:
    key = _env("AI_API_KEY")
    cap = _int_env("AI_MONTHLY_TOKEN_CAP", None, minimum=0)
    rpm = _int_env("AI_USER_REQUESTS_PER_MINUTE", AI_DEFAULT_USER_REQUESTS_PER_MINUTE, minimum=1)
    leeway = _int_env("OIDC_LEEWAY_S", 60, minimum=0, maximum=OIDC_MAX_LEEWAY_S)
    app_env = os.environ.get("APP_ENV", "production")
    settings = Settings(
        app_env=app_env,
        database_url=os.environ.get("DATABASE_URL", "sqlite:///./trip_dev.db"),
        auth_mode=os.environ.get("AUTH_MODE", "dev"),
        ai_provider=_ai_provider_env(app_env),
        ai_monthly_token_cap=cap,
        ai_user_requests_per_minute=rpm if rpm is not None else AI_DEFAULT_USER_REQUESTS_PER_MINUTE,
        ai_timeout_s=_float_env("AI_TIMEOUT_S", AI_DEFAULT_TIMEOUT_S, maximum=AI_MAX_TIMEOUT_S),
        ai_api_key=Secret(key) if key is not None else None,
        oidc_issuer=_env("OIDC_ISSUER"),
        oidc_audience=_env("OIDC_AUDIENCE"),
        oidc_jwks_url=_env("OIDC_JWKS_URL"),
        oidc_algorithms=_algorithms_env(),
        oidc_leeway_s=leeway if leeway is not None else 60,
    )
    validate_settings(settings)
    return settings


# --- validation -----------------------------------------------------------------------------------------------------
def _is_https_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and bool(parts.netloc)


def _is_http_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def validate_settings(settings: Settings) -> None:
    """Refuse to start on any unsafe or incomplete configuration (fail closed)."""
    if settings.auth_mode == "dev" and not settings.dev_auth_allowed:
        # Fail closed: dev auth trusts a request header and must never run outside development/test.
        raise RuntimeError(DEV_AUTH_REFUSED)
    if settings.auth_mode not in AUTH_MODES:
        raise RuntimeError("AUTH_MODE must be one of: " + ", ".join(AUTH_MODES))
    if settings.auth_mode == "oidc":
        _validate_oidc(settings)

    from .ai.registry import DISABLED, registered_names  # late import: the registry imports provider modules

    if settings.ai_provider == MOCK_AI_PROVIDER and settings.app_env not in DEV_ENVS:
        raise RuntimeError(MOCK_AI_REFUSED)
    if settings.ai_provider != DISABLED and settings.ai_provider not in registered_names():
        raise RuntimeError(
            "AI_PROVIDER is not a registered provider; registered: " + ", ".join([DISABLED, *registered_names()])
        )
    cap = settings.ai_monthly_token_cap
    if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap < 0):
        raise RuntimeError("AI_MONTHLY_TOKEN_CAP must be a whole number >= 0")
    rpm = settings.ai_user_requests_per_minute
    if isinstance(rpm, bool) or not isinstance(rpm, int) or rpm < 1:
        raise RuntimeError("AI_USER_REQUESTS_PER_MINUTE must be a whole number >= 1")
    timeout = settings.ai_timeout_s
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, int | float)
        or not math.isfinite(timeout)
        or not 0 < timeout <= AI_MAX_TIMEOUT_S
    ):
        raise RuntimeError(f"AI_TIMEOUT_S must be greater than 0 and at most {AI_MAX_TIMEOUT_S:g}")
    if settings.ai_api_key is not None and not isinstance(settings.ai_api_key, Secret):
        raise RuntimeError("ai_api_key must be wrapped in Secret")


def _validate_oidc(settings: Settings) -> None:
    missing = [
        name
        for name, value in (
            ("OIDC_ISSUER", settings.oidc_issuer),
            ("OIDC_AUDIENCE", settings.oidc_audience),
            ("OIDC_JWKS_URL", settings.oidc_jwks_url),
        )
        if not value
    ]
    if missing:
        raise RuntimeError("AUTH_MODE=oidc requires " + ", ".join(missing))
    assert settings.oidc_issuer is not None and settings.oidc_jwks_url is not None  # noqa: S101 - narrowed above
    url_ok = _is_http_url if settings.dev_auth_allowed else _is_https_url
    rule = "an http(s):// URL" if settings.dev_auth_allowed else "an https:// URL outside development/test"
    if not url_ok(settings.oidc_issuer):
        raise RuntimeError(f"OIDC_ISSUER must be {rule}")
    if not url_ok(settings.oidc_jwks_url):
        raise RuntimeError(f"OIDC_JWKS_URL must be {rule}")
    algorithms = settings.oidc_algorithms
    if not algorithms:
        raise RuntimeError("OIDC_ALGORITHMS must list at least one algorithm")
    for alg in algorithms:
        if alg.lower() == "none" or alg.upper().startswith("HS"):
            raise RuntimeError("OIDC_ALGORITHMS must not include 'none' or HMAC (HS*) algorithms")
        if alg not in OIDC_ALLOWED_ALGORITHMS:
            raise RuntimeError("OIDC_ALGORITHMS may only contain: " + ", ".join(sorted(OIDC_ALLOWED_ALGORITHMS)))
    leeway = settings.oidc_leeway_s
    if isinstance(leeway, bool) or not isinstance(leeway, int) or not 0 <= leeway <= OIDC_MAX_LEEWAY_S:
        raise RuntimeError(f"OIDC_LEEWAY_S must be a whole number between 0 and {OIDC_MAX_LEEWAY_S}")
