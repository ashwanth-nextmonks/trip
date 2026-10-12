"""CR-003 Live Travel Intelligence: data contracts only. No external integration exists in M1.

Every external fact travels inside a `FactEnvelope` carrying provenance, freshness and confidence.
A provider that cannot answer returns `value_status="unknown"` with no value; callers must never
substitute generated or guessed values (CLAUDE.md: a failed lookup cannot become a travel fact).
Contracts enforce: unknown => no value fields; known => required value fields; verified external
facts name their source; and each fact type has a maximum freshness window.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, ClassVar, Literal, Protocol
from zoneinfo import available_timezones

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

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
HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FactEnvelope(_Strict):
    fact_id: str
    provider: str = Field(description="Licensed provider or authority identifier")
    source_type: SourceType
    source_url: str | None = Field(default=None, description="Required for verified non-user facts")
    jurisdiction: str | None = Field(default=None, description="e.g. US-UT, US-AZ, Navajo Nation")
    checked_at: AwareDatetime
    expires_at: AwareDatetime
    timezone: str = Field(description="IANA zone the fact's local times are expressed in")
    confidence: float = Field(ge=0, le=1)
    verification_status: VerificationStatus
    value_status: Literal["known", "unknown"]

    @field_validator("timezone")
    @classmethod
    def _iana(cls, v: str) -> str:
        if v not in available_timezones():
            raise ValueError(f"{v!r} is not an IANA timezone")
        return v

    @model_validator(mode="after")
    def _provenance(self) -> FactEnvelope:
        if self.expires_at <= self.checked_at:
            raise ValueError("expires_at must be after checked_at")
        if self.verification_status == "verified":
            if self.source_type == "user_provided":
                raise ValueError("user-provided information cannot be marked verified")
            if not self.source_url:
                raise ValueError("a verified external fact requires source_url")
        return self


class _Fact(_Strict):
    """Base for fact payloads. Subclasses list their value fields and freshness window."""

    VALUE_FIELDS: ClassVar[tuple[str, ...]] = ()
    REQUIRED_WHEN_KNOWN: ClassVar[tuple[str, ...]] = ()
    UNKNOWN_SENTINELS: ClassVar[dict[str, Any]] = {}
    MAX_TTL: ClassVar[timedelta] = timedelta(days=1)

    envelope: FactEnvelope

    @model_validator(mode="after")
    def _value_matches_status(self) -> _Fact:
        env = self.envelope
        if env.expires_at - env.checked_at > self.MAX_TTL:
            raise ValueError(f"{type(self).__name__} may not be cached longer than {self.MAX_TTL}")
        if env.value_status == "unknown":
            for name in self.VALUE_FIELDS:
                value = getattr(self, name)
                if value not in (None, [], self.UNKNOWN_SENTINELS.get(name, None)):
                    raise ValueError(f"unknown {type(self).__name__} must not carry {name}")
        else:
            for name in self.REQUIRED_WHEN_KNOWN:
                value = getattr(self, name)
                if value is None or value == self.UNKNOWN_SENTINELS.get(name, object()):
                    raise ValueError(f"known {type(self).__name__} requires {name}")
        return self


class RouteLegFact(_Fact):
    VALUE_FIELDS = ("duration_s", "distance_m")
    REQUIRED_WHEN_KNOWN = ("duration_s",)
    MAX_TTL = timedelta(hours=24)

    origin_ref: str
    destination_ref: str
    depart_at: AwareDatetime | None = None
    duration_s: int | None = Field(default=None, ge=0)
    distance_m: int | None = Field(default=None, ge=0)


class WeatherForecastFact(_Fact):
    VALUE_FIELDS = ("summary", "temp_min_c", "temp_max_c", "precip_probability", "alerts")
    REQUIRED_WHEN_KNOWN = ("summary",)
    MAX_TTL = timedelta(hours=48)

    place_ref: str
    valid_from: AwareDatetime
    valid_to: AwareDatetime
    summary: str | None = None
    temp_min_c: float | None = None
    temp_max_c: float | None = None
    precip_probability: float | None = Field(default=None, ge=0, le=1)
    alerts: list[str] = Field(default_factory=list)


class ClosureAlertFact(_Fact):
    VALUE_FIELDS = ("status", "effective_from", "effective_to", "reason")
    REQUIRED_WHEN_KNOWN = ("status",)
    UNKNOWN_SENTINELS = {"status": "unknown"}
    MAX_TTL = timedelta(hours=24)

    place_ref: str
    status: Literal["open", "partially_closed", "closed", "unknown"] = "unknown"
    effective_from: AwareDatetime | None = None
    effective_to: AwareDatetime | None = None
    reason: str | None = None


class RoadConditionFact(_Fact):
    VALUE_FIELDS = ("condition", "detail")
    REQUIRED_WHEN_KNOWN = ("condition",)
    UNKNOWN_SENTINELS = {"condition": "unknown"}
    MAX_TTL = timedelta(hours=12)

    segment_ref: str
    condition: Literal["normal", "restricted", "closed", "unknown"] = "unknown"
    detail: str | None = None


class PermitRequirementFact(_Fact):
    VALUE_FIELDS = ("permit_required", "permit_name")
    REQUIRED_WHEN_KNOWN = ("permit_required",)
    UNKNOWN_SENTINELS = {"permit_required": "unknown"}
    MAX_TTL = timedelta(days=30)

    place_ref: str
    permit_required: Literal["yes", "no", "unknown"] = "unknown"
    permit_name: str | None = None
    applies_on: date | None = None


class OperatingHoursFact(_Fact):
    VALUE_FIELDS = ("opens_local", "closes_local")
    REQUIRED_WHEN_KNOWN = ("opens_local", "closes_local")
    MAX_TTL = timedelta(days=7)

    place_ref: str
    on_date: date
    opens_local: str | None = Field(default=None, pattern=HHMM)
    closes_local: str | None = Field(default=None, pattern=HHMM)


class PlaceSuitabilityFact(_Fact):
    """Pets / accessibility / restrooms etc. Used by profile-conflict validators."""

    VALUE_FIELDS = ("value",)
    REQUIRED_WHEN_KNOWN = ("value",)
    MAX_TTL = timedelta(days=90)

    place_ref: str
    fact_key: Literal["pets_allowed", "wheelchair_accessible", "restrooms", "allergen_info"]
    value: bool | str | None = None


class TravelAlert(_Strict):
    """A change in live intelligence that may affect a published itinerary. Never auto-applies."""

    alert_id: str
    trip_id: str
    version_id: str
    created_at: AwareDatetime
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
