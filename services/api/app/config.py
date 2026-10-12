"""Runtime configuration from environment variables. Secrets never leave the server."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE_PATH = REPO_ROOT / "fixtures" / "vegas_2026.json"

DEV_ENVS = frozenset({"development", "test"})


@dataclass(frozen=True)
class Settings:
    app_env: str
    database_url: str
    auth_mode: str
    edit_proposer_ai: str  # "mock" | "disabled"; a real provider adapter is not wired in M1

    @property
    def dev_auth_allowed(self) -> bool:
        return self.app_env in DEV_ENVS


def load_settings() -> Settings:
    settings = Settings(
        app_env=os.environ.get("APP_ENV", "development"),
        database_url=os.environ.get("DATABASE_URL", "sqlite:///./trip_dev.db"),
        auth_mode=os.environ.get("AUTH_MODE", "dev"),
        edit_proposer_ai=os.environ.get("EDIT_PROPOSER_AI", "mock"),
    )
    if settings.auth_mode == "dev" and not settings.dev_auth_allowed:
        # Fail closed: dev auth trusts a request header and must never run outside development/test.
        raise RuntimeError("AUTH_MODE=dev is only allowed when APP_ENV is development or test")
    if settings.auth_mode != "dev":
        raise RuntimeError(f"AUTH_MODE={settings.auth_mode!r} is not implemented in M1")
    if settings.edit_proposer_ai not in {"mock", "disabled"}:
        raise RuntimeError("Only EDIT_PROPOSER_AI=mock|disabled is supported in M1")
    return settings
