"""The contract every AI provider adapter implements. Adapters run server-side only and read keys from Settings.

A provider is untrusted: whatever it returns goes through the same JSON/op/validator pipeline as before, and it can
never approve, publish or supply facts. Provider failures are typed so callers can map them to 503s; output that is
not valid edit-op JSON stays a `ValueError` (stored as an "invalid" proposal)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

UsageSource = Literal["reported", "estimated"]


class ProviderUnavailableError(RuntimeError):
    """The model provider failed; distinct from a provider that answered with invalid output."""


class LLMTimeoutError(ProviderUnavailableError):
    """The provider did not answer within `LLMRequest.timeout_s`."""


class LLMAuthError(ProviderUnavailableError):
    """The server's provider credentials were refused (an operator problem, never the user's)."""


class LLMRateLimitedError(ProviderUnavailableError):
    """The upstream provider throttled us (distinct from our own per-user limit in budget.py)."""


class LLMUnavailableError(ProviderUnavailableError):
    """Any other provider outage."""


@dataclass(frozen=True)
class LLMRequest:
    prompt: str
    max_output_tokens: int
    timeout_s: float
    purpose: str  # e.g. "edit_proposal"; lets usage be broken down later without storing text


@dataclass(frozen=True)
class LLMUsage:
    input_tokens: int
    output_tokens: int
    source: UsageSource  # "reported" by the provider, or "estimated" by us when it reports nothing


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model_id: str
    usage: LLMUsage


@runtime_checkable
class LLMProvider(Protocol):
    @property
    def provider_id(self) -> str:
        """Registry key and consent identity; a different id makes every user re-consent."""

    @property
    def display_name(self) -> str:
        """Shown verbatim in the consent text, so it must name who processes the data."""

    @property
    def model_id(self) -> str: ...

    @property
    def op_origin(self) -> str:
        """Edit-op origin the engine knows (app/engine/ops.py ALLOWED_OPS); "mock_ai" today."""

    def complete(self, req: LLMRequest) -> LLMResponse: ...


def estimate_tokens(text: str) -> int:
    """Rough token estimate (about four characters per token) used when a provider reports no usage."""
    return math.ceil(len(text) / 4)
