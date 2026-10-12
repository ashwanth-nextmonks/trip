"""Canonical itinerary content stored (immutably) in each trip version.

Facts are never inferred here: a time is `user_provided` or absent, a zone is `user_confirmed` or
`unknown`, and every imported place is `unverified` until a sourced fact says otherwise.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"

TimeQualifier = Literal["exact", "approx", "unknown"]
TzStatus = Literal["user_confirmed", "unknown"]
Origin = Literal["import", "manual", "rule_parser", "mock_ai"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Stop(Strict):
    stop_key: str = Field(min_length=1, max_length=120)
    place_name: str = Field(min_length=1, max_length=200)
    # CR-005: link to the canonical place registry. None = unresolved; the name stays as typed.
    place_id: str | None = None
    place_status: Literal["unverified", "verified"] = "unverified"
    # A place may only be `verified` by reference to a sourced, unexpired fact (CR-003).
    verified_fact_id: str | None = None
    planned_local_time: str | None = Field(default=None, pattern=HHMM)
    time_qualifier: TimeQualifier = "unknown"
    planned_tz: str | None = None
    tz_status: TzStatus = "unknown"
    duration_min: int | None = Field(default=None, ge=1, le=24 * 60)
    time_provenance: Literal["none", "user_provided"] = "none"
    note: str | None = Field(default=None, max_length=1000)
    source_pointer: str | None = None
    added_by: Origin

    @model_validator(mode="after")
    def _verified_needs_source(self) -> Stop:
        if self.place_status == "verified" and not self.verified_fact_id:
            raise ValueError("place_status=verified requires verified_fact_id")
        return self


class Overnight(Strict):
    label: str | None = None
    status: Literal["user_declared", "unspecified"] = "unspecified"


class Day(Strict):
    date: date
    day_index: int = Field(ge=1)
    source_weekday_label: str | None = None
    overnight: Overnight = Field(default_factory=Overnight)
    note: str | None = Field(default=None, max_length=2000)
    stops: list[Stop] = Field(default_factory=list)
    # Hard bookings are referenced, never embedded: ops cannot address them.
    booking_ids: list[str] = Field(default_factory=list)


class Itinerary(Strict):
    schema_version: Literal[1] = 1
    start_date: date
    end_date: date
    days: list[Day]


class BookingView(Strict):
    """Read model of a hard booking handed to validators/diff (mirrors models.Booking)."""

    id: str
    day_date: date
    kind: str
    label: str
    raw_text: str
    planned_local_time: str | None
    time_qualifier: TimeQualifier
    planned_tz: str | None
    tz_status: TzStatus
    status: Literal["user_declared", "verified", "unknown"]
    is_hard: bool = True


def canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def content_hash(itinerary: Itinerary) -> str:
    return hashlib.sha256(canonical_json(itinerary.model_dump(mode="json")).encode()).hexdigest()


def bookings_hash(bookings: list[BookingView]) -> str:
    rows = sorted((b.model_dump(mode="json") for b in bookings), key=lambda r: r["id"])
    return hashlib.sha256(canonical_json(rows).encode()).hexdigest()
