"""Deterministic normalizer: raw user import -> version-1 itinerary + hard bookings.

It parses only what the user wrote. It never guesses timezones, links bookings to places, merges
similarly named places, or resolves weekday/date conflicts; those stay visible as validation issues.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .content import BookingView, Day, Itinerary, Overnight, Stop

BOOKING_NS = uuid.UUID("6f1c4d1e-6a43-4c55-9c39-3a3b0d3f9a10")
FIXED_RE = re.compile(r"^\s*(?P<approx>~)?(?P<time>([01]?\d|2[0-3]):[0-5]\d)\s+(?P<rest>.+?)\s*$")
USER_PROVIDED_SUFFIX = re.compile(r"\s*\(user-provided\)\s*$", re.IGNORECASE)
KIND_WORDS = (("flight", "flight"), ("tour", "tour"), ("check-in", "lodging"), ("hotel", "lodging"), ("event", "event"))


class RawDay(BaseModel):
    model_config = ConfigDict(extra="allow")
    date: date
    screenshot_weekday: str | None = None
    places: list[str] = Field(default_factory=list)
    fixed: list[str] = Field(default_factory=list)
    overnight: str | None = None
    notes: str | None = None


class RawTrip(BaseModel):
    model_config = ConfigDict(extra="allow")
    trip_id: str | None = None
    start_date: date
    end_date: date
    source: str | None = None
    days: list[RawDay] = Field(min_length=1, max_length=60)


@dataclass
class NormalizedImport:
    title: str
    itinerary: Itinerary
    bookings: list[BookingView]
    unparsed: list[str]  # human-readable notes about raw content that was preserved but not mapped


def _kind(text: str) -> str:
    """Keyword label for display only; it is never treated as a verified reservation type."""
    lower = text.lower()
    for word, kind in KIND_WORDS:
        if re.search(rf"\b{re.escape(word)}\b", lower):
            return kind
    return "other"


def normalize(raw: dict[str, Any], trip_id: str) -> NormalizedImport:
    """`trip_id` scopes generated booking ids so identical imports never collide across trips."""
    trip = RawTrip.model_validate(raw)
    unparsed: list[str] = []
    bookings: list[BookingView] = []
    days: list[Day] = []
    for di, rd in enumerate(trip.days):
        stops = [
            Stop(
                stop_key=f"{rd.date.isoformat()}-i{pi + 1}",
                place_name=name.strip(),
                source_pointer=f"/days/{di}/places/{pi}",
                added_by="import",
            )
            for pi, name in enumerate(rd.places)
            if name.strip()
        ]
        booking_ids: list[str] = []
        for fi, text in enumerate(rd.fixed):
            pointer = f"/days/{di}/fixed/{fi}"
            bid = str(uuid.uuid5(BOOKING_NS, f"{trip_id}{pointer}"))
            m = FIXED_RE.match(text)
            if m:
                hh, mm = m.group("time").split(":")
                local = f"{int(hh):02d}:{mm}"
                qualifier = "approx" if m.group("approx") else "exact"
                label = USER_PROVIDED_SUFFIX.sub("", m.group("rest"))
            else:
                local, qualifier, label = None, "unknown", USER_PROVIDED_SUFFIX.sub("", text).strip()
                unparsed.append(f"{pointer}: no time found in {text!r}")
            bookings.append(
                BookingView(
                    id=bid,
                    day_date=rd.date,
                    kind=_kind(text),
                    label=label or text,
                    raw_text=text,
                    planned_local_time=local,
                    time_qualifier=qualifier,
                    planned_tz=None,
                    tz_status="unknown",
                    status="user_declared",
                )
            )
            booking_ids.append(bid)
        extra = sorted(set(rd.model_extra or {}))
        if extra:
            unparsed.append(f"/days/{di}: unmapped fields {extra} preserved in raw import only")
        days.append(
            Day(
                date=rd.date,
                day_index=di + 1,
                source_weekday_label=rd.screenshot_weekday,
                overnight=Overnight(label=rd.overnight.strip(), status="user_declared")
                if rd.overnight
                else Overnight(),
                note=rd.notes,
                stops=stops,
                booking_ids=booking_ids,
            )
        )
    top_extra = sorted(set(trip.model_extra or {}))
    if top_extra:
        unparsed.append(f"/: unmapped fields {top_extra} preserved in raw import only")
    title = trip.trip_id or f"Trip {trip.start_date.isoformat()}"
    itinerary = Itinerary(start_date=trip.start_date, end_date=trip.end_date, days=days)
    return NormalizedImport(title=title, itinerary=itinerary, bookings=bookings, unparsed=unparsed)
