"""The single source of "now" for the API. Every app read of the current time goes through `utcnow()` so tests can
pin or shift it; tests/test_clock_guard.py rejects direct `datetime.now()`/`date.today()` calls elsewhere in app/.

Test-only controls: `freeze(instant)` (time stands still), `travel_to(instant)` (time keeps advancing from the
instant), `reset()`, and the `TRIP_FAKE_NOW` environment variable (a process-wide shift, honoured only when
APP_ENV=test; set anywhere else it raises instead of silently faking time)."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

FAKE_NOW_ENV = "TRIP_FAKE_NOW"

_override: Callable[[], datetime] | None = None
_env_shift: timedelta | None = None
_env_loaded = False


def _real() -> datetime:
    return datetime.now(UTC)


def _aware(instant: datetime) -> datetime:
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("clock instants must be timezone-aware")
    return instant.astimezone(UTC)


def check_fake_now_allowed(app_env: str) -> None:
    """Startup check against the resolved settings: refuse to boot with TRIP_FAKE_NOW outside APP_ENV=test, rather
    than failing at the first clock read."""
    if os.environ.get(FAKE_NOW_ENV) and app_env != "test":
        raise RuntimeError(f"{FAKE_NOW_ENV} is only honoured when APP_ENV=test; refusing to fake time")


def _load_env_shift() -> timedelta | None:
    """Offset requested by TRIP_FAKE_NOW, computed once at first use so time keeps advancing from that instant."""
    global _env_shift, _env_loaded
    if _env_loaded:
        return _env_shift
    raw = os.environ.get(FAKE_NOW_ENV)
    if raw:
        if os.environ.get("APP_ENV", "production") != "test":
            raise RuntimeError(f"{FAKE_NOW_ENV} is only honoured when APP_ENV=test; refusing to fake time")
        _env_shift = _aware(datetime.fromisoformat(raw)) - _real()
    else:
        _env_shift = None
    _env_loaded = True
    return _env_shift


def _forget_env_shift() -> None:
    """Re-read TRIP_FAKE_NOW at next use (for tests that change the environment)."""
    global _env_shift, _env_loaded
    _env_shift, _env_loaded = None, False


def utcnow() -> datetime:
    """Current instant, timezone-aware UTC."""
    if _override is not None:
        return _override()
    shift = _load_env_shift()
    return _real() + shift if shift is not None else _real()


def today_local() -> date:
    """Server-local calendar date of `utcnow()` (the semantics of `date.today()`)."""
    return utcnow().astimezone().date()


class FrozenClock:
    """Handle yielded by `freeze`; `move_to` re-pins the frozen instant."""

    def __init__(self, instant: datetime) -> None:
        self.instant = _aware(instant)

    def move_to(self, instant: datetime) -> None:
        self.instant = _aware(instant)

    def __call__(self) -> datetime:
        return self.instant


@contextmanager
def freeze(instant: datetime) -> Iterator[FrozenClock]:
    """Test-only: `utcnow()` returns `instant` until the block exits (or `move_to` changes it)."""
    global _override
    previous, frozen = _override, FrozenClock(instant)
    _override = frozen
    try:
        yield frozen
    finally:
        _override = previous


@contextmanager
def travel_to(instant: datetime) -> Iterator[None]:
    """Test-only: `utcnow()` starts at `instant` and keeps advancing in real time until the block exits."""
    global _override
    previous, shift = _override, _aware(instant) - _real()

    def shifted() -> datetime:
        return _real() + shift

    _override = shifted
    try:
        yield
    finally:
        _override = previous


def reset() -> None:
    """Test-only: drop any `freeze`/`travel_to` override (the TRIP_FAKE_NOW shift, if any, stays)."""
    global _override
    _override = None
