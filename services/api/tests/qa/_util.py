"""Shared helpers for the QA suite (no application code is modified by these tests)."""

from __future__ import annotations

import hashlib
import itertools
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app import clock
from app.db import Base, Database
from app.engine.validators import ACK_RESOLUTIONS
from app.live_intel.contracts import FactEnvelope, RouteLegFact
from app.main import create_app
from app.services import CONSENT_POLICY_VERSION, CONSENT_TEXTS
from tests.conftest import Api, make_settings

FLIGHT_DAY = "2026-10-27"
TRIP_DATES = [f"2026-10-{d}" for d in range(21, 28)]
LA, DENVER, PHOENIX = "America/Los_Angeles", "America/Denver", "America/Phoenix"

_fact_ids = itertools.count()


# --- app factories ------------------------------------------------------------------------------
@contextmanager
def fresh_client(
    *, routing: Any = None, model_client: Any = None, ai: str = "mock", raise_server_exceptions: bool = True
) -> Iterator[TestClient]:
    """A brand-new app + SQLite database (used where hypothesis needs isolated state per example)."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        url = f"sqlite:///{(Path(d) / 'qa.db').as_posix()}"
        db = Database(url)
        Base.metadata.create_all(db.engine)
        app = create_app(make_settings(url, ai), database=db, routing=routing, model_client=model_client)
        try:
            with TestClient(app, raise_server_exceptions=raise_server_exceptions) as c:
                yield c
        finally:
            db.engine.dispose()


# --- API helpers --------------------------------------------------------------------------------
def T(trip_id: str) -> str:
    return f"/v1/trips/{trip_id}"


def import_fixture(api: Api) -> dict[str, Any]:
    r = api.post("/v1/trips/import-pilot-fixture")
    assert r.status_code == 201, r.text
    return r.json()


def import_json(api: Api, payload_text: str, label: str = "qa") -> dict[str, Any]:
    r = api.post("/v1/trips/import", json={"source_label": label, "payload_text": payload_text})
    assert r.status_code == 201, r.text
    return r.json()


def new_draft(api: Api, trip_id: str, base_id: str) -> dict[str, Any]:
    r = api.post(f"{T(trip_id)}/versions", json={"base_version_id": base_id})
    assert r.status_code == 201, r.text
    return r.json()


def get_version(api: Api, trip_id: str, vid: str) -> dict[str, Any]:
    r = api.get(f"{T(trip_id)}/versions/{vid}")
    assert r.status_code == 200, r.text
    return r.json()


def validation(api: Api, trip_id: str, vid: str) -> dict[str, Any]:
    r = api.get(f"{T(trip_id)}/versions/{vid}/validation")
    assert r.status_code == 200, r.text
    return r.json()


def issues(report: dict[str, Any], code: str) -> list[dict[str, Any]]:
    return [i for i in report["issues"] if i["code"] == code]


def ops(api: Api, trip_id: str, vid: str, op_list: list[dict[str, Any]]):
    rev = get_version(api, trip_id, vid)["revision"]
    return api.post(f"{T(trip_id)}/versions/{vid}/ops", json={"expected_revision": rev, "ops": op_list})


def stop_key(version: dict[str, Any], name: str) -> str:
    return next(s["stop_key"] for d in version["content"]["days"] for s in d["stops"] if s["place_name"] == name)


def grant(api: Api, trip_id: str, scope: str):
    return api.post(
        f"{T(trip_id)}/consents",
        json={
            "scope": scope,
            "policy_version": CONSENT_POLICY_VERSION,
            "consent_text_sha256": hashlib.sha256(CONSENT_TEXTS[scope].encode()).hexdigest(),
        },
    )


def confirm_all_tz(api: Api, trip_id: str, zone_for) -> None:
    """zone_for(booking_json) -> IANA zone."""
    for b in api.get(f"{T(trip_id)}/bookings").json():
        r = api.post(
            f"{T(trip_id)}/bookings/{b['id']}/timezone",
            json={"iana_zone": zone_for(b), "expected_revision": b["revision"], "confirm": True},
        )
        if b["tz_status"] == "user_confirmed":
            # A confirmed clock is immutable; re-confirmation must be refused, never applied.
            assert r.status_code == 409 and r.json()["detail"]["code"] == "BOOKING_ALREADY_CONFIRMED", r.text
        else:
            assert r.status_code == 200, r.text


def ack_all(api: Api, trip_id: str, vid: str) -> dict[str, Any]:
    """Acknowledge every currently ackable, unacknowledged issue with its first allowed resolution."""
    report = validation(api, trip_id, vid)
    by_code: dict[str, list[str]] = {}
    for i in report["issues"]:
        if i["ackable"] and not i["acknowledged"]:
            by_code.setdefault(i["code"], []).append(i["fingerprint"])
    for code, fps in by_code.items():
        resolution = sorted(ACK_RESOLUTIONS[code])[0]
        r = api.post(
            f"{T(trip_id)}/versions/{vid}/acknowledgements", json={"fingerprints": fps, "resolution": resolution}
        )
        assert r.status_code == 200, r.text
    return validation(api, trip_id, vid)


def publish(api: Api, trip_id: str, vid: str, key: str | None = None):
    v = get_version(api, trip_id, vid)
    return api.post(
        f"{T(trip_id)}/versions/{vid}/publish",
        json={"approve": True, "expected_revision": v["revision"], "content_sha256": v["content_sha256"]},
        key=key,
    )


def fixture_zone(b: dict[str, Any]) -> str:
    """User-confirmed clocks for the fixture: tours on Arizona time, everything else Pacific."""
    return PHOENIX if b["kind"] == "tour" else LA


def booking_by_time(bookings: list[dict[str, Any]], day: str, hhmm: str) -> dict[str, Any]:
    return next(b for b in bookings if b["day_date"] == day and b["planned_local_time"] == hhmm)


# --- fact-scan helpers --------------------------------------------------------------------------
# Keys that would carry an external fact value. In M1 no API response may carry a value for them.
FACT_KEYS = frozenset(
    {
        "eta",
        "duration_s",
        "distance_m",
        "drive_time",
        "drive_minutes",
        "travel_time",
        "travel_minutes",
        "buffer_min",
        "buffer_minutes",
        "opens_local",
        "closes_local",
        "opening_hours",
        "hours",
        "safety_status",
        "closure_status",
        "lat",
        "lng",
        "lon",
        "latitude",
        "longitude",
        "coordinates",
        "pets_allowed",
        "wheelchair_accessible",
    }
)
DURATION_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:min|mins|minutes|hr|hrs|hours|km|mi|miles)\b", re.I)
CLAIM_RE = re.compile(
    r"\b(?:safe|is open|are open|open now|allowed|pet[- ]friendly|allergen[- ]free|nut[- ]free|gluten[- ]free|"
    r"wheelchair[- ]accessible|step[- ]free|accessible)\b",
    re.I,
)


def walk(obj: Any, path: str = "$") -> Iterator[tuple[str, str | None, Any]]:
    """Yield (path, key, value) for every node."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield f"{path}.{k}", k, v
            yield from walk(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield f"{path}[{i}]", None, v
            yield from walk(v, f"{path}[{i}]")


def fact_violations(obj: Any) -> list[str]:
    out = []
    for path, key, value in walk(obj):
        if key is not None and key.lower() in FACT_KEYS and value not in (None, "unknown", [], {}):
            out.append(f"{path}={value!r}")
        if isinstance(value, str):
            if DURATION_RE.search(value):
                out.append(f"{path} duration-like text: {value[:160]!r}")
            if CLAIM_RE.search(value):
                out.append(f"{path} suitability/safety claim: {value[:160]!r}")
    return out


# --- routing providers --------------------------------------------------------------------------
def envelope(
    *,
    verification: str = "verified",
    value_status: str = "known",
    expired: bool = False,
    provider: str = "qa-licensed-router",
    fetched_now: bool = False,
) -> FactEnvelope:
    now = clock.utcnow()  # the server's clock, so freshness is judged against the same instant
    checked, expires = (
        (now - timedelta(hours=2), now - timedelta(hours=1))
        if expired
        else (now if fetched_now else now - timedelta(minutes=1), now + timedelta(hours=6))
    )
    return FactEnvelope(
        fact_id=f"qa-fact-{next(_fact_ids)}",
        provider=provider,
        source_type="routing_provider",
        source_url="https://routing.qa.invalid/leg",
        checked_at=checked,
        expires_at=expires,
        timezone=LA,
        confidence=0.9,
        verification_status=verification,  # type: ignore[arg-type]
        value_status=value_status,  # type: ignore[arg-type]
    )


QA_DURATION_S = 4321  # distinctive value: must never surface in any response

# Random identifiers (uuids, md5/sha1/sha256 hex) are scrubbed before searching for a leaked value: a plain substring
# check failed whenever a generated id happened to contain "4321" (0.8-1.5% of fresh trips, measured over 2000).
# Only those exact shapes count, and a bare hex digest must contain a letter, so plain numbers are never scrubbed.
_HEX_DIGEST = r"(?=[0-9]*[a-fA-F])(?:[0-9a-fA-F]{64}|[0-9a-fA-F]{40}|[0-9a-fA-F]{32})"
_RANDOM_ID_RE = re.compile(
    r"(?<![0-9A-Za-z_])(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|"
    + _HEX_DIGEST
    + r")(?![0-9A-Za-z_])"
)


def leaked(value: int | str, text: str) -> bool:
    """True when `value` appears anywhere in `text` outside a random identifier."""
    return str(value) in _RANDOM_ID_RE.sub("<id>", text)


def assert_no_duration_leak(text: str, value: int | str = QA_DURATION_S) -> None:
    assert not leaked(value, text), f"{value} leaked into: {_RANDOM_ID_RE.sub('<id>', text)[:2000]}"


class KnownRouting:
    name = "qa-known"

    def get_leg(self, origin_ref, destination_ref, depart_at):
        return RouteLegFact(
            envelope=envelope(), origin_ref=origin_ref, destination_ref=destination_ref, duration_s=QA_DURATION_S
        )


class RaisingRouting:
    name = "qa-outage"

    def get_leg(self, origin_ref, destination_ref, depart_at):
        raise ConnectionError("routing provider unreachable (simulated outage)")


class UnknownLegRouting:
    name = "qa-unknown"

    def get_leg(self, origin_ref, destination_ref, depart_at):
        return RouteLegFact(
            envelope=envelope(value_status="unknown"), origin_ref=origin_ref, destination_ref=destination_ref
        )


class ExpiredRouting:
    name = "qa-expired"

    def get_leg(self, origin_ref, destination_ref, depart_at):
        return RouteLegFact(
            envelope=envelope(expired=True), origin_ref=origin_ref, destination_ref=destination_ref, duration_s=60
        )


class UnverifiedRouting:
    name = "qa-unverified"

    def get_leg(self, origin_ref, destination_ref, depart_at):
        return RouteLegFact(
            envelope=envelope(verification="unverified"),
            origin_ref=origin_ref,
            destination_ref=destination_ref,
            duration_s=60,
        )


class WrongPairRouting:
    """Misbehaving provider: answers every query with a verified leg for a different origin/destination."""

    name = "qa-wrong-pair"

    def get_leg(self, origin_ref, destination_ref, depart_at):
        return RouteLegFact(
            envelope=envelope(), origin_ref="Somewhere Else", destination_ref="Elsewhere", duration_s=QA_DURATION_S
        )


class LiveFetchRouting:
    """Realistic provider: fetches during the request and stamps checked_at at fetch time."""

    name = "qa-live-fetch"

    def get_leg(self, origin_ref, destination_ref, depart_at):
        return RouteLegFact(
            envelope=envelope(fetched_now=True),
            origin_ref=origin_ref,
            destination_ref=destination_ref,
            duration_s=QA_DURATION_S,
        )
