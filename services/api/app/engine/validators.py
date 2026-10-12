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
from datetime import date, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel

from ..live_intel.contracts import NullRoutingProvider, PlaceSuitabilityFact, RoutingProvider
from .content import BookingView, Itinerary, canonical_json
from .timezones import (
    ARIZONA_NO_DST_ZONE,
    NAVAJO_NATION_ZONE,
    format_offset,
    resolve_local,
    utc_offset_label,
)

Severity = Literal["critical", "high", "warning", "info"]
VALIDATOR_SET_VERSION = "m1.1"

# Acknowledgement vocabulary per code; anything not listed cannot be acknowledged.
ACK_RESOLUTIONS: dict[str, frozenset[str]] = {
    "WEEKDAY_MISMATCH": frozenset({"calendar_date_confirmed"}),
    "ROUTING_UNKNOWN": frozenset({"acknowledged"}),
    "BUFFER_BEFORE_BOOKING_UNKNOWN": frozenset({"acknowledged"}),
    "TZ_ARIZONA_DST_ADVISORY": frozenset({"operator_clock_confirmed"}),
    "TIME_ORDER_INCONSISTENT": frozenset({"acknowledged"}),
    "TIME_OVERLAP": frozenset({"acknowledged"}),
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
                    f"Hard booking '{known[bid].label}' was moved from {known[bid].day_date} to "
                    f"{d.date}. Bookings are never moved by itinerary edits.",
                    blocking=True,
                )
    for b in ctx.bookings:
        if b.is_hard and b.id not in seen:
            yield _issue(
                "BOOKING_MISSING",
                "critical",
                b.id,
                f"Hard booking '{b.label}' is missing from the itinerary.",
                blocking=True,
            )
        if b.status != "verified":
            yield _issue(
                "BOOKING_UNVERIFIED",
                "info",
                b.id,
                f"'{b.label}' is user-provided and not verified with the provider.",
                blocking=False,
            )


def _check_times(it: Itinerary, ctx: ValidationContext) -> Iterable[Issue]:
    days = {d.date: d for d in it.days}
    timeline: dict[date, list[tuple[datetime, int | None, str, bool, str]]] = {}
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
        if b.planned_tz in (ARIZONA_NO_DST_ZONE, NAVAJO_NATION_ZONE) and b.kind in {"tour", "event"}:
            yield _arizona_advisory(b.id, b.label, b.day_date, b.planned_local_time, b.planned_tz)
        timeline.setdefault(b.day_date, []).append((wall, None, b.label, True, b.id))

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
            if prev is not None and wall < prev[0]:
                yield _issue(
                    "TIME_ORDER_INCONSISTENT",
                    "high",
                    s.stop_key,
                    f"'{s.place_name}' is listed after '{prev[1]}' but is scheduled earlier.",
                    blocking=True,
                    ackable=True,
                )
            prev = (wall, s.place_name)
            timeline.setdefault(d.date, []).append((wall, s.duration_min, s.place_name, False, s.stop_key))

    for day_date, items in timeline.items():
        items.sort(key=lambda x: x[0])
        for (a_at, a_dur, a_name, a_hard, a_key), (b_at, _, b_name, b_hard, b_key) in zip(
            items, items[1:], strict=False
        ):
            if a_dur is not None and a_at + timedelta(minutes=a_dur) > b_at:
                hard = a_hard or b_hard
                yield _issue(
                    "TIME_OVERLAP",
                    "high",
                    f"{a_key}|{b_key}",
                    f"'{a_name}' ({a_dur} min, user-provided) runs past the start of '{b_name}' on {day_date}.",
                    blocking=True,
                    ackable=not hard,
                )
        offsets = {format_offset(i[0]) for i in items}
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


def _arizona_advisory(subject: str, label: str, day: date, hhmm: str, zone: str) -> Issue:
    az = utc_offset_label(day, hhmm, ARIZONA_NO_DST_ZONE)
    nn = utc_offset_label(day, hhmm, NAVAJO_NATION_ZONE)
    return _issue(
        "TZ_ARIZONA_DST_ADVISORY",
        "warning",
        subject,
        f"'{label}' uses {zone}. Arizona ({ARIZONA_NO_DST_ZONE}, {az} on {day}) does not observe DST but "
        f"the Navajo Nation ({NAVAJO_NATION_ZONE}, {nn}) does. Confirm with the operator which clock "
        f"{hhmm} refers to.",
        blocking=True,
        ackable=True,
        resolves_on_ack=True,
        zone=zone,
        local_time=hhmm,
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
            leg = ctx.routing.get_leg(a, b, None)
            fresh = (
                leg is not None
                and leg.envelope.value_status == "known"
                and leg.envelope.verification_status == "verified"
                and leg.envelope.expires_at > ctx.now
            )
            if not fresh:
                unknown_legs += 1
                why = "expired" if leg is not None and leg.envelope.expires_at <= ctx.now else "unavailable"
                yield _issue(
                    "ROUTING_UNKNOWN",
                    "warning",
                    f"{d.date.isoformat()}|{a}|{b}",
                    f"Drive time {a} → {b} is unknown (routing provider {ctx.routing.name}: {why}).",
                    blocking=True,
                    ackable=True,
                    provider=ctx.routing.name,
                )
        if unknown_legs and d.date in booking_days:
            yield _issue(
                "BUFFER_BEFORE_BOOKING_UNKNOWN",
                "warning",
                d.date.isoformat(),
                f"Cannot verify there is enough time to reach the timed bookings on {d.date}: "
                f"{unknown_legs} drive time(s) unknown.",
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
        return e.verification_status == "verified" and e.value_status == "known" and e.expires_at > ctx.now

    facts: dict[tuple[str, str], PlaceSuitabilityFact] = {
        (f.place_ref.strip().lower(), f.fact_key): f for f in ctx.place_facts if usable(f)
    }
    pets = [p for p in ctx.profiles if p.is_pet]
    mobility = [p for p in ctx.profiles if p.mobility_needs]
    needs_food = [p for p in ctx.profiles if p.allergies or p.diet]
    unknown_suitability = 0
    for d in it.days:
        for s in d.stops:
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
                if fact is None:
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


def publish_blockers(issues: list[Issue], acked: set[str]) -> list[Issue]:
    return [i for i in issues if i.blocking and not (i.ackable and i.fingerprint in acked)]


def travel_ready_blockers(issues: list[Issue], acked: set[str]) -> list[Issue]:
    blockers = publish_blockers(issues, acked)
    for i in issues:
        if i.blocks_travel_ready and not (i.resolves_on_ack and i.fingerprint in acked) and i not in blockers:
            blockers.append(i)
    return blockers
