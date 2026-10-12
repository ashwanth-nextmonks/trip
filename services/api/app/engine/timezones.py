"""IANA timezone helpers. Pure functions of the tz database; no place-to-zone facts live here."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo, available_timezones

LocalTimeStatus = Literal["ok", "nonexistent", "ambiguous"]

# Arizona (America/Phoenix) does not observe DST; the Navajo Nation, which overlaps northern
# Arizona, does (America/Denver). This is a rule of the tz database, not a fact about any place.
ARIZONA_NO_DST_ZONE = "America/Phoenix"
NAVAJO_NATION_ZONE = "America/Denver"


@lru_cache(maxsize=512)
def behaves_like_arizona(zone: str, on: date) -> bool:
    """True for any zone (US/Arizona, MST, America/Creston, ...) that keeps America/Phoenix time year-round.

    Compared by behaviour because zoneinfo exposes no alias/link targets.
    """
    tz, az = ZoneInfo(zone), ZoneInfo(ARIZONA_NO_DST_ZONE)
    probes = [
        datetime(on.year, 1, 15, 12, tzinfo=UTC),
        datetime(on.year, 7, 15, 12, tzinfo=UTC),
        datetime.combine(on, time(12), tzinfo=UTC),
    ]
    return all(x.astimezone(tz).utcoffset() == x.astimezone(az).utcoffset() for x in probes)


@lru_cache(maxsize=512)
def behaves_like_mountain_dst(zone: str, on: date) -> bool:
    """True for any zone that keeps America/Denver time (Mountain with DST), e.g. Navajo, US/Mountain."""
    tz, mt = ZoneInfo(zone), ZoneInfo(NAVAJO_NATION_ZONE)
    probes = [
        datetime(on.year, 1, 15, 12, tzinfo=UTC),
        datetime(on.year, 7, 15, 12, tzinfo=UTC),
        datetime.combine(on, time(12), tzinfo=UTC),
    ]
    return all(x.astimezone(tz).utcoffset() == x.astimezone(mt).utcoffset() for x in probes)


def needs_arizona_advisory(zone: str, on: date, hhmm: str = "12:00") -> bool:
    """Arizona-time or Mountain-DST zones at a moment when the two clocks differ (US DST in effect)."""
    wall, _ = resolve_local(on, hhmm, zone)
    clocks_differ = (
        wall.astimezone(ZoneInfo(ARIZONA_NO_DST_ZONE)).utcoffset()
        != wall.astimezone(ZoneInfo(NAVAJO_NATION_ZONE)).utcoffset()
    )
    return clocks_differ and (behaves_like_arizona(zone, on) or behaves_like_mountain_dst(zone, on))


@lru_cache(maxsize=1)
def _zones() -> frozenset[str]:
    return frozenset(available_timezones())


def is_valid_zone(name: str) -> bool:
    return name in _zones()


def resolve_local(day: date, hhmm: str, zone: str) -> tuple[datetime, LocalTimeStatus]:
    """Attach `zone` to a wall-clock time and report DST gaps (nonexistent) or folds (ambiguous)."""
    hour, minute = (int(x) for x in hhmm.split(":"))
    tz = ZoneInfo(zone)
    wall = datetime.combine(day, time(hour, minute), tzinfo=tz)
    later_fold = wall.replace(fold=1)
    if wall.utcoffset() != later_fold.utcoffset():
        # In a gap both folds disagree too; distinguish by round-tripping through UTC.
        round_trip = wall.astimezone(UTC).astimezone(tz)
        if round_trip.replace(tzinfo=None) != wall.replace(tzinfo=None):
            return wall, "nonexistent"
        return wall, "ambiguous"
    return wall, "ok"


def utc_offset_label(day: date, hhmm: str, zone: str) -> str:
    wall, _ = resolve_local(day, hhmm, zone)
    return format_offset(wall)


def format_offset(wall: datetime) -> str:
    offset = wall.utcoffset()
    assert offset is not None
    minutes = int(offset.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "-"
    minutes = abs(minutes)
    return f"UTC{sign}{minutes // 60:02d}:{minutes % 60:02d}"
