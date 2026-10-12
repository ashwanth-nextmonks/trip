"""Structured edit operations: the only way any actor (user, rule parser, AI) changes an itinerary.

The schema is closed (`extra="forbid"`) and contains no fact fields (coordinates, hours, travel
times, permits, safety, pet rules). Hard bookings are not addressable by any op.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from .content import HHMM, Day, Itinerary, Origin, Stop, Strict, TimeQualifier
from .timezones import is_valid_zone


class AddStop(Strict):
    op: Literal["add_stop"]
    day_date: date
    place_name: str = Field(min_length=1, max_length=200)
    after_stop_key: str | None = None  # None -> append at end of day


class RemoveStop(Strict):
    op: Literal["remove_stop"]
    stop_key: str


class MoveStop(Strict):
    op: Literal["move_stop"]
    stop_key: str
    to_day_date: date
    after_stop_key: str | None = None  # None -> append; "^" -> first position


class ReorderDay(Strict):
    op: Literal["reorder_day"]
    day_date: date
    stop_keys: list[str]


class SetTime(Strict):
    op: Literal["set_time"]
    stop_key: str
    planned_local_time: str | None = Field(default=None, pattern=HHMM)
    time_qualifier: TimeQualifier = "exact"


class SetTimezone(Strict):
    op: Literal["set_timezone"]
    stop_key: str
    iana_zone: str | None


class SetDuration(Strict):
    op: Literal["set_duration"]
    stop_key: str
    minutes: int | None = Field(default=None, ge=1, le=24 * 60)


class SetNote(Strict):
    op: Literal["set_note"]
    stop_key: str | None = None
    day_date: date | None = None
    text: str | None = Field(default=None, max_length=1000)


class ResolvePlace(Strict):
    """Link a stop to a canonical place (or unlink with None). The stop's own name never changes."""

    op: Literal["resolve_place"]
    stop_key: str
    place_id: str | None = Field(default=None, min_length=1, max_length=36)


class SetOvernight(Strict):
    op: Literal["set_overnight"]
    day_date: date
    label: str | None = Field(default=None, max_length=200)


EditOp = Annotated[
    AddStop
    | RemoveStop
    | MoveStop
    | ReorderDay
    | SetTime
    | SetTimezone
    | SetDuration
    | SetNote
    | SetOvernight
    | ResolvePlace,
    Field(discriminator="op"),
]
EditOpList: TypeAdapter[list[EditOp]] = TypeAdapter(list[EditOp])

ALL_OPS = frozenset(
    {
        "add_stop",
        "remove_stop",
        "move_stop",
        "reorder_day",
        "set_time",
        "set_timezone",
        "set_duration",
        "set_note",
        "set_overnight",
        "resolve_place",
    }
)
# Zone and duration claims are made by the user in a form, never by a parser or model.
ALLOWED_OPS: dict[str, frozenset[str]] = {
    "manual": ALL_OPS,
    # Linking a stop to a catalog place is a user decision made from suggestions, never by a parser/model.
    "rule_parser": ALL_OPS - {"set_timezone", "set_duration", "resolve_place"},
    # No free-text ops for models: notes could smuggle unverified claims into a published plan.
    "mock_ai": frozenset({"add_stop", "remove_stop", "move_stop", "reorder_day"}),
}


