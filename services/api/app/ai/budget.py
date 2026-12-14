"""AI usage caps, DB-backed: one per-user rate limit and one global monthly token budget.

- Rate: a user may start at most `ai_user_requests_per_minute` provider calls in any rolling 60 s (rows of any status
  count, including failed calls, so retrying an outage cannot hammer the provider).
- Budget: the sum of input+output tokens of all users' calls in the current UTC calendar month, where a call still in
  flight ("reserved") counts at its maximum (prompt UTF-8 bytes + max_output_tokens, recorded at reservation), is
  compared with `ai_monthly_token_cap` *before* each call. A cap of 0 turns AI off. A single call may overshoot the
  cap by its own size; the next call is refused, also while the first is still in flight. None = no cap. Units are
  tokens as reported by the provider (or estimated when it reports none), never billed cost.

What is guaranteed (see `reserve` / `settle`):
- The check and the "reserved" row are one short transaction on their own session, committed *before* the provider is
  called. A crash mid-call therefore leaves a committed "reserved" row that keeps counting (at its maximum, and one
  call for the rate limit); retention marks reservations older than an hour as "error" and they keep that count, since
  the outcome is unknown (app/retention.py). A call that failed settles as "error" with 0 tokens.
- Concurrent reservations are serialized, so two requests cannot both pass the same check: on PostgreSQL with
  `pg_advisory_xact_lock` on a key derived from the user id (plus one global key while a monthly cap is set, taken
  first), on SQLite with `BEGIN IMMEDIATE` (the database write lock). If the SQLite connection is already inside a
  transaction (only possible with a shared in-memory connection) the reservation falls back to SQLite's ordinary write
  lock, which is taken at the insert, i.e. after the check.
- The outcome is settled in its own committed transaction right after the call, before anything else can fail.
- The budget is still a cost-control soft cap, not a billing ledger: one call may overshoot by its own size (concurrent
  calls cannot multiply that: each in-flight call already counts at its maximum), and the token counts are whatever
  the provider reported (clamped) or our estimate.
`now` always comes from the caller (app clock), so tests can freeze and advance time.
"""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import and_, case, func, select, text
from sqlalchemy.orm import Session

from ..models import AIUsage
from .provider import LLMProvider, LLMRequest, LLMResponse

if TYPE_CHECKING:
    from ..config import Settings
    from ..db import Database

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
    # A reservation holds the call's maximum in its token columns; it counts at least 1, so it always counts.
    tokens = AIUsage.input_tokens + AIUsage.output_tokens
    used = db.scalar(
        select(
            func.coalesce(
                func.sum(case((and_(AIUsage.status == "reserved", tokens < 1), 1), else_=tokens)),
                0,
            )
        ).where(AIUsage.created_at >= month_start(now))
    )
    return int(used or 0)


def call_maximum(req: LLMRequest) -> tuple[int, int]:
    """(input, output) tokens a call may use at most: the prompt's UTF-8 byte count (an upper bound for byte-level
    tokenizers; the ~4 characters per token estimate can undercount dense JSON or non-Latin text) and the request's
    output limit."""
    return len(req.prompt.encode("utf-8")), max(1, int(req.max_output_tokens))


def budget_exhausted(db: Session, settings: Settings, now: datetime) -> bool:
    cap = settings.ai_monthly_token_cap
    if cap is None:
        return False
    return cap == 0 or tokens_used_this_month(db, now) >= cap


def check_and_reserve(
    db: Session,
    user_id: str,
    trip_id: str | None,
    provider: LLMProvider | None,
    settings: Settings,
    now: datetime,
    maximum: tuple[int, int] = (0, 1),
) -> AIUsage:
    """Refuse (AIUnavailable) or add a "reserved" usage row to `db` (flushed, not committed). `reserve` wraps this in
    its own locked, committed transaction; use that from request handlers."""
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
        input_tokens=max(0, maximum[0]),
        output_tokens=max(1, maximum[1]),
        usage_source="estimated",
        created_at=now,
    )
    db.add(row)
    db.flush()
    return row


def _lock_key(name: str) -> int:
    """Signed 64-bit advisory-lock key for a name (stable across processes)."""
    return int.from_bytes(hashlib.sha256(f"trip-api:ai_usage:{name}".encode()).digest()[:8], "big", signed=True)


def _serialize_reservations(db: Session, user_id: str, settings: Settings) -> None:
    """Take the locks that make check+insert atomic with respect to other reservations (see module docstring)."""
    conn = db.connection()
    dialect = conn.dialect.name
    if dialect == "postgresql":
        if settings.ai_monthly_token_cap is not None:  # global key first, always in the same order: no deadlock
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _lock_key("monthly")})
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _lock_key(f"user:{user_id}")})
    elif dialect == "sqlite":
        raw = conn.connection.dbapi_connection
        if raw is not None and not getattr(raw, "in_transaction", True):
            conn.exec_driver_sql("BEGIN IMMEDIATE")


def reserve(
    database: Database,
    user_id: str,
    trip_id: str | None,
    provider: LLMProvider | None,
    settings: Settings,
    now: datetime,
    maximum: tuple[int, int] = (0, 1),
) -> str:
    """Check the caps and commit a "reserved" usage row holding the call's `maximum` (call_maximum) in one short
    transaction on a session of its own; returns the row id. Raises AIUnavailable (nothing reserved). Call with no
    write transaction open on the request's session."""
    if provider is None:
        raise AIUnavailable("disabled")
    with database.sessionmaker() as db:
        _serialize_reservations(db, user_id, settings)
        row = check_and_reserve(db, user_id, trip_id, provider, settings, now, maximum)
        row_id = row.id
        db.commit()
    return row_id


def record_outcome(row: AIUsage, result: LLMResponse | BaseException, *, output_valid: bool = True) -> None:
    """A response is "ok" (or "invalid" if its text was not usable edit-op JSON) with its token counts; an exception
    is "error" with 0 tokens (the reserved maximum is released; it still counts for the rate limit)."""
    if isinstance(result, BaseException):
        row.status = "error"
        row.input_tokens = 0
        row.output_tokens = 0
        row.usage_source = None
        return
    row.status = "ok" if output_valid else "invalid"
    row.model_id = result.model_id[:80]
    row.input_tokens = max(0, int(result.usage.input_tokens))
    row.output_tokens = max(0, int(result.usage.output_tokens))
    row.usage_source = result.usage.source


def settle(database: Database, row_id: str, result: LLMResponse | BaseException, *, output_valid: bool = True) -> None:
    """Record the outcome of a reserved call in its own committed transaction."""
    with database.sessionmaker() as db:
        row = db.get(AIUsage, row_id)
        if row is None:  # removed meanwhile (retention); nothing left to record
            return
        record_outcome(row, result, output_valid=output_valid)
        db.commit()


def ai_status(db: Session, provider: LLMProvider | None, settings: Settings, now: datetime) -> dict[str, Any]:
    """Public, user-independent AI availability (no keys, URLs or per-user limits)."""
    if provider is None:
        return {"status": "disabled", "provider_id": None, "display_name": None, "message": DISABLED_MESSAGE}
    base = {"provider_id": provider.provider_id, "display_name": provider.display_name}
    if budget_exhausted(db, settings, now):
        return {"status": "budget_exhausted", **base, "message": BUDGET_EXHAUSTED_MESSAGE}
    return {"status": "available", **base, "message": None}
