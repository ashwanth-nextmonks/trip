"""CR-003 Live Travel Intelligence: data contracts only. No external integration exists in M1.

Every external fact travels inside a `FactEnvelope` carrying provenance, freshness and confidence.
A provider that cannot answer returns `value_status="unknown"` with no value; callers must never
substitute generated or guessed values (CLAUDE.md: a failed lookup cannot become a travel fact).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

SourceType = Literal[
    "routing_provider",
    "weather_provider",
    "government_agency",
    "park_service",
    "tribal_authority",
    "tour_operator",
    "airline",
    "lodging",
    "user_provided",
]
VerificationStatus = Literal["verified", "unverified", "expired", "conflicting"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FactEnvelope(_Strict):
    fact_id: str
    provider: str = Field(description="Licensed provider or authority identifier")
    source_type: SourceType
    source_url: str | None = None
    jurisdiction: str | None = Field(default=None, description="e.g. US-UT, US-AZ, Navajo Nation")
    checked_at: AwareDatetime
    expires_at: AwareDatetime
    timezone: str = Field(description="IANA zone the fact's local times are expressed in")
    confidence: float = Field(ge=0, le=1)
    verification_status: VerificationStatus
    value_status: Literal["known", "unknown"]

    @model_validator(mode="after")
    def _expiry_after_check(self) -> FactEnvelope:
        if self.expires_at <= self.checked_at:
            raise ValueError("expires_at must be after checked_at")
        return self


class RouteLegFact(_Strict):
    envelope: FactEnvelope
    origin_ref: str
    destination_ref: str
    depart_at: AwareDatetime | None = None
    duration_s: int | None = Field(default=None, ge=0)
    distance_m: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _unknown_has_no_value(self) -> RouteLegFact:
        if self.envelope.value_status == "unknown" and (self.duration_s is not None or self.distance_m is not None):
            raise ValueError("an unknown route leg must not carry duration or distance")
        if self.envelope.value_status == "known" and self.duration_s is None:
            raise ValueError("a known route leg requires duration_s")
        return self


class WeatherForecastFact(_Strict):
    envelope: FactEnvelope
    place_ref: str
    valid_from: AwareDatetime
    valid_to: AwareDatetime
    summary: str | None = None
    temp_min_c: float | None = None
    temp_max_c: float | None = None
    precip_probability: float | None = Field(default=None, ge=0, le=1)
    alerts: list[str] = Field(default_factory=list)


class ClosureAlertFact(_Strict):
    envelope: FactEnvelope
    place_ref: str
    status: Literal["open", "partially_closed", "closed", "unknown"]
    effective_from: AwareDatetime | None = None
    effective_to: AwareDatetime | None = None
    reason: str | None = None


class RoadConditionFact(_Strict):
    envelope: FactEnvelope
    segment_ref: str
    condition: Literal["normal", "restricted", "closed", "unknown"]
    detail: str | None = None


class PermitRequirementFact(_Strict):
    envelope: FactEnvelope
    place_ref: str
    permit_required: Literal["yes", "no", "unknown"]
    permit_name: str | None = None
    applies_on: date | None = None


class OperatingHoursFact(_Strict):
    envelope: FactEnvelope
    place_ref: str
    on_date: date
    opens_local: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    closes_local: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class PlaceSuitabilityFact(_Strict):
    """Pets / accessibility / restrooms etc. Used by profile-conflict validators."""

    envelope: FactEnvelope
    place_ref: str
    fact_key: Literal["pets_allowed", "wheelchair_accessible", "restrooms", "allergen_info"]
    value: bool | str | None = None


class TravelAlert(_Strict):
    """A change in live intelligence that may affect a published itinerary. Never auto-applies."""

    alert_id: str
    trip_id: str
    version_id: str
    created_at: datetime
    severity: Literal["info", "warning", "critical"]
    affected_refs: list[str]
    facts: list[str] = Field(description="fact_ids that triggered the alert")
    requires_user_decision: Literal[True] = True


class RoutingProvider(Protocol):
    name: str

    def get_leg(self, origin_ref: str, destination_ref: str, depart_at: datetime | None) -> RouteLegFact | None:
        """Return a sourced leg, or None when the provider is unavailable (treated as unknown)."""
        ...


class NullRoutingProvider:
    """Default in M1: no licensed routing provider is configured, so every leg is unknown."""

    name = "none"

    def get_leg(self, origin_ref: str, destination_ref: str, depart_at: datetime | None) -> RouteLegFact | None:
        return None


LIVE_INTEL_MODELS: dict[str, type[BaseModel]] = {
    "FactEnvelope": FactEnvelope,
    "RouteLegFact": RouteLegFact,
    "WeatherForecastFact": WeatherForecastFact,
    "ClosureAlertFact": ClosureAlertFact,
    "RoadConditionFact": RoadConditionFact,
    "PermitRequirementFact": PermitRequirementFact,
    "OperatingHoursFact": OperatingHoursFact,
    "PlaceSuitabilityFact": PlaceSuitabilityFact,
    "TravelAlert": TravelAlert,
}
