"""AI usage caps, DB-backed: one per-user rate limit and one global monthly token budget.

- Rate: a user may start at most `ai_user_requests_per_minute` provider calls in any rolling 60 s (rows of any status
  count, including failed calls, so retrying an outage cannot hammer the provider).
- Budget: the sum of input+output tokens of all users' calls in the current UTC calendar month, where a call still in
  flight ("reserved") counts as 1 token, is compared with `ai_monthly_token_cap` *before* each call. A cap of 0 turns
  AI off. A single call may overshoot the cap by its own size; the next call is refused. None = no cap.
- Limits are checked then reserved in the request's transaction; two simultaneous requests can both pass the check
  (soft cap, at most one extra call per concurrent request). Good enough for cost control, not a billing ledger.
`now` always comes from the caller (app clock), so tests can freeze and advance time.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..models import AIUsage
from .provider import LLMProvider, LLMResponse

if TYPE_CHECKING:
    from ..config import Settings

RATE_WINDOW = timedelta(seconds=60)
DISABLED_MESSAGE = "AI assistant is turned off on this server. The rule-based editor still works."
BUDGET_EXHAUSTED_MESSAGE = (
    "The AI assistant has reached its usage limit for this month. The rule-based editor still works."
)
RATE_LIMITED_MESSAGE = (
    "Too many AI requests in a short time. Wait a moment and try again, or use the rule-based editor."
)

Reason = Literal["disabled", "budget_exhausted", "rate_limited"]


class AIUnavailable(Exception):  # noqa: N818 - name fixed by the WP-ARCH decision record
    def __init__(self, reason: Reason, retry_after_s: int | None = None) -> None:
        super().__init__(reason)
        self.reason: Reason = reason
        self.retry_after_s = retry_after_s


def _utc(dt: datetime) -> datetime:
    """Stored values are UTC; SQLite returns them naive."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def month_start(now: datetime) -> datetime:
    n = now.astimezone(UTC)
    return datetime(n.year, n.month, 1, tzinfo=UTC)


def tokens_used_this_month(db: Session, now: datetime) -> int:
    used = db.scalar(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (AIUsage.status == "reserved", 1),
                        else_=AIUsage.input_tokens + AIUsage.output_tokens,
                    )
                ),
                0,
            )
        ).where(AIUsage.created_at >= month_start(now))
    )
    return int(used or 0)


def budget_exhausted(db: Session, settings: Settings, now: datetime) -> bool:
    cap = settings.ai_monthly_token_cap
    if cap is None:
        return False
    return cap == 0 or tokens_used_this_month(db, now) >= cap


def check_and_reserve(
    db: Session, user_id: str, trip_id: str | None, provider: LLMProvider | None, settings: Settings, now: datetime
) -> AIUsage:
    """Refuse (AIUnavailable) or add a "reserved" usage row to the session. The caller settles it after the call."""
    if provider is None:
        raise AIUnavailable("disabled")
    if budget_exhausted(db, settings, now):
        raise AIUnavailable("budget_exhausted")
    window_start = now - RATE_WINDOW
    recent = db.scalars(
        select(AIUsage.created_at)
        .where(AIUsage.user_id == user_id, AIUsage.created_at > window_start)
        .order_by(AIUsage.created_at)
    ).all()
    if len(recent) >= settings.ai_user_requests_per_minute:
        # Wait until enough of the oldest calls leave the window for one more to fit.
        frees_at = _utc(recent[len(recent) - settings.ai_user_requests_per_minute]) + RATE_WINDOW
        raise AIUnavailable("rate_limited", max(1, math.ceil((frees_at - now).total_seconds())))
    row = AIUsage(
        user_id=user_id,
        trip_id=trip_id,
        provider_id=provider.provider_id,
        model_id=provider.model_id[:80],
        status="reserved",
        input_tokens=0,
        output_tokens=0,
        usage_source=None,
        created_at=now,
    )
    db.add(row)
    db.flush()
    return row


def settle(row: AIUsage, result: LLMResponse | BaseException, *, output_valid: bool = True) -> None:
    """Record the outcome. A response is "ok" (or "invalid" if its text was not usable edit-op JSON) with its token
    counts; an exception is "error" with whatever was reserved."""
    if isinstance(result, BaseException):
        row.status = "error"
        return
    row.status = "ok" if output_valid else "invalid"
    row.model_id = result.model_id[:80]
    row.input_tokens = max(0, int(result.usage.input_tokens))
    row.output_tokens = max(0, int(result.usage.output_tokens))
    row.usage_source = result.usage.source


def ai_status(db: Session, provider: LLMProvider | None, settings: Settings, now: datetime) -> dict[str, Any]:
    """Public, user-independent AI availability (no keys, URLs or per-user limits)."""
    if provider is None:
        return {"status": "disabled", "provider_id": None, "display_name": None, "message": DISABLED_MESSAGE}
    base = {"provider_id": provider.provider_id, "display_name": provider.display_name}
    if budget_exhausted(db, settings, now):
        return {"status": "budget_exhausted", **base, "message": BUDGET_EXHAUSTED_MESSAGE}
    return {"status": "available", **base, "message": None}