class OpError(ValueError):
    def __init__(self, code: str, message: str, index: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.index = index


def parse_ops(raw: object) -> list[EditOp]:
    """Validate untrusted op JSON (from a client or a model) against the closed schema."""
    return EditOpList.validate_python(raw)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "stop"


def _new_stop_key(itinerary: Itinerary, day_date: date, place_name: str) -> str:
    existing = {s.stop_key for d in itinerary.days for s in d.stops}
    base = f"{day_date.isoformat()}-{_slug(place_name)}"
    n = 1
    while f"{base}-{n}" in existing:
        n += 1
    return f"{base}-{n}"


def _day(itinerary: Itinerary, day_date: date) -> Day:
    for d in itinerary.days:
        if d.date == day_date:
            return d
    raise OpError("DAY_NOT_FOUND", f"No trip day {day_date.isoformat()}")


def _find_stop(itinerary: Itinerary, stop_key: str) -> tuple[Day, int, Stop]:
    for d in itinerary.days:
        for i, s in enumerate(d.stops):
            if s.stop_key == stop_key:
                return d, i, s
    raise OpError("STOP_NOT_FOUND", f"No stop with key {stop_key!r}")


def _insert_after(day: Day, stop: Stop, after_key: str | None) -> None:
    if after_key is None:
        day.stops.append(stop)
        return
    if after_key == "^":
        day.stops.insert(0, stop)
        return
    for i, s in enumerate(day.stops):
        if s.stop_key == after_key:
            day.stops.insert(i + 1, stop)
            return
    raise OpError("STOP_NOT_FOUND", f"No stop {after_key!r} on {day.date.isoformat()}")


def apply_ops(itinerary: Itinerary, ops: list[EditOp], origin: Origin) -> Itinerary:
    """Return a new itinerary with ops applied in order. Never mutates the input."""
    allowed = ALLOWED_OPS.get(origin)
    if allowed is None:
        raise OpError("PROPOSER_FORBIDDEN_OP", f"Origin {origin!r} may not edit")
    out = itinerary.model_copy(deep=True)
    for index, op in enumerate(ops):
        if op.op not in allowed:
            raise OpError("PROPOSER_FORBIDDEN_OP", f"{origin} may not use {op.op}", index)
        try:
            _apply_one(out, op, origin)
        except OpError as err:
            err.index = index
            raise
    return out


def _apply_one(it: Itinerary, op: EditOp, origin: Origin) -> None:
    if isinstance(op, AddStop):
        day = _day(it, op.day_date)
        stop = Stop(
            stop_key=_new_stop_key(it, op.day_date, op.place_name), place_name=op.place_name.strip(), added_by=origin
        )
        _insert_after(day, stop, op.after_stop_key)
    elif isinstance(op, RemoveStop):
        day, i, _ = _find_stop(it, op.stop_key)
        del day.stops[i]
    elif isinstance(op, MoveStop):
        src, i, stop = _find_stop(it, op.stop_key)
        dest = _day(it, op.to_day_date)
        if op.after_stop_key == op.stop_key:
            raise OpError("INVALID_MOVE", "Cannot move a stop after itself")
        del src.stops[i]
        _insert_after(dest, stop, op.after_stop_key)
    elif isinstance(op, ReorderDay):
        day = _day(it, op.day_date)
        current = [s.stop_key for s in day.stops]
        if sorted(current) != sorted(op.stop_keys) or len(set(op.stop_keys)) != len(op.stop_keys):
            raise OpError("REORDER_MISMATCH", "reorder_day must list exactly the day's current stops")
        by_key = {s.stop_key: s for s in day.stops}
        day.stops = [by_key[k] for k in op.stop_keys]
    elif isinstance(op, SetTime):
        _, _, stop = _find_stop(it, op.stop_key)
        stop.planned_local_time = op.planned_local_time
        stop.time_qualifier = op.time_qualifier if op.planned_local_time else "unknown"
        stop.time_provenance = "user_provided" if op.planned_local_time else "none"
    elif isinstance(op, SetTimezone):
        _, _, stop = _find_stop(it, op.stop_key)
        if op.iana_zone is not None and not is_valid_zone(op.iana_zone):
            raise OpError("INVALID_TIMEZONE", f"{op.iana_zone!r} is not an IANA timezone")
        stop.planned_tz = op.iana_zone
        stop.tz_status = "user_confirmed" if op.iana_zone else "unknown"
    elif isinstance(op, SetDuration):
        _, _, stop = _find_stop(it, op.stop_key)
        stop.duration_min = op.minutes
    elif isinstance(op, SetNote):
        if (op.stop_key is None) == (op.day_date is None):
            raise OpError("INVALID_NOTE_TARGET", "set_note needs exactly one of stop_key or day_date")
        if op.stop_key is not None:
            _, _, stop = _find_stop(it, op.stop_key)
            stop.note = op.text
        else:
            assert op.day_date is not None
            _day(it, op.day_date).note = op.text
    elif isinstance(op, SetOvernight):
        day = _day(it, op.day_date)
        day.overnight.label = op.label
        day.overnight.status = "user_declared" if op.label else "unspecified"
    elif isinstance(op, ResolvePlace):
        _, _, stop = _find_stop(it, op.stop_key)
        stop.place_id = op.place_id
    else:  # pragma: no cover - exhaustive union
        raise OpError("UNKNOWN_OP", f"Unsupported op {op!r}")
