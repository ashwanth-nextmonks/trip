"""AI Trip Companion API: persisted trips, versions, validation gate, proposals. Dev auth or OIDC (fail-closed)."""

from __future__ import annotations

import copy
import json
from datetime import date
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import DataError

from . import api_v1, clock
from .ai.provider import LLMProvider
from .ai.registry import DISABLED, build_provider, check_provider
from .auth import OIDCTokenVerifier, TokenVerifier, unwired_jwks_fetcher
from .config import (
    DEV_ENVS,
    FIXTURE_PATH,
    MOCK_AI_PROVIDER,
    MOCK_AI_REFUSED,
    Settings,
    load_settings,
    validate_settings,
)
from .db import Database
from .live_intel.contracts import NullRoutingProvider, RoutingProvider
from .middleware import RejectNulMiddleware
from .places import api as places_api
from .places import curation_api
from .proposers.ai import ModelClient, as_provider

SOURCE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def create_app(
    settings: Settings | None = None,
    *,
    routing: RoutingProvider | None = None,
    model_client: LLMProvider | ModelClient | None = None,
    database: Database | None = None,
    token_verifier: TokenVerifier | None = None,
) -> FastAPI:
    """`model_client` injects the AI provider; otherwise `AI_PROVIDER` picks one from the registry.

    An injected `LLMProvider` is checked like a registered one. A legacy text-in/text-out `ModelClient` (wrapped under
    the mock identity) is a test double only: it is refused unless APP_ENV is development/test, and refused when
    AI_PROVIDER=disabled (injecting it would silently turn AI back on). Real vendor adapters must implement
    `LLMProvider` directly and be registered in app/ai/registry.py.

    `token_verifier` injects the OIDC verifier; otherwise AUTH_MODE=oidc gets one whose JWKS fetcher is not wired
    yet, so every request fails closed (503)."""
    settings = settings or load_settings()
    clock.check_fake_now_allowed(settings.app_env)
    validate_settings(settings)
    if model_client is not None and not isinstance(model_client, LLMProvider):
        if settings.app_env not in DEV_ENVS:
            raise RuntimeError("a text-only model client can only be injected in development/test")
    if model_client is not None and settings.ai_provider == DISABLED:
        raise RuntimeError("AI_PROVIDER=disabled: refusing an injected model client")
    if (
        model_client is not None
        and as_provider(model_client).provider_id == MOCK_AI_PROVIDER
        and settings.app_env not in DEV_ENVS
    ):
        # Same rule as AI_PROVIDER=mock (config.validate_settings): the test double never runs outside dev/test.
        raise RuntimeError(MOCK_AI_REFUSED)
    app = FastAPI(
        title="AI Trip Companion API",
        version="0.2.0",
        docs_url="/docs" if settings.dev_auth_allowed else None,
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.db = database or Database(settings.database_url)
    app.state.routing = routing or NullRoutingProvider()
    # Single source of truth for the AI provider (None = disabled); read per request via api_v1.ai_provider().
    app.state.model_client = model_client if model_client is not None else build_provider(settings)
    if app.state.model_client is not None:
        check_provider(as_provider(app.state.model_client))  # refuse an op origin the engine does not know
    if token_verifier is None and settings.auth_mode == "oidc":
        assert settings.oidc_issuer and settings.oidc_audience  # noqa: S101 - validate_settings guarantees them
        token_verifier = OIDCTokenVerifier(
            issuer=settings.oidc_issuer,
            audience=settings.oidc_audience,
            algorithms=settings.oidc_algorithms,
            leeway_s=settings.oidc_leeway_s,
            # Deliberate: no network fetcher until a sign-in provider is chosen (fails closed with 503).
            fetch_jwks=unwired_jwks_fetcher,
        )
    app.state.token_verifier = token_verifier

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{k: v for k, v in e.items() if k not in ("input", "ctx", "url")} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(DataError)
    async def _data_error(_request: Request, _exc: DataError) -> JSONResponse:
        # Backstop: input the database cannot store (e.g. invalid bytes) is a client error, not a 500.
        return JSONResponse({"detail": {"code": "INVALID_INPUT", "message": "Input could not be stored"}}, 422)

    app.add_middleware(RejectNulMiddleware)
    _legacy_routes(app)  # before /v1/trips/{trip_id} so /v1/trips/pilot is not shadowed
    app.include_router(api_v1.router)
    app.include_router(places_api.router)
    app.include_router(curation_api.router)

    @app.get("/health")
    def health() -> dict[str, Any]:
        client = app.state.model_client
        provider = as_provider(client) if client is not None else None
        return {
            "status": "ok",
            "mode": "fixture_only",
            "live_services": False,
            "auth": "dev_stub" if settings.auth_mode == "dev" else "oidc",
            "routing_provider": app.state.routing.name,
            "ai_provider": provider.provider_id if provider else "disabled",
            "ai_proposer": provider.model_id if provider else "disabled",
        }

    return app


# --- legacy fixture-only pilot endpoints (kept until the mobile app has migrated) -------------------
class ProposalRequest(BaseModel):
    date: date
    instruction: str = Field(min_length=3, max_length=1000)
    proposed_places: list[str] = Field(min_length=1, max_length=30)


class ApprovalRequest(BaseModel):
    approved: bool


def _legacy_routes(app: FastAPI) -> None:
    proposals: dict[str, dict[str, Any]] = {}  # demo-only, reset on process restart

    @app.get("/v1/trips/pilot", deprecated=True)
    def pilot() -> dict[str, Any]:
        return copy.deepcopy(SOURCE)

    @app.get("/v1/trips/pilot/validation", deprecated=True)
    def validate() -> dict[str, Any]:
        issues = []
        for day in SOURCE["days"]:
            actual = date.fromisoformat(day["date"]).strftime("%A")
            if day["screenshot_weekday"] != actual:
                issues.append(
                    {
                        "code": "WEEKDAY_MISMATCH",
                        "date": day["date"],
                        "provided": day["screenshot_weekday"],
                        "actual": actual,
                        "severity": "warning",
                    }
                )
        return {
            "issues": issues,
            "routing_status": "unknown",
            "trail_access_status": "unknown",
            "bookings_verified": False,
        }

    @app.post("/v1/trips/pilot/replan/preview", deprecated=True)
    def preview(request: ProposalRequest) -> dict[str, Any]:
        day = next((d for d in SOURCE["days"] if d["date"] == request.date.isoformat()), None)
        if day is None:
            raise HTTPException(404, "Trip day not found")
        proposal_id = str(uuid4())
        proposal = {
            "proposal_id": proposal_id,
            "date": request.date.isoformat(),
            "instruction": request.instruction,
            "before": list(day["places"]),
            "after": request.proposed_places,
            "removed": [p for p in day["places"] if p not in request.proposed_places],
            "added": [p for p in request.proposed_places if p not in day["places"]],
            "protected_events": day.get("fixed", []),
            "feasibility": "unverified",
            "requires_user_approval": True,
            "status": "draft",
        }
        proposals[proposal_id] = proposal
        return proposal

    @app.post("/v1/trips/pilot/replan/{proposal_id}/decision", deprecated=True)
    def decide(proposal_id: str, request: ApprovalRequest) -> dict[str, Any]:
        proposal = proposals.get(proposal_id)
        if not proposal:
            raise HTTPException(404, "Proposal not found")
        if proposal["status"] != "draft":
            raise HTTPException(409, "Already decided")
        if request.approved:
            raise HTTPException(409, "Cannot commit: routing and safety feasibility are unverified")
        proposal["status"] = "rejected"
        return {"proposal_id": proposal_id, "status": "rejected"}

    @app.get("/v1/emergency/us")
    def emergency_info() -> dict[str, Any]:
        return {
            "emergency_number": "911",
            "call_action": "native_dialer_user_initiated",
            "automatic_dispatch": False,
            "text_to_911": "availability_unknown",
            "last_known_location": None,
            "location_status": "not_collected",
            "message": "Call 911 when possible. Text-to-911 is not available everywhere. No message has been sent.",
        }


app = create_app()
