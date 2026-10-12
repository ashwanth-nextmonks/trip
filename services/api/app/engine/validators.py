"""Deterministic itinerary validators. These, not any model, decide whether a version can publish.

Gate semantics
- publish blocker: `blocking` and not (`ackable` and acknowledged).
- Travel-Ready blocker: any publish blocker, or `blocks_travel_ready` and not (`resolves_on_ack` and
  acknowledged). Unknown routing/safety/booking verification therefore always prevents Travel-Ready.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from ..live_intel.contracts import NullRoutingProvider, PlaceSuitabilityFact, RouteLegFact, RoutingProvider
from .content import BookingView, Itinerary, canonical_json
from .timezones import (
    ARIZONA_NO_DST_ZONE,
    NAVAJO_NATION_ZONE,
    format_offset,
    needs_arizona_advisory,
    resolve_local,
    utc_offset_label,
)

Severity = Literal["critical", "high", "warning", "info"]
VALIDATOR_SET_VERSION = "m1.2"
MIN_CONFIDENCE = 0.7
CLOCK_SKEW = timedelta(minutes=5)

# Acknowledgement vocabulary per code; anything not listed cannot be acknowledged.
ACK_RESOLUTIONS: dict[str, frozenset[str]] = {
    "WEEKDAY_MISMATCH": frozenset({"calendar_date_confirmed"}),
    "ROUTING_UNKNOWN": frozenset({"acknowledged"}),
    "BUFFER_BEFORE_BOOKING_UNKNOWN": frozenset({"acknowledged"}),
    "TZ_ARIZONA_DST_ADVISORY": frozenset({"operator_clock_confirmed"}),
    "TIME_ORDER_INCONSISTENT": frozenset({"acknowledged"}),
    "TIME_OVERLAP": frozenset({"acknowledged"}),
    "TIME_AFTER_BOOKING_UNKNOWN": frozenset({"acknowledged"}),
    "TIME_BEFORE_BOOKING_UNKNOWN": frozenset({"acknowledged"}),
    "AI_ADDED_PLACE_UNCONFIRMED": frozenset({"place_confirmed_by_user"}),
    "PLACE_REF_CANDIDATE": frozenset({"acknowledged"}),
    "PLACE_CLOSURE": frozenset({"acknowledged"}),
    "PLACE_HAZARD": frozenset({"acknowledged"}),
    "PROFILE_PET_CONFLICT": frozenset({"acknowledged"}),
    "PROFILE_MOBILITY_CONFLICT": frozenset({"acknowledged"}),
}


class Issue(BaseModel):
    code: str
    severity: Severity
    blocking: bool
    ackable: bool
    resolves_on_ack: bool
    blocks_travel_ready: bool
    subject: str
    message: str
    details: dict[str, Any]
    fingerprint: str


@dataclass(frozen=True)
class ProfileView:
    id: str
    label: str
    is_pet: bool
    mobility_needs: tuple[str, ...]
    allergies: tuple[str, ...]
    diet: tuple[str, ...]


@dataclass
class ValidationContext:
    bookings: list[BookingView]
    now: datetime
    profiles: list[ProfileView] = field(default_factory=list)
    routing: RoutingProvider = field(default_factory=NullRoutingProvider)
    place_facts: list[PlaceSuitabilityFact] = field(default_factory=list)
    # CR-005: catalog views for places referenced by stops, their containment ancestors, and CR-003 events.
    places: dict[str, Any] = field(default_factory=dict)  # place_id -> PlaceRefView
    place_ancestors: dict[str, set[str]] = field(default_factory=dict)
    place_events: list[Any] = field(default_factory=list)  # PlaceEventView
    # True only once CR-003 closure/weather/safety feeds are integrated. Always False in M1.
    live_intel_connected: bool = False
    raw_import_intact: bool = True


def _issue(
    code: str,
    severity: Severity,
    subject: str,
    message: str,
    *,
    blocking: bool,
    ackable: bool = False,
    resolves_on_ack: bool = False,
    blocks_travel_ready: bool = True,
    **details: Any,
) -> Issue:
    fp = hashlib.sha256(f"{code}|{subject}|{canonical_json(details)}".encode()).hexdigest()[:32]
    return Issue(
        code=code,
        severity=severity,
        blocking=blocking,
        ackable=ackable,
        resolves_on_ack=resolves_on_ack,
        blocks_travel_ready=blocks_travel_ready,
        subject=subject,
        message=message,
        details=details,
        fingerprint=fp,
    )


def validate(it: Itinerary, ctx: ValidationContext) -> list[Issue]:
    issues: list[Issue] = []
    issues += _check_integrity(ctx)
    issues += _check_days(it)
    issues += _check_bookings(it, ctx)
    issues += _check_times(it, ctx)
    issues += _check_routing(it, ctx)
    issues += _check_overnights(it)
    issues += _check_places_and_profiles(it, ctx)
    issues += _check_place_refs(it, ctx)
    if not ctx.live_intel_connected:
        issues.append(
            _issue(
                "SAFETY_STATUS_UNKNOWN",
                "warning",
                "trip",
                "No closure, weather, road or safety data source is connected. Conditions are unknown.",
                blocking=False,
            )
        )
    order = {"critical": 0, "high": 1, "warning": 2, "info": 3}
    return sorted(issues, key=lambda i: (order[i.severity], i.subject, i.code))


def _check_integrity(ctx: ValidationContext) -> Iterable[Issue]:
    if not ctx.raw_import_intact:
        yield _issue(
            "RAW_IMPORT_HASH_MISMATCH",
            "critical",
            "trip",
            "The stored original import no longer matches its recorded hash.",
            blocking=True,
        )


def _check_days(it: Itinerary) -> Iterable[Issue]:
    dates = [d.date for d in it.days]
    expected = [it.start_date + timedelta(days=i) for i in range((it.end_date - it.start_date).days + 1)]
    if dates != expected:
        yield _issue(
            "DAY_SEQUENCE_INVALID",
            "critical",
            "trip",
            "Trip days are not one consecutive day each from start to end date.",
            blocking=True,
            dates=[x.isoformat() for x in dates],
        )
    for d in it.days:
        actual = d.date.strftime("%A")
        if d.source_weekday_label and d.source_weekday_label != actual:
            yield _issue(
                "WEEKDAY_MISMATCH",
                "high",
                d.date.isoformat(),
                f"Imported plan labels {d.date.isoformat()} as {d.source_weekday_label}; the calendar says "
                f"{actual}. Confirm the calendar date (e.g. against your flight confirmation) before publishing.",
                blocking=True,
                ackable=True,
                resolves_on_ack=True,
                provided=d.source_weekday_label,
                actual=actual,
            )


def _check_bookings(it: Itinerary, ctx: ValidationContext) -> Iterable[Issue]:
    known = {b.id: b for b in ctx.bookings}
    seen: dict[str, date] = {}
    for d in it.days:
        for bid in d.booking_ids:
            if bid not in known:
                yield _issue(
                    "BOOKING_UNKNOWN_REFERENCE",
                    "critical",
                    bid,
                    "Itinerary references a booking that does not exist.",
                    blocking=True,
                )
                continue
            if bid in seen:
                yield _issue(
                    "BOOKING_DUPLICATED",
                    "critical",
                    bid,
                    f"Booking '{known[bid].label}' appears on more than one day.",
                    blocking=True,
                )
            seen[bid] = d.date
            if d.date != known[bid].day_date:
                yield _issue(
                    "BOOKING_MOVED",
                    "critical",
                    bid,
                    f"Fixed time '{known[bid].label}' was moved from {known[bid].day_date} to "
                    f"{d.date}. Fixed times are never moved by itinerary edits.",
                    blocking=True,
                )
    for b in ctx.bookings:
        if b.is_hard and b.id not in seen:
            yield _issue(
                "BOOKING_MISSING",
                "critical",
                b.id,
                f"Fixed time '{b.label}' is missing from the itinerary.",
                blocking=True,
            )
        if b.status != "verified":
            yield _issue(
                "BOOKING_UNVERIFIED",
                "info",
                b.id,
                f"'{b.label}' is a user-declared fixed time; no reservation has been verified with a provider.",
                blocking=False,
            )


@dataclass(frozen=True)
class _Timed:
    at: datetime
    duration_min: int | None
    name: str
    hard: bool
    key: str
    zone: str
    local: str


def _check_times(it: Itinerary, ctx: ValidationContext) -> Iterable[Issue]:
    days = {d.date: d for d in it.days}
    timeline: dict[date, list[_Timed]] = {}
    for b in ctx.bookings:
        if b.day_date not in days:
            continue
        if b.planned_local_time is None:
            yield _issue(
                "BOOKING_TIME_UNKNOWN", "warning", b.id, f"No time is recorded for '{b.label}'.", blocking=False
            )
            continue
        if b.planned_tz is None:
            yield _issue(
                "TZ_UNRESOLVED",
                "high",
                b.id,
                f"'{b.label}' at {b.planned_local_time} has no confirmed timezone. Confirm which clock "
                "the booking uses (America/Los_Angeles, America/Denver, America/Phoenix, ...).",
                blocking=True,
                local_time=b.planned_local_time,
            )
            continue
        wall, status = resolve_local(b.day_date, b.planned_local_time, b.planned_tz)
        if status != "ok":
            yield _issue(
                "INVALID_LOCAL_TIME",
                "high",
                b.id,
                f"{b.planned_local_time} on {b.day_date} is {status} in {b.planned_tz} (DST change).",
                blocking=True,
                zone=b.planned_tz,
            )
            continue
        if needs_arizona_advisory(b.planned_tz, b.day_date, b.planned_local_time):
            yield _arizona_advisory(b.id, b.label, b.day_date, b.planned_local_time, b.planned_tz, hard=True)
        timeline.setdefault(b.day_date, []).append(
            _Timed(wall, None, b.label, True, b.id, b.planned_tz, b.planned_local_time)
        )

    for d in it.days:
        prev: tuple[datetime, str] | None = None
        for s in d.stops:
            if s.planned_local_time is None:
                continue
            if s.planned_tz is None:
                yield _issue(
                    "TZ_UNRESOLVED",
                    "warning",
                    s.stop_key,
                    f"'{s.place_name}' at {s.planned_local_time} has no timezone; time ordering and "
                    "overlap cannot be checked.",
                    blocking=False,
                    local_time=s.planned_local_time,
                )
                continue
            wall, status = resolve_local(d.date, s.planned_local_time, s.planned_tz)
            if status != "ok":
                yield _issue(
                    "INVALID_LOCAL_TIME",
                    "high",
                    s.stop_key,
                    f"{s.planned_local_time} on {d.date} is {status} in {s.planned_tz}.",
                    blocking=True,
                    zone=s.planned_tz,
                )
                continue
            if needs_arizona_advisory(s.planned_tz, d.date, s.planned_local_time):
                yield _arizona_advisory(
                    s.stop_key, s.place_name, d.date, s.planned_local_time, s.planned_tz, hard=False
                )
            if prev is not None and wall < prev[0]:
                yield _issue(
                    "TIME_ORDER_INCONSISTENT",
                    "high",
                    s.stop_key,
                    f"'{s.place_name}' is listed after '{prev[1]}' but is scheduled earlier.",
                    blocking=True,
                    ackable=True,
                    at=wall.isoformat(),
                    after=prev[0].isoformat(),
                )
            prev = (wall, s.place_name)
            timeline.setdefault(d.date, []).append(
                _Timed(wall, s.duration_min, s.place_name, False, s.stop_key, s.planned_tz, s.planned_local_time)
            )

    for day_date, items in timeline.items():
        items.sort(key=lambda x: (x.at, not x.hard))
        # Every pair, not only neighbours: a long stop can run through several later items.
        for i, first in enumerate(items):
            for second in items[i + 1 :]:
                yield from _pair_overlap(day_date, first, second)
        offsets = {format_offset(i.at) for i in items}
        if len(offsets) > 1:
            yield _issue(
                "TZ_CROSSING",
                "info",
                day_date.isoformat(),
                f"Times on {day_date} use different UTC offsets: {', '.join(sorted(offsets))}.",
                blocking=False,
                blocks_travel_ready=False,
                offsets=sorted(offsets),
            )


def _pair_overlap(day_date: date, a: _Timed, b: _Timed) -> Iterable[Issue]:
    """`a` starts at or before `b`. Details carry times/durations so acknowledgements lapse on change."""
    a_slot = [a.local, a.zone, a.duration_min]
    b_slot = [b.local, b.zone, b.duration_min]
    hard = a.hard or b.hard
    if a.at == b.at:
        yield _issue(
            "TIME_OVERLAP",
            "high",
            f"{a.key}|{b.key}",
            f"'{a.name}' and '{b.name}' are both scheduled at {a.local} on {day_date}.",
            blocking=True,
            ackable=not hard,
            a_slot=a_slot,
            b_slot=b_slot,
        )
    elif a.duration_min is not None and a.at + timedelta(minutes=a.duration_min) > b.at:
        yield _issue(
            "TIME_OVERLAP",
            "high",
            f"{a.key}|{b.key}",
            f"'{a.name}' ({a.duration_min} min, user-provided) runs past the start of '{b.name}' on {day_date}.",
            blocking=True,
            ackable=not hard,
            a_slot=a_slot,
            b_slot=b_slot,
        )
    elif b.hard and not a.hard:
        # Nothing proves the stop ends, and the traveler gets to the fixed time, before it starts:
        # stop durations are user-provided at best and travel time to a fixed time is never known in M1.
        why = "its duration is unknown" if a.duration_min is None else "the travel time to it is unknown"
        yield _issue(
            "TIME_BEFORE_BOOKING_UNKNOWN",
            "warning",
            f"{a.key}|{b.key}",
            f"Cannot verify that '{a.name}' at {a.local} leaves enough time to reach the user-declared fixed "
            f"time '{b.name}' at {b.local}: {why}.",
            blocking=True,
            ackable=True,
            a_slot=a_slot,
            b_slot=b_slot,
        )
    elif a.duration_min is None and a.hard and not b.hard:
        yield _issue(
            "TIME_AFTER_BOOKING_UNKNOWN",
            "warning",
            f"{a.key}|{b.key}",
            f"'{b.name}' at {b.local} follows the user-declared fixed time '{a.name}' at {a.local}, whose end "
            "time is unknown. Cannot check that they do not conflict.",
            blocking=True,
            ackable=True,
            a_slot=a_slot,
            b_slot=b_slot,
        )


def _arizona_advisory(subject: str, label: str, day: date, hhmm: str, zone: str, *, hard: bool) -> Issue:
    az = utc_offset_label(day, hhmm, ARIZONA_NO_DST_ZONE)
    nn = utc_offset_label(day, hhmm, NAVAJO_NATION_ZONE)
    return _issue(
        "TZ_ARIZONA_DST_ADVISORY",
        "warning",
        subject,
        f"'{label}' is set to {zone}. On {day}, {ARIZONA_NO_DST_ZONE} time (most of Arizona; no DST) is {az} "
        f"while {NAVAJO_NATION_ZONE} time (Utah, and the Navajo Nation, which observes DST) is {nn}. Near the "
        f"Arizona/Utah/Navajo boundaries these differ by an hour; confirm with the operator which clock {hhmm} "
        "refers to.",
        blocking=hard,
        ackable=hard,
        resolves_on_ack=hard,
        zone=zone,
        local_time=hhmm,
    )


def _leg_usable(leg: RouteLegFact | None, origin: str, dest: str, now: datetime) -> bool:
    if leg is None:
        return False
    e = leg.envelope
    return (
        e.value_status == "known"
        and e.verification_status == "verified"
        and e.source_type == "routing_provider"
        and e.confidence >= MIN_CONFIDENCE
        and e.checked_at <= now + CLOCK_SKEW
        and now < e.expires_at
        and leg.origin_ref == origin
        and leg.destination_ref == dest
    )


def _check_routing(it: Itinerary, ctx: ValidationContext) -> Iterable[Issue]:
    prev_overnight: str | None = None
    booking_days = {b.day_date for b in ctx.bookings if b.planned_local_time}
    for d in it.days:
        seq = ([prev_overnight] if prev_overnight else []) + [s.place_name for s in d.stops]
        if d.overnight.label:
            seq.append(d.overnight.label)
        unknown_legs = 0
        for a, b in zip(seq, seq[1:], strict=False):
            if a.strip().lower() == b.strip().lower():
                continue
            try:
                leg = ctx.routing.get_leg(a, b, None)
                why = "unavailable" if leg is None else "not verified, stale or mismatched"
            except Exception:  # noqa: BLE001 - a provider failure degrades to unknown, never to a guess
                leg, why = None, "error"
            if not _leg_usable(leg, a, b, ctx.now):
                unknown_legs += 1
                yield _issue(
                    "ROUTING_UNKNOWN",
                    "warning",
                    f"{d.date.isoformat()}|{a}|{b}",
                    f"Travel time {a} → {b} is unknown (routing provider {ctx.routing.name}: {why}).",
                    blocking=True,
                    ackable=True,
                    provider=ctx.routing.name,
                )
        if d.date in booking_days:
            # Fixed times carry no verified location in M1, so travel to them is never known.
            yield _issue(
                "BUFFER_BEFORE_BOOKING_UNKNOWN",
                "warning",
                d.date.isoformat(),
                f"Cannot verify there is enough time to reach the fixed times on {d.date}: the travel time to "
                f"them is unknown ({unknown_legs} other travel time(s) unknown that day).",
                blocking=True,
                ackable=True,
                unknown_legs=unknown_legs,
            )
        prev_overnight = d.overnight.label


def _check_overnights(it: Itinerary) -> Iterable[Issue]:
    for d in it.days[:-1]:
        if d.overnight.status == "unspecified":
            yield _issue(
                "OVERNIGHT_UNSPECIFIED",
                "warning",
                d.date.isoformat(),
                f"No overnight location is recorded for {d.date}.",
                blocking=False,
            )
        else:
            yield _issue(
                "OVERNIGHT_UNVERIFIED",
                "info",
                d.date.isoformat(),
                f"Overnight '{d.overnight.label}' is user-provided; lodging is not verified.",
                blocking=False,
            )


def _check_places_and_profiles(it: Itinerary, ctx: ValidationContext) -> Iterable[Issue]:
    def usable(f: PlaceSuitabilityFact) -> bool:
        e = f.envelope
        # NOTE: facts are matched by place name until verified place identities exist (CR-003 follow-up).
        return (
            e.verification_status == "verified"
            and e.value_status == "known"
            and e.confidence >= MIN_CONFIDENCE
            and e.checked_at <= ctx.now < e.expires_at
        )

    facts: dict[tuple[str, str], PlaceSuitabilityFact] = {
        (f.place_ref.strip().lower(), f.fact_key): f for f in ctx.place_facts if usable(f)
    }
    pets = [p for p in ctx.profiles if p.is_pet]
    mobility = [p for p in ctx.profiles if p.mobility_needs]
    needs_food = [p for p in ctx.profiles if p.allergies or p.diet]
    unknown_suitability = 0
    for d in it.days:
        for s in d.stops:
            if s.added_by == "mock_ai" and s.place_status != "verified":
                yield _issue(
                    "AI_ADDED_PLACE_UNCONFIRMED",
                    "high",
                    s.stop_key,
                    f"'{s.place_name}' was suggested by the AI assistant and may not exist as named. Confirm "
                    "it is a real place you intend to visit.",
                    blocking=True,
                    ackable=True,
                    place=s.place_name,
                )
            if s.place_status != "verified":
                yield _issue(
                    "UNVERIFIED_PLACE",
                    "info",
                    s.stop_key,
                    f"'{s.place_name}' has no verified place record (location, hours, access unknown).",
                    blocking=False,
                )
            ref = s.place_name.strip().lower()
            for profiles, key, code, what in (
                (pets, "pets_allowed", "PROFILE_PET_CONFLICT", "pets are not allowed"),
                (mobility, "wheelchair_accessible", "PROFILE_MOBILITY_CONFLICT", "it is not wheelchair accessible"),
            ):
                if not profiles:
                    continue
                fact = facts.get((ref, key))
                if fact is None or not isinstance(fact.value, bool):
                    unknown_suitability += 1
                elif fact.value is False:
                    yield _issue(
                        code,
                        "high",
                        s.stop_key,
                        f"'{s.place_name}': {what} (source: {fact.envelope.provider}, checked "
                        f"{fact.envelope.checked_at.date()}). Affects: "
                        f"{', '.join(p.label for p in profiles)}.",
                        blocking=True,
                        ackable=True,
                        fact_id=fact.envelope.fact_id,
                    )
            if needs_food:
                unknown_suitability += 1
    if unknown_suitability:
        yield _issue(
            "PROFILE_FACT_UNKNOWN",
            "info",
            "trip",
            f"{unknown_suitability} traveler-suitability checks (pets, accessibility, food) have no "
            "verified source data and are unknown.",
            blocking=False,
            count=unknown_suitability,
        )


def _check_place_refs(it: Itinerary, ctx: ValidationContext) -> Iterable[Issue]:
    """CR-005: canonical place references. A reference is never silently swapped for another place."""
    for d in it.days:
        for s in d.stops:
            if s.place_id is None:
                yield _issue(
                    "PLACE_UNRESOLVED",
                    "info",
                    s.stop_key,
                    f"'{s.place_name}' is not linked to a catalog place; its identity is unconfirmed.",
                    blocking=False,
                )
                continue
            ref = ctx.places.get(s.place_id)
            if ref is None:
                yield _issue(
                    "PLACE_REF_INVALID",
                    "critical",
                    s.stop_key,
                    f"'{s.place_name}' links to a place that does not exist in the catalog.",
                    blocking=True,
                    place_id=s.place_id,
                )
                continue
            if ref.status in ("merged", "retired"):
                target = f" It was merged into another record ({ref.merged_into_id})." if ref.merged_into_id else ""
                yield _issue(
                    "PLACE_REF_STALE",
                    "high",
                    s.stop_key,
                    f"'{s.place_name}' links to catalog record '{ref.canonical_name}', which is {ref.status}.{target} "
                    "Choose the place again; it is not replaced automatically.",
                    blocking=True,
                    place_id=s.place_id,
                )
            elif ref.status == "candidate":
                yield _issue(
                    "PLACE_REF_CANDIDATE",
                    "warning",
                    s.stop_key,
                    f"'{s.place_name}' links to '{ref.canonical_name}', an unverified catalog candidate.",
                    blocking=True,
                    ackable=True,
                    place_id=s.place_id,
                )
            yield from _place_events_for(d.date, s.stop_key, s.place_name, s.place_id, ctx, s.planned_tz)


def _local_day_window(day: date, zone: str | None) -> tuple[datetime, datetime]:
    """The stop's local calendar day as UTC instants. With no confirmed zone, use the widest possible day
    (UTC+14 .. UTC-12) so an event is never missed because of an unknown clock."""
    if zone:
        tz = ZoneInfo(zone)
        start = datetime.combine(day, time(0), tzinfo=tz)
        return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)
    midnight = datetime.combine(day, time(0), tzinfo=UTC)
    return midnight - timedelta(hours=14), midnight + timedelta(days=1, hours=12)


def _place_events_for(
    day: date, stop_key: str, name: str, place_id: str, ctx: ValidationContext, zone: str | None = None
) -> Iterable[Issue]:
    """CR-003 compatibility: only verified, unexpired events on the place or an enclosing place apply."""
    ancestors = ctx.place_ancestors.get(place_id, set())
    for e in ctx.place_events:
        direct = e.place_id == place_id
        if not direct and not (e.applies_to_descendants and e.place_id in ancestors):
            continue
        if e.verification_status != "verified" or not (e.checked_at <= ctx.now + CLOCK_SKEW and ctx.now < e.expires_at):
            continue
        start, end = _local_day_window(day, zone)
        if (e.ends_at is not None and e.ends_at <= start) or (e.starts_at is not None and e.starts_at >= end):
            continue
        where = "" if direct else " (reported for an area that contains it)"
        if e.event_type in ("closure", "partial_closure"):
            yield _issue(
                "PLACE_CLOSURE",
                "high",
                stop_key,
                f"'{name}' on {day}: {e.summary}{where}",
                blocking=True,
                ackable=True,
                event_id=e.event_id,
            )
        elif e.event_type == "hazard":
            yield _issue(
                "PLACE_HAZARD",
                "warning",
                stop_key,
                f"'{name}' on {day}: {e.summary}{where}",
                blocking=True,
                ackable=True,
                event_id=e.event_id,
            )
        else:
            yield _issue(
                "PLACE_ADVISORY",
                "info",
                stop_key,
                f"'{name}' on {day}: {e.summary}{where}",
                blocking=False,
                blocks_travel_ready=False,
                event_id=e.event_id,
            )


def publish_blockers(issues: list[Issue], acked: set[str]) -> list[Issue]:
    return [i for i in issues if i.blocking and not (i.ackable and i.fingerprint in acked)]


def travel_ready_blockers(issues: list[Issue], acked: set[str]) -> list[Issue]:
    blockers = publish_blockers(issues, acked)
    for i in issues:
        if i.blocks_travel_ready and not (i.resolves_on_ack and i.fingerprint in acked) and i not in blockers:
            blockers.append(i)
    return blockers
