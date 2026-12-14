"""AI edit proposer boundary. The model only emits JSON edit ops; it never approves or supplies facts.

Providers implement `app.ai.provider.LLMProvider` (see app/ai/registry.py). The deterministic `MockModelClient` is a
text-in/text-out `ModelClient`; `ModelClientProvider` adapts any such client to `LLMProvider` under the mock identity
(this is also how `create_app(model_client=...)` test doubles are wired). Whatever a model returns is untrusted and goes
through the same schema/op/validator pipeline.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

from ..ai.provider import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMUsage,
    ProviderUnavailableError,
    estimate_tokens,
)
from ..engine.content import Day, Itinerary, Stop
from . import rule_parser

__all__ = ["ProviderUnavailableError"]  # re-exported: callers and tests import it from here

PROMPT_VERSION = "edit-ops-prompt-1"
MAX_OPS = 50  # same cap as manual edits (api_v1.OpsRequest)
MAX_OUTPUT_TOKENS = 2000  # 50 ops of JSON fit comfortably
PURPOSE = "edit_proposal"
MOCK_PROVIDER_ID = "mock"
MOCK_DISPLAY_NAME = "the built-in test assistant (runs on our server; no third party)"
MOCK_OP_ORIGIN = "mock_ai"


class ModelClient(Protocol):
    """Legacy text-in/text-out client (the mock and test doubles). Wrapped by `ModelClientProvider`."""

    model_id: str

    def complete(self, prompt: str) -> str: ...


@dataclass(frozen=True)
class ProfileSummary:
    """Only passed to a model when the user granted the `share_profiles_with_ai` consent."""

    label: str
    is_pet: bool
    mobility_needs: tuple[str, ...]
    pace: str


def build_prompt(it: Itinerary, request: str, profiles: list[ProfileSummary] | None) -> str:
    stops = [
        {"day": d.day_index, "date": d.date.isoformat(), "stop_key": s.stop_key, "place": s.place_name}
        for d in it.days
        for s in d.stops
    ]
    payload: dict[str, Any] = {
        "instructions": (
            'Return ONLY a JSON object {"ops": [...]} using ops add_stop, remove_stop, move_stop, '
            "reorder_day. Do not include times, durations, travel times, opening hours, "
            "coordinates, safety or permit claims. Hard bookings are not editable. If the request is "
            'unclear return {"ops": [], "clarification": "..."}.'
        ),
        "days": [{"day": d.day_index, "date": d.date.isoformat()} for d in it.days],
        "itinerary_stops": stops,
        "user_request": request,
    }
    if profiles is not None:
        payload["travelers"] = [p.__dict__ for p in profiles]
    return json.dumps(payload, ensure_ascii=False)


class MockModelClient:
    """Deterministic stand-in for an LLM: maps conversational phrasing onto rule-parser commands."""

    model_id = "mock-llm-1"

    _REWRITES = [
        (
            re.compile(
                r"^(?:let'?s|can we|could we|please|i'?d (?:rather|like to))\s+(?:not\s+(?:do|go to|visit)|skip)\s+",
                re.I,
            ),
            "skip ",
        ),
        (re.compile(r"^(?:let'?s|can we|could we|please)\s+", re.I), ""),
        (re.compile(r"^(?:we don'?t need|forget(?: about)?)\s+", re.I), "skip "),
    ]

    def complete(self, prompt: str) -> str:
        data = json.loads(prompt)
        request: str = data["user_request"]
        it_like = _itinerary_from_prompt(data["days"], data["itinerary_stops"])
        commands = []
        for part in re.split(r"[;\n]+|\band then\b", request):
            text = part.strip().rstrip(".!?")
            for pattern, repl in self._REWRITES:
                text = pattern.sub(repl, text, count=1)
            if text:
                commands.append(text)
        result = rule_parser.parse(it_like, "; ".join(commands))
        if result.status != "parsed":
            return json.dumps({"ops": [], "clarification": " ".join(result.messages)})
        return json.dumps({"ops": result.ops})


def _itinerary_from_prompt(day_rows: list[dict[str, Any]], stops: list[dict[str, Any]]) -> Itinerary:
    """The mock model sees only the prompt, like a real model would."""
    days = {r["date"]: Day(date=r["date"], day_index=r["day"]) for r in day_rows}
    for s in stops:
        days[s["date"]].stops.append(Stop(stop_key=s["stop_key"], place_name=s["place"], added_by="import"))
    ordered = sorted(days.values(), key=lambda d: d.date)
    if not ordered:
        raise ValueError("empty itinerary")
    return Itinerary(start_date=ordered[0].date, end_date=ordered[-1].date, days=ordered)


class ModelClientProvider:
    """`LLMProvider` around a `ModelClient`. It always carries the mock identity (provider id, consent display name,
    op origin): a text client is a stand-in for the built-in mock, never a third party. Usage is estimated."""

    provider_id = MOCK_PROVIDER_ID
    display_name = MOCK_DISPLAY_NAME
    op_origin = MOCK_OP_ORIGIN

    def __init__(self, client: ModelClient) -> None:
        self.client = client

    @property
    def model_id(self) -> str:  # read through so a test double's model_id is what gets recorded
        return str(self.client.model_id)

    def complete(self, req: LLMRequest) -> LLMResponse:
        text = self.client.complete(req.prompt)
        if not isinstance(text, str):
            raise ProviderUnavailableError("model client returned a non-text reply")
        return LLMResponse(
            text=text,
            model_id=self.model_id,
            usage=LLMUsage(estimate_tokens(req.prompt), estimate_tokens(text), "estimated"),
        )


def as_provider(client: LLMProvider | ModelClient) -> LLMProvider:
    """Accept a full `LLMProvider` as is; wrap a legacy text client in `ModelClientProvider`."""
    if hasattr(client, "provider_id") and hasattr(client, "op_origin"):
        return client  # type: ignore[return-value]
    return ModelClientProvider(client)  # a ModelClient: no provider identity of its own


def build_request(
    it: Itinerary,
    request: str,
    profiles: list[ProfileSummary] | None,
    *,
    timeout_s: float,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
) -> LLMRequest:
    return LLMRequest(
        prompt=build_prompt(it, request, profiles),
        max_output_tokens=max_output_tokens,
        timeout_s=timeout_s,
        purpose=PURPOSE,
    )


MAX_REPORTED_TOKENS = 10_000_000  # per field per call; larger reported counts are clamped (cost control, not billing)
USAGE_SOURCES = frozenset({"reported", "estimated"})


def _token_count(value: object) -> int:
    """A finite, non-negative int (clamped to MAX_REPORTED_TOKENS); anything else is a malformed response."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProviderUnavailableError("provider returned malformed usage")
    return min(max(0, value), MAX_REPORTED_TOKENS)


