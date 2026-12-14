"""AI provider registry. `AI_PROVIDER` selects an entry; "disabled" turns AI proposals off (rule parser still works).

Adding a vendor later is deliberately small:
1. one adapter module (e.g. app/ai/<vendor>.py) implementing `LLMProvider`: server-side only, key read from
   `Settings.ai_api_key.reveal()`, honouring `LLMRequest.timeout_s` and `max_output_tokens`, reporting usage
   (source "reported") and mapping failures to the typed errors in provider.py;
2. one line in `PROVIDERS` below;
3. a consent `display_name` that names who processes the data (it is shown verbatim in the consent text, and a new
   `provider_id` makes every user re-consent).
Its `op_origin` must be an origin the engine already accepts (see `ENGINE_AI_ORIGINS`); a new origin is an engine
change with its own allow-list, not a registry change. Startup refuses anything else.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..engine.ops import ALLOWED_OPS
from .provider import LLMProvider

if TYPE_CHECKING:
    from ..config import Settings

DISABLED = "disabled"
# Origins the engine accepts for model-produced ops (everything that is not a human or the rule parser).
ENGINE_AI_ORIGINS = frozenset(ALLOWED_OPS) - {"manual", "rule_parser"}
_PROVIDER_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")  # fits ai_consents.provider_id / ai_usage.provider_id

ProviderFactory = Callable[["Settings"], LLMProvider]


def _mock(_settings: Settings) -> LLMProvider:
    from ..proposers.ai import MockModelClient, ModelClientProvider

    return ModelClientProvider(MockModelClient())


PROVIDERS: dict[str, ProviderFactory] = {
    "mock": _mock,
}


def registered_names() -> list[str]:
    return sorted(PROVIDERS)


def check_provider(provider: LLMProvider) -> None:
    """Refuse a provider the engine or the consent/usage tables cannot represent."""
    if provider.op_origin not in ENGINE_AI_ORIGINS:
        raise RuntimeError(
            "AI provider op_origin is not an origin the edit engine accepts; allowed: "
            + ", ".join(sorted(ENGINE_AI_ORIGINS))
        )
    if not isinstance(provider.provider_id, str) or not _PROVIDER_ID.fullmatch(provider.provider_id):
        raise RuntimeError("AI provider_id must be 1-40 characters of a-z 0-9 _ -")
    if provider.provider_id == DISABLED:
        raise RuntimeError("AI provider_id 'disabled' is reserved")
    if not isinstance(provider.display_name, str) or not provider.display_name.strip():
        raise RuntimeError("AI provider needs a display_name for the consent text")
    if not isinstance(provider.model_id, str) or not 0 < len(provider.model_id) <= 80:
        raise RuntimeError("AI provider model_id must be 1-80 characters")


def build_provider(settings: Settings) -> LLMProvider | None:
    """The configured provider, or None when AI is disabled. Unknown names are refused (startup also checks)."""
    if settings.ai_provider == DISABLED:
        return None
    factory = PROVIDERS.get(settings.ai_provider)
    if factory is None:
        raise RuntimeError(
            "AI_PROVIDER is not a registered provider; registered: " + ", ".join([DISABLED, *registered_names()])
        )
    provider = factory(settings)
    check_provider(provider)
    return provider
