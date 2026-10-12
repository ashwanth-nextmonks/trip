"""AI edit proposer boundary. The model only emits JSON edit ops; it never approves or supplies facts.

M1 ships a deterministic `MockModelClient`. A real provider client must implement `ModelClient`,
run server-side only, and read its key from the server environment; none is wired in M1.
Whatever a model returns is untrusted and goes through the same schema/op/validator pipeline.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

from ..engine.content import Day, Itinerary, Stop
from . import rule_parser

PROMPT_VERSION = "edit-ops-prompt-1"
MAX_OPS = 50  # same cap as manual edits (api_v1.OpsRequest)


class ProviderUnavailableError(RuntimeError):
    """The model provider failed; distinct from a provider that answered with invalid output."""


class ModelClient(Protocol):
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


@dataclass
class AIProposal:
    raw_output: str
    ops: list[dict[str, Any]]
    clarification: str | None


def propose(client: ModelClient, it: Itinerary, request: str, profiles: list[ProfileSummary] | None) -> AIProposal:
    try:
        raw = client.complete(build_prompt(it, request, profiles))
    except Exception as err:  # noqa: BLE001 - any provider failure is an outage, never 'invalid output'
        raise ProviderUnavailableError(str(err)) from err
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