def checked_response(response: object) -> LLMResponse:
    """The provider's reply, fully validated, with token counts clamped; `ProviderUnavailableError` if any part is
    malformed (text not a str, model_id not a 1-80 character str, usage not an LLMUsage of int counts, unknown usage
    source). A malformed reply is an outage of the adapter, never 'invalid output' and never a 500."""
    if not isinstance(response, LLMResponse) or not isinstance(response.text, str):
        raise ProviderUnavailableError("provider returned a malformed response")
    model_id = response.model_id
    if not isinstance(model_id, str) or not 0 < len(model_id) <= 80:
        raise ProviderUnavailableError("provider returned a malformed model id")
    usage = response.usage
    if not isinstance(usage, LLMUsage) or not isinstance(usage.source, str) or usage.source not in USAGE_SOURCES:
        raise ProviderUnavailableError("provider returned malformed usage")
    clamped = LLMUsage(_token_count(usage.input_tokens), _token_count(usage.output_tokens), usage.source)
    return LLMResponse(text=response.text, model_id=model_id, usage=clamped)


def call_model(provider: LLMProvider, req: LLMRequest) -> LLMResponse:
    """Any failure inside the provider is an outage (`ProviderUnavailableError` or a typed subclass), never 'invalid
    output'; the typed subclasses are passed through unchanged. Other exceptions are wrapped with their type name only:
    a provider's message can carry keys, URLs or request details and must not travel further. The reply itself is
    validated by `checked_response`."""
    try:
        response = provider.complete(req)
    except ProviderUnavailableError:
        raise
    except Exception as err:  # noqa: BLE001 - any provider failure is an outage, never 'invalid output'
        raise ProviderUnavailableError(f"provider raised {type(err).__name__}") from err
    return checked_response(response)


@dataclass
class AIProposal:
    raw_output: str
    ops: list[dict[str, Any]]
    clarification: str | None


def parse_output(raw: str) -> AIProposal:
    """Validate the model's reply shape. Raises ValueError for anything but {"ops": [...], "clarification"?}."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as err:
        raise ValueError("model output is not JSON") from err
    if not isinstance(data, dict) or set(data) - {"ops", "clarification"} or not isinstance(data.get("ops"), list):
        raise ValueError("model output must be an object with only 'ops' and optional 'clarification'")
    if len(data["ops"]) > MAX_OPS:
        raise ValueError(f"model output exceeds {MAX_OPS} ops")
    clarification = data.get("clarification")
    return AIProposal(
        raw_output=raw, ops=data["ops"], clarification=str(clarification) if clarification is not None else None
    )


def propose(
    client: LLMProvider | ModelClient,
    it: Itinerary,
    request: str,
    profiles: list[ProfileSummary] | None,
    *,
    timeout_s: float = 20.0,
) -> AIProposal:
    """Prompt -> provider -> validated reply shape (kept for callers that do not record usage)."""
    response = call_model(as_provider(client), build_request(it, request, profiles, timeout_s=timeout_s))
    return parse_output(response.text)
