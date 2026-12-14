"""Adversarial integration QA for AI consent + usage caps (WP-ARCH providers integration).

Gaps filled here (not covered by tests/test_ai_providers.py or tests/qa/test_qa_providers_auth.py):
1. consent isolation across accounts and trips;
2. consent/authorization checked before dispatch: no provider call and no ai_usage reservation on any refusal;
3. the mock and the disabled provider make no outbound network attempt;
4. payload minimisation of the prompt a provider receives (bookings, confirmation numbers, notes, profiles, identity);
5. usage-cap concurrency over the real HTTP routes (per-user rate limit, global monthly cap, failed calls);
6. provider-specific accounting and the global (cross-provider) monthly budget;
7. the public limit states (GET /v1/meta/ai, 429 and 503 bodies, Retry-After) and that none leaks another user's usage.

Every provider is an in-process fake or the built-in mock; a network guard proves no socket is opened where that is
the claim. Tests named `test_BUG_*` encode the documented guarantee and fail against the current code; see the note
next to each.
"""

from __future__ import annotations

import hashlib
import http.client
import itertools
import json
import socket
import threading
import urllib.request
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import select

from app import clock
from app.ai import budget
from app.ai.provider import LLMRequest, LLMResponse, LLMUnavailableError, LLMUsage
from app.ai.registry import build_provider
from app.auth import OIDCTokenVerifier, oidc_user_id
from app.config import FIXTURE_PATH, Settings
from app.engine.content import Itinerary
from app.main import create_app
from app.models import AIConsent, AIUsage, EditProposal
from app.proposers import ai
from app.services import CONSENT_POLICY_VERSION, consent_texts_for
from tests.conftest import Api

NOW = datetime(2026, 10, 22, 16, 0, tzinfo=UTC)  # trip day 2 (Las Vegas PDT / St. George MDT)
ASK = "skip Hoover Dam"
MOCK_TEXTS = consent_texts_for(ai.MOCK_DISPLAY_NAME)
_keys = itertools.count()


# =====================================================================================================================
# Fakes and helpers
# =====================================================================================================================
class RecordingProvider:
    """Mock identity (the mock consent text applies), reported usage, thread-safe call log, switchable behaviour."""

    provider_id = "mock"
    display_name = ai.MOCK_DISPLAY_NAME
    model_id = "qa-integration-1"
    op_origin = "mock_ai"

    def __init__(self, tokens_in: int = 5, tokens_out: int = 5, reply_model_id: str | None = None) -> None:
        self.tokens = (tokens_in, tokens_out)
        self.reply_model_id = reply_model_id
        self.requests: list[LLMRequest] = []
        self.behaviour: Callable[[LLMRequest], None] | None = None  # may raise or block
        self._lock = threading.Lock()
        self._mock = ai.MockModelClient()

    @property
    def calls(self) -> int:
        with self._lock:
            return len(self.requests)

    def complete(self, req: LLMRequest) -> LLMResponse:
        with self._lock:
            self.requests.append(req)
        if self.behaviour is not None:
            self.behaviour(req)
        model = self.reply_model_id or self.model_id
        return LLMResponse(self._mock.complete(req.prompt), model, LLMUsage(*self.tokens, "reported"))


class VendorProvider(RecordingProvider):
    """A second, non-mock provider identity using the engine's existing AI origin."""

    provider_id = "qa-vendor"
    display_name = "QA Vendor Ltd (integration test double)"
    model_id = "qa-vendor-model"


VENDOR_TEXTS = consent_texts_for(VendorProvider.display_name)


@pytest.fixture
def mk(database) -> Iterator[Callable[..., TestClient]]:
    """App factory on the shared test database (SQLite file, or PostgreSQL via TEST_DATABASE_URL)."""
    opened: list[TestClient] = []

    def make(model_client: Any = None, token_verifier: Any = None, **kw: Any) -> TestClient:
        base: dict[str, Any] = {
            "app_env": "test",
            "database_url": str(database.engine.url),
            "auth_mode": "dev",
            "ai_provider": "mock",
            "ai_user_requests_per_minute": 1_000_000,
        }
        app = create_app(
            Settings(**{**base, **kw}), database=database, model_client=model_client, token_verifier=token_verifier
        )
        c = TestClient(app, raise_server_exceptions=False)
        c.__enter__()
        opened.append(c)
        return c

    yield make
    for c in opened:
        c.__exit__(None, None, None)


def T(trip: dict[str, Any]) -> str:
    return f"/v1/trips/{trip['id']}"


def setup_trip(api: Api) -> tuple[dict[str, Any], dict[str, Any]]:
    r = api.post("/v1/trips/import-pilot-fixture")
    assert r.status_code == 201, r.text
    trip = r.json()
    r = api.post(f"{T(trip)}/versions", json={"base_version_id": trip["imported_version_id"]})
    assert r.status_code == 201, r.text
    return trip, r.json()


def grant(api: Api, trip: dict[str, Any], scope: str = "ai_edit_proposals", texts: dict[str, str] = MOCK_TEXTS):
    return api.post(
        f"{T(trip)}/consents",
        json={
            "scope": scope,
            "policy_version": CONSENT_POLICY_VERSION,
            "consent_text_sha256": hashlib.sha256(texts[scope].encode()).hexdigest(),
        },
    )


def ask(api: Api, trip: dict[str, Any], d: dict[str, Any], text: str = ASK):
    return api.post(
        f"{T(trip)}/versions/{d['id']}/proposals",
        json={"text": text, "proposer": "ai", "expected_revision": d["revision"]},
        key=f"qa-int-{next(_keys):08d}",
    )


def assist(api: Api, trip: dict[str, Any], d: dict[str, Any], text: str = ASK):
    return api.post(
        f"{T(trip)}/assist",
        json={
            "text": text,
            "mode": "change",
            "version_id": d["id"],
            "expected_revision": d["revision"],
            "proposer": "ai",
        },
        key=f"qa-int-{next(_keys):08d}",
    )


ROUTES = {"proposals": ask, "assist": assist}


def usage(database) -> list[AIUsage]:
    with database.sessionmaker() as s:
        return list(s.scalars(select(AIUsage).order_by(AIUsage.created_at, AIUsage.id)))


def used_tokens(database, at: datetime = NOW) -> int:
    with database.sessionmaker() as s:
        return budget.tokens_used_this_month(s, at)


def insert_consent(database, user: str, trip_id: str, scope: str, **over: Any) -> None:
    """Write a consent row directly (a forged/legacy/stale row the API would never create in that shape)."""
    row = {
        "user_id": user,
        "trip_id": trip_id,
        "scope": scope,
        "policy_version": CONSENT_POLICY_VERSION,
        "consent_text_sha256": hashlib.sha256(MOCK_TEXTS[scope].encode()).hexdigest(),
        "provider_id": "mock",
        "consent_text_version": f"mock:{CONSENT_POLICY_VERSION}",
        **over,
    }
    with database.sessionmaker() as s:
        s.add(AIConsent(**row))
        s.commit()


def run_concurrently(fns: list[Callable[[], Any]], timeout_s: float = 120.0) -> list[Any]:
    """Start every callable at the same moment; return results (or the exception) in order."""
    barrier = threading.Barrier(len(fns))
    results: list[Any] = [None] * len(fns)

    def work(i: int) -> None:
        barrier.wait()
        try:
            results[i] = fns[i]()
        except Exception as e:  # noqa: BLE001 - surfaced in the assertion
            results[i] = e

    threads = [threading.Thread(target=work, args=(i,), daemon=True) for i in range(len(fns))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout_s)
    assert not any(t.is_alive() for t in threads), "a concurrent request hung"
    return results


def status_counts(responses: list[Any]) -> dict[Any, int]:
    out: dict[Any, int] = {}
    for r in responses:
        key = r.status_code if hasattr(r, "status_code") else type(r).__name__
        out[key] = out.get(key, 0) + 1
    return out


# =====================================================================================================================
# 1. Consent isolation across accounts and trips
# =====================================================================================================================
def test_alices_grants_never_authorize_bob_and_bob_cannot_see_or_revoke_them(mk, database):
    p = RecordingProvider()
    c = mk(model_client=p)
    alice, bob = Api(c, "alice"), Api(c, "bob")
    a_trip, a_draft = setup_trip(alice)
    b_trip, b_draft = setup_trip(bob)
    assert grant(alice, a_trip).status_code == 201
    assert grant(alice, a_trip, "share_profiles_with_ai").status_code == 201
    pending = ask(alice, a_trip, a_draft)
    assert pending.status_code == 201 and pending.json()["status"] == "pending"
    calls, rows = p.calls, len(usage(database))

    # bob on his own trip: alice's grants (on another trip) do not count.
    assert bob.get(f"{T(b_trip)}/consents").json() == {"ai_edit_proposals": False, "share_profiles_with_ai": False}
    assert bob.get(f"{T(b_trip)}/consents/grants").json() == []
    r = ask(bob, b_trip, b_draft)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"

    # bob on alice's trip: indistinguishable from a missing trip on every consent/AI route.
    for r in (
        bob.get(f"{T(a_trip)}/consents"),
        bob.get(f"{T(a_trip)}/consents/grants"),
        grant(bob, a_trip),
        bob.delete(f"{T(a_trip)}/consents/ai_edit_proposals"),
        bob.delete(f"{T(a_trip)}/consents/share_profiles_with_ai"),
        ask(bob, a_trip, a_draft),
        assist(bob, a_trip, a_draft),
        bob.post(
            f"{T(a_trip)}/proposals/{pending.json()['id']}/apply", json={"expected_revision": a_draft["revision"]}
        ),
    ):
        assert r.status_code == 404 and r.json()["detail"]["code"] == "TRIP_NOT_FOUND", r.text
        assert "alice" not in r.text and 'ai_edit_proposals": true' not in r.text
    assert p.calls == calls and len(usage(database)) == rows

    # Nothing of alice's changed: grants current, proposal still pending.
    grants = alice.get(f"{T(a_trip)}/consents/grants").json()
    assert sorted((g["scope"], g["current"]) for g in grants) == [
        ("ai_edit_proposals", True),
        ("share_profiles_with_ai", True),
    ]
    with database.sessionmaker() as s:
        assert s.get(EditProposal, pending.json()["id"]).status == "pending"

    # bob grants and revokes on his own trip: alice's view never shows or loses anything.
    assert grant(bob, b_trip).status_code == 201
    assert [g["scope"] for g in bob.get(f"{T(b_trip)}/consents/grants").json()] == ["ai_edit_proposals"]
    assert len(alice.get(f"{T(a_trip)}/consents/grants").json()) == 2
    assert bob.delete(f"{T(b_trip)}/consents/ai_edit_proposals").status_code == 200
    assert alice.get(f"{T(a_trip)}/consents").json() == {"ai_edit_proposals": True, "share_profiles_with_ai": True}
    with database.sessionmaker() as s:
        assert s.get(EditProposal, pending.json()["id"]).status == "pending"
        alice_rows = s.scalars(select(AIConsent).where(AIConsent.user_id == "alice")).all()
    assert all(row.revoked_at is None for row in alice_rows)


def test_a_grant_on_one_trip_does_not_cover_the_same_users_other_trip(mk, database):
    p = RecordingProvider()
    alice = Api(mk(model_client=p), "alice")
    t1, d1 = setup_trip(alice)
    t2, d2 = setup_trip(alice)
    assert grant(alice, t1).status_code == 201
    r = ask(alice, t2, d2)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"
    assert p.calls == 0 and usage(database) == []
    assert alice.get(f"{T(t2)}/consents/grants").json() == []
    # share_profiles cannot be granted on t2 on the strength of t1's ai_edit_proposals.
    r = grant(alice, t2, "share_profiles_with_ai")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CONSENT_PREREQUISITE"
    assert ask(alice, t1, d1).status_code == 201 and p.calls == 1


def test_a_consent_row_naming_another_user_never_authorizes_the_trip_owner(mk, database):
    """Forged/misfiled row: bob 'consented' on alice's trip. alice herself has not consented -> 403, nothing sent."""
    p = RecordingProvider()
    c = mk(model_client=p)
    alice, bob = Api(c, "alice"), Api(c, "bob")
    a_trip, a_draft = setup_trip(alice)
    setup_trip(bob)  # creates bob's user row
    insert_consent(database, "bob", a_trip["id"], "ai_edit_proposals")
    insert_consent(database, "bob", a_trip["id"], "share_profiles_with_ai")
    assert alice.get(f"{T(a_trip)}/consents").json() == {"ai_edit_proposals": False, "share_profiles_with_ai": False}
    assert alice.get(f"{T(a_trip)}/consents/grants").json() == []  # bob's rows are not listed to alice
    for route in ROUTES.values():
        r = route(alice, a_trip, a_draft)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED"
    # bob, holding a "valid" row for alice's trip, still cannot reach it.
    assert ask(bob, a_trip, a_draft).status_code == 404
    assert p.calls == 0 and usage(database) == []
    # alice's own grant works, and bob's forged share row does not make alice's prompt carry profiles.
    alice.post(f"{T(a_trip)}/travelers", json={"label": "QA-ISO-LABEL", "mobility_needs": ["QA-ISO-MOB"]})
    assert grant(alice, a_trip).status_code == 201
    assert ask(alice, a_trip, a_draft).status_code == 201
    [req] = p.requests
    assert "travelers" not in json.loads(req.prompt) and "QA-ISO-MOB" not in req.prompt


# =====================================================================================================================
# 2. Consent and authorization are checked before dispatch; a refusal reserves nothing
# =====================================================================================================================
def _no_consent(_db, _alice, _trip, _mk) -> None:
    return None


def _revoked(_db, alice, trip, _mk) -> None:
    assert grant(alice, trip).status_code == 201
    assert alice.delete(f"{T(trip)}/consents/ai_edit_proposals").status_code == 200


def _other_provider(_db, _alice, trip, mk) -> None:
    vendor = Api(mk(model_client=VendorProvider()), "alice")
    assert grant(vendor, trip, texts=VENDOR_TEXTS).status_code == 201


def _older_policy(db, _alice, trip, _mk) -> None:
    insert_consent(db, "alice", trip["id"], "ai_edit_proposals", policy_version="2026-11-01.1")


def _older_text(db, _alice, trip, _mk) -> None:
    old = consent_texts_for("the built-in test assistant (earlier wording)")["ai_edit_proposals"]
    insert_consent(
        db, "alice", trip["id"], "ai_edit_proposals", consent_text_sha256=hashlib.sha256(old.encode()).hexdigest()
    )


def _share_scope_only(db, _alice, trip, _mk) -> None:
    insert_consent(db, "alice", trip["id"], "share_profiles_with_ai")


def _other_users_grant(db, _alice, trip, mk) -> None:
    Api(mk(), "bob").post("/v1/trips/import-pilot-fixture")  # bob's user row
    insert_consent(db, "bob", trip["id"], "ai_edit_proposals")


REFUSALS = {
    "no-consent": _no_consent,
    "revoked": _revoked,
    "other-provider": _other_provider,
    "older-policy": _older_policy,
    "older-text": _older_text,
    "share-scope-only": _share_scope_only,
    "other-users-grant": _other_users_grant,
}


@pytest.mark.parametrize("route", sorted(ROUTES))
@pytest.mark.parametrize("scenario", sorted(REFUSALS))
def test_refused_before_dispatch_no_call_no_reservation_no_cap_consumed(mk, database, scenario, route):
    p = RecordingProvider()
    with clock.freeze(NOW):
        # rpm=1 and a 1-token cap: any reservation by the refused attempts would make the final call fail.
        alice = Api(mk(model_client=p, ai_user_requests_per_minute=1, ai_monthly_token_cap=1), "alice")
        trip, d = setup_trip(alice)
        REFUSALS[scenario](database, alice, trip, mk)
        for _ in range(3):
            r = ROUTES[route](alice, trip, d)
            assert r.status_code == 403 and r.json()["detail"]["code"] == "CONSENT_REQUIRED", r.text
        assert p.calls == 0
        assert usage(database) == []
        # The caps were not consumed: one real call still fits, and then both caps bite.
        assert grant(alice, trip).status_code == 201
        assert ROUTES[route](alice, trip, d).status_code in (200, 201)
        assert p.calls == 1 and [u.status for u in usage(database)] == ["ok"]
        assert ROUTES[route](alice, trip, d).status_code in (429, 503)
        assert p.calls == 1


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_wrong_owner_is_404_before_consent_reservation_or_dispatch(mk, database, route):
    p = RecordingProvider()
    with clock.freeze(NOW):
        c = mk(model_client=p, ai_user_requests_per_minute=1, ai_monthly_token_cap=1)
        alice, bob = Api(c, "alice"), Api(c, "bob")
        a_trip, a_draft = setup_trip(alice)
        b_trip, b_draft = setup_trip(bob)
        assert grant(alice, a_trip).status_code == 201  # the trip itself is consented ...
        assert grant(bob, b_trip).status_code == 201  # ... and so is the attacker on his own trip
        for _ in range(3):
            r = ROUTES[route](bob, a_trip, a_draft)
            assert r.status_code == 404 and r.json()["detail"]["code"] == "TRIP_NOT_FOUND"
            # bob's own draft id under alice's trip id: still 404, never a cross-trip version.
            r = ROUTES[route](bob, a_trip, b_draft)
            assert r.status_code == 404
        assert p.calls == 0 and usage(database) == []
        assert ROUTES[route](bob, b_trip, b_draft).status_code in (200, 201)  # bob's own caps untouched
        assert [u.user_id for u in usage(database)] == ["bob"]


def test_disabled_server_with_valid_grants_reserves_nothing(mk, database):
    p = RecordingProvider()
    on = Api(mk(model_client=p), "alice")
    trip, d = setup_trip(on)
    assert grant(on, trip).status_code == 201
    off = Api(mk(ai_provider="disabled"), "alice")
    for route in ROUTES.values():
        r = route(off, trip, d)
        assert r.status_code == 503 and r.json()["detail"]["reason"] == "disabled"
    assert p.calls == 0 and usage(database) == []


# =====================================================================================================================
# 3. The mock and the disabled provider make no outbound network attempt
# =====================================================================================================================
class NetGuard:
    """Refuses and records every outbound connection or DNS lookup through the stdlib.

    `allowed` holds the (host, port) of the test database when it is PostgreSQL: the API itself must reach it, and
    that is the only exemption. SQLite needs none."""

    def __init__(self, allowed: set[tuple[str, int]]) -> None:
        self.allowed = allowed
        self.attempts: list[str] = []

    def _ok(self, host: Any, port: Any = None) -> bool:
        return any(host == h and (port is None or port == p) for h, p in self.allowed)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        guard = self
        real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
        real_create, real_gai = socket.create_connection, socket.getaddrinfo

        def refuse(what: str, target: Any) -> OSError:
            guard.attempts.append(f"{what}:{target!r}")
            return OSError(f"QA network guard: {what} refused")

        def connect(sock, address):  # type: ignore[no-untyped-def]
            if isinstance(address, tuple) and guard._ok(address[0], address[1]):
                return real_connect(sock, address)
            raise refuse("socket.connect", address)

        def connect_ex(sock, address):  # type: ignore[no-untyped-def]
            if isinstance(address, tuple) and guard._ok(address[0], address[1]):
                return real_connect_ex(sock, address)
            raise refuse("socket.connect_ex", address)

        def create_connection(address, *a, **kw):  # type: ignore[no-untyped-def]
            if guard._ok(address[0], address[1]):
                return real_create(address, *a, **kw)
            raise refuse("socket.create_connection", address)

        def getaddrinfo(host, port, *a, **kw):  # type: ignore[no-untyped-def]
            if guard._ok(host if not isinstance(host, bytes) else host.decode()):
                return real_gai(host, port, *a, **kw)
            raise refuse("socket.getaddrinfo", (host, port))

        def http_connect(conn):  # type: ignore[no-untyped-def]
            raise refuse("http.client.connect", (conn.host, conn.port))

        def urlopen(url, *a, **kw):  # type: ignore[no-untyped-def]
            raise refuse("urllib.urlopen", url if isinstance(url, str) else getattr(url, "full_url", url))

        monkeypatch.setattr(socket.socket, "connect", connect)
        monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
        monkeypatch.setattr(socket, "create_connection", create_connection)
        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        monkeypatch.setattr(http.client.HTTPConnection, "connect", http_connect)
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    def self_check(self) -> None:
        """The guard is live (not vacuous): a TEST-NET connection is refused and recorded, then forgotten."""
        before = len(self.attempts)
        with pytest.raises(OSError, match="QA network guard"):
            socket.create_connection(("192.0.2.1", 443), timeout=0.01)
        with pytest.raises(OSError, match="QA network guard"):
            urllib.request.urlopen("https://api.example.invalid/v1/complete")
        assert len(self.attempts) == before + 2
        del self.attempts[before:]


def _db_endpoint(database) -> set[tuple[str, int]]:
    url = urlsplit(str(database.engine.url).replace("postgresql+psycopg", "postgresql"))
    if url.scheme.startswith("postgresql"):
        return {(url.hostname or "localhost", url.port or 5432)}
    return set()


def test_registry_mock_provider_never_opens_a_socket(monkeypatch):
    """No database, no exemption: the registered mock's complete() under a strict guard."""
    guard = NetGuard(set())
    provider = build_provider(Settings(app_env="test", database_url="sqlite://", auth_mode="dev", ai_provider="mock"))
    assert provider is not None and provider.provider_id == "mock"
    it = Itinerary.model_validate(
        {
            "start_date": "2026-10-22",
            "end_date": "2026-10-22",
            "days": [
                {
                    "date": "2026-10-22",
                    "day_index": 2,
                    "stops": [{"stop_key": "s1", "place_name": "Hoover Dam", "added_by": "import"}],
                }
            ],
        }
    )
    guard.install(monkeypatch)
    guard.self_check()
    reply = ai.call_model(provider, ai.build_request(it, ASK, None, timeout_s=20))
    assert json.loads(reply.text)["ops"] == [{"op": "remove_stop", "stop_key": "s1"}]
    assert guard.attempts == []


@pytest.mark.parametrize("ai_provider", ["mock", "disabled"])
def test_ai_routes_make_no_outbound_request_with_mock_or_disabled(mk, database, monkeypatch, ai_provider):
    """AI_PROVIDER from the registry (no injected client). The whole AI surface runs under the guard."""
    on = Api(mk(), "alice")  # registry mock, to prepare a consented trip
    trip, d = setup_trip(on)
    assert grant(on, trip).status_code == 201
    api = Api(mk(ai_provider=ai_provider), "alice")
    guard = NetGuard(_db_endpoint(database))
    guard.install(monkeypatch)
    guard.self_check()
    statuses = [
        api.get("/v1/meta/ai").status_code,
        api.get("/v1/meta/consent-texts").status_code,
        api.get(f"{T(trip)}/consents").status_code,
        grant(api, trip, "share_profiles_with_ai").status_code,
        ask(api, trip, d).status_code,
        assist(api, trip, d).status_code,
        ask(api, trip, d, text="let's skip Valley of Fire State Park").status_code,
    ]
    assert guard.attempts == [], guard.attempts
    if ai_provider == "mock":
        assert statuses == [200, 200, 200, 201, 201, 200, 201]
        assert [u.provider_id for u in usage(database)] == ["mock"] * 3
    else:
        assert statuses == [200, 200, 200, 503, 503, 503, 503]
        assert usage(database) == []


# =====================================================================================================================
# 4. Payload minimisation
# =====================================================================================================================
OWNER = "qa-owner-sentinel-7781"
SENTINELS = {
    # bookings ("fixed" entries) incl. confirmation numbers / PNRs
    "QACONF7Q2X",
    "QAPNR8K3M",
    "QATOUR4471",
    "flight",
    "15:00",
    "22:00",
    "08:30",
    # day notes, overnight labels, unmapped import fields, source and title
    "QA-DAYNOTE-SENTINEL",
    "QA-OVERNIGHT-SENTINEL",
    "QA-EXTRA-REF-5531",
    "QA-TOPCONF-ZX81",
    "QA-SOURCE-SENTINEL",
    "QA-TITLE-SENTINEL",
    "screenshot_weekday",
    # draft edits made by the user: notes, overnight, times
    "QA-STOPNOTE-HTL99821",
    "QA-DAYNOTE-OPS-55210",
    "QA-OVN-OPS-ZZ41",
    "21:45",
    # private reservation import (stored masked) and its address/provider ids
    "QARESCONF12345678",
    "****5678",
    "QA-STREET-SENTINEL",
    "QA-PPID-0091",
    "QA-RES-PROPERTY",
    # traveler profiles
    "QA-PROF-LABEL",
    "QA-PROF-MOBILITY",
    "QA-PROF-ALLERGY",
    "QA-PROF-DIET",
    "QA-PROF-SPECIES",
    "travelers",
    # identity
    OWNER,
}
PROFILE_SHARED = {"QA-PROF-LABEL", "QA-PROF-MOBILITY", "travelers"}  # allowed with share_profiles_with_ai only


def _sentinel_import() -> str:
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    raw["trip_id"] = "QA-TITLE-SENTINEL"
    raw["source"] = "QA-SOURCE-SENTINEL"
    raw["confirmation"] = "QA-TOPCONF-ZX81"
    raw["days"][0]["fixed"] = ["15:00 arrival flight conf QACONF7Q2X (user-provided)"]
    raw["days"][0]["notes"] = "QA-DAYNOTE-SENTINEL hotel conf ****7Q2X"
    raw["days"][0]["booking_ref"] = "QA-EXTRA-REF-5531"
    raw["days"][3]["overnight"] = "QA-OVERNIGHT-SENTINEL Alexis"
    raw["days"][6]["fixed"] = [
        "08:30 tour reporting time ref QATOUR4471 (user-provided)",
        "22:00 flight PNR QAPNR8K3M (user-provided)",
    ]
    return json.dumps(raw)


def _sentinel_trip(api: Api) -> tuple[dict[str, Any], dict[str, Any]]:
    r = api.post("/v1/trips/import", json={"source_label": "QA-LABEL-SOURCE", "payload_text": _sentinel_import()})
    assert r.status_code == 201, r.text
    trip = r.json()
    r = api.post(f"{T(trip)}/versions", json={"base_version_id": trip["imported_version_id"]})
    assert r.status_code == 201, r.text
    d = r.json()
    content = api.get(f"{T(trip)}/versions/{d['id']}").json()["content"]
    first_stop = content["days"][0]["stops"][0]["stop_key"]
    ops = [
        {"op": "set_note", "stop_key": first_stop, "text": "QA-STOPNOTE-HTL99821"},
        {"op": "set_note", "day_date": "2026-10-23", "text": "QA-DAYNOTE-OPS-55210"},
        {"op": "set_overnight", "day_date": "2026-10-26", "label": "QA-OVN-OPS-ZZ41 Rodeway"},
        {"op": "set_time", "stop_key": first_stop, "planned_local_time": "21:45"},
    ]
    r = api.post(f"{T(trip)}/versions/{d['id']}/ops", json={"expected_revision": d["revision"], "ops": ops})
    assert r.status_code == 200, r.text
    d = r.json()["version"]
    r = api.post(
        f"{T(trip)}/reservations",
        json={
            "property_name": "QA-RES-PROPERTY Rodeway Inn",
            "street": "QA-STREET-SENTINEL 643 Lake Powell Blvd",
            "locality": "Page",
            "region_code": "AZ",
            "provider": "qa-ota",
            "provider_property_id": "QA-PPID-0091",
            "check_in_date": "2026-10-26",
            "confirmation_number": "QARESCONF12345678",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["confirmation_masked"] == "****5678"
    r = api.post(
        f"{T(trip)}/travelers",
        json={
            "label": "QA-PROF-LABEL",
            "age_years": 97,
            "mobility_needs": ["QA-PROF-MOBILITY"],
            "allergies": ["QA-PROF-ALLERGY"],
            "diet": ["QA-PROF-DIET"],
            "pace": "relaxed",
        },
    )
    assert r.status_code == 201, r.text
    r = api.post(f"{T(trip)}/travelers", json={"label": "QA-PET", "is_pet": True, "pet_species": "QA-PROF-SPECIES"})
    assert r.status_code == 201, r.text
    return trip, d


def _assert_minimal(prompt: str, trip: dict[str, Any], d: dict[str, Any], content: dict[str, Any], share: bool) -> None:
    data = json.loads(prompt)
    expected_keys = {"instructions", "days", "itinerary_stops", "user_request"} | ({"travelers"} if share else set())
    assert set(data) == expected_keys
    assert all(set(day) == {"day", "date"} for day in data["days"])
    assert all(set(s) == {"day", "date", "stop_key", "place"} for s in data["itinerary_stops"])
    names = {s["place_name"] for day in content["days"] for s in day["stops"]}
    assert {s["place"] for s in data["itinerary_stops"]} <= names
    assert data["user_request"] == ASK
    allowed = PROFILE_SHARED if share else set()
    leaked = sorted(tok for tok in SENTINELS - allowed if tok in prompt)
    assert leaked == [], leaked
    for private in (trip["id"], d["id"], "97", "age_years", "allergies", "diet", "pet_species", "booking_ids"):
        assert private not in prompt, private
    if share:
        assert all(set(t) == {"label", "is_pet", "mobility_needs", "pace"} for t in data["travelers"])


def test_prompt_carries_only_consented_fields_never_bookings_notes_reservations_or_identity(mk, database):
    p = RecordingProvider()
    api = Api(mk(model_client=p), OWNER)
    trip, d = _sentinel_trip(api)
    content = api.get(f"{T(trip)}/versions/{d['id']}").json()["content"]
    assert grant(api, trip).status_code == 201
    assert ask(api, trip, d).status_code == 201
    assert grant(api, trip, "share_profiles_with_ai").status_code == 201
    assert assist(api, trip, d).status_code == 200
    first, second = p.requests
    _assert_minimal(first.prompt, trip, d, content, share=False)
    _assert_minimal(second.prompt, trip, d, content, share=True)
    assert "QA-PROF-MOBILITY" in second.prompt  # the consented field does flow (the test is not vacuous)
    assert first.purpose == second.purpose == "edit_proposal"
    # The usage rows hold counts only, never prompt material.
    for row in usage(database):
        assert not ({row.provider_id, row.model_id, row.status} & SENTINELS)


def test_share_profiles_does_not_survive_a_provider_switch(mk, database):
    mock_p, vendor_p = RecordingProvider(), VendorProvider()
    a = Api(mk(model_client=mock_p), "alice")
    trip, d = setup_trip(a)
    a.post(f"{T(trip)}/travelers", json={"label": "QA-SW-LABEL", "mobility_needs": ["QA-SW-MOB"]})
    assert grant(a, trip).status_code == 201 and grant(a, trip, "share_profiles_with_ai").status_code == 201
    assert ask(a, trip, d).status_code == 201 and "QA-SW-MOB" in mock_p.requests[-1].prompt
    b = Api(mk(model_client=vendor_p), "alice")
    assert grant(b, trip, texts=VENDOR_TEXTS).status_code == 201  # ai_edit_proposals only, under the vendor
    assert ask(b, trip, d).status_code == 201
    assert (
        "travelers" not in json.loads(vendor_p.requests[-1].prompt) and "QA-SW-MOB" not in vendor_p.requests[-1].prompt
    )
    # Switching back: the vendor grant superseded the mock grants, so the mock gets nothing.
    n = mock_p.calls
    r = ask(a, trip, d)
    assert r.status_code == 403 and mock_p.calls == n


def test_oidc_identity_and_email_never_reach_the_prompt(mk, database):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = {**RSAAlgorithm.to_jwk(key.public_key(), as_dict=True), "kid": "qa-int-1", "alg": "RS256", "use": "sig"}
    iss, aud, sub = "https://issuer.qa.invalid/", "trip-api", "qa-sub-sentinel-4410"
    email = "qa.sentinel.person@example.invalid"
    with clock.freeze(NOW):
        verifier = OIDCTokenVerifier(iss, aud, ("RS256",), 60, lambda: {"keys": [jwk]}, clock=lambda: NOW)
        ts = int(NOW.timestamp())
        claims = {"iss": iss, "aud": aud, "sub": sub, "iat": ts, "exp": ts + 600, "email": email, "name": "QA Name"}
        token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "qa-int-1"})
        p = RecordingProvider()
        c = mk(
            model_client=p,
            token_verifier=verifier,
            auth_mode="oidc",
            oidc_issuer=iss,
            oidc_audience=aud,
            oidc_jwks_url="https://issuer.qa.invalid/jwks",
        )

        class Bearer(Api):
            def _headers(self, k: str | None) -> dict[str, str]:
                return {"Authorization": f"Bearer {token}", "Idempotency-Key": k or f"qa-int-{next(_keys):08d}"}

            def get(self, path: str, **kw: Any):
                return self.client.get(path, headers={"Authorization": f"Bearer {token}"}, **kw)

        api = Bearer(c, "unused")
        trip, d = setup_trip(api)
        assert grant(api, trip).status_code == 201
        assert ask(api, trip, d).status_code == 201
    [req] = p.requests
    uid = oidc_user_id(iss, sub)
    for private in (email, "example.invalid", sub, uid, iss, "QA Name", token, "issuer"):
        assert private not in req.prompt, private
    assert [u.user_id for u in usage(database)] == [uid]


# =====================================================================================================================
# 5. Usage-cap concurrency over the HTTP routes
# =====================================================================================================================
def test_one_user_eight_concurrent_requests_exactly_rpm_reach_the_provider(mk, database):
    p = RecordingProvider()
    with clock.freeze(NOW):
        api = Api(mk(model_client=p, ai_user_requests_per_minute=3), "alice")
        trip, d = setup_trip(api)
        assert grant(api, trip).status_code == 201
        results = run_concurrently([lambda: ask(api, trip, d) for _ in range(8)])
    assert status_counts(results) == {201: 3, 429: 5}, [getattr(r, "text", r) for r in results]
    assert p.calls == 3
    assert [u.status for u in usage(database)] == ["ok"] * 3
    for r in results:
        if r.status_code == 429:
            assert r.json()["detail"]["code"] == "AI_RATE_LIMITED"
            assert r.headers["Retry-After"] == "60" and r.json()["detail"]["retry_after_s"] == 60


def test_failed_calls_count_for_the_rate_limit_concurrently_and_a_retry_after_an_error_is_counted(mk, database):
    p = RecordingProvider()

    def down(_req: LLMRequest) -> None:
        raise LLMUnavailableError("upstream down")

    p.behaviour = down
    with clock.freeze(NOW) as f:
        api = Api(mk(model_client=p, ai_user_requests_per_minute=3), "alice")
        trip, d = setup_trip(api)
        assert grant(api, trip).status_code == 201
        results = run_concurrently([lambda: ask(api, trip, d) for _ in range(8)])
        assert status_counts(results) == {503: 3, 429: 5}, [getattr(r, "text", r) for r in results]
        assert all(r.json()["detail"]["reason"] == "provider_unavailable" for r in results if r.status_code == 503)
        assert p.calls == 3 and [u.status for u in usage(database)] == ["error"] * 3
        # Hammering after the outage is still limited by the failed calls.
        assert ask(api, trip, d).status_code == 429 and p.calls == 3
        f.move_to(NOW + timedelta(seconds=60))
        p.behaviour = None
        assert ask(api, trip, d).status_code == 201
        p.behaviour = down
        assert ask(api, trip, d).status_code == 503  # a retry that errors again is counted too
    assert p.calls == 5
    assert sorted(u.status for u in usage(database)) == ["error", "error", "error", "error", "ok"]


def _max_passes(cap: int, size: int, max_in_flight: int) -> int:
    """Upper bound on calls that can pass the budget check when every call settles at `size` tokens and an unsettled
    call counts 1 (budget.py). At the last passing check, s settled and f in-flight calls satisfy s*size + f < cap
    and f <= max_in_flight - 1; that call is call number s + f + 1."""
    return max(((cap - 1 - f) // size) + f + 1 for f in range(min(max_in_flight, cap)))


def test_many_users_concurrently_never_pass_more_calls_than_the_budget_rule_allows(mk, database, monkeypatch):
    cap, size, n = 25, 10, 12
    p = RecordingProvider(5, 5)
    in_flight = {"now": 0, "max": 0}
    lock = threading.Lock()
    real_reserve, real_settle = budget.reserve, budget.settle

    def reserve(*a: Any, **kw: Any) -> str:
        with lock:  # counted from before the reservation commits: an over-estimate, safe for an upper bound
            in_flight["now"] += 1
            in_flight["max"] = max(in_flight["max"], in_flight["now"])
        try:
            return real_reserve(*a, **kw)
        except Exception:
            with lock:
                in_flight["now"] -= 1
            raise

    def settle(*a: Any, **kw: Any) -> None:
        try:
            real_settle(*a, **kw)
        finally:
            with lock:
                in_flight["now"] -= 1

    monkeypatch.setattr(budget, "reserve", reserve)
    monkeypatch.setattr(budget, "settle", settle)
    with clock.freeze(NOW):
        c = mk(model_client=p, ai_monthly_token_cap=cap, ai_user_requests_per_minute=100)
        users = [Api(c, f"user{i:02d}") for i in range(n)]
        setups = [setup_trip(u) for u in users]
        for u, (trip, _) in zip(users, setups, strict=True):
            assert grant(u, trip).status_code == 201
        results = run_concurrently([lambda u=u, s=s: ask(u, s[0], s[1]) for u, s in zip(users, setups, strict=True)])
        counts = status_counts(results)
        passed = counts.get(201, 0)
        assert set(counts) <= {201, 503}, counts
        assert all(r.json()["detail"]["reason"] == "budget_exhausted" for r in results if r.status_code == 503)
        assert passed >= -(-cap // size)  # concurrency can only let more through, never fewer
        assert passed <= _max_passes(cap, size, in_flight["max"]), (passed, in_flight)
        assert p.calls == passed and len(usage(database)) == passed
        assert used_tokens(database) == passed * size
        # Once everything settled the cap is reached: everybody, including a fresh user, is refused.
        fresh = Api(c, "late-user")
        ft, fd = setup_trip(fresh)
        assert grant(fresh, ft).status_code == 201
        r = ask(fresh, ft, fd)
        assert r.status_code == 503 and r.json()["detail"]["reason"] == "budget_exhausted"
        assert p.calls == passed


def _all_in_flight_at_once(mk, database, cap: int, n: int, parties: int | None = None) -> tuple[dict[Any, int], int]:
    """n users ask at once; the provider holds every call until `parties` (default `cap`) calls are inside it."""
    p = RecordingProvider(5, 5)
    gate = threading.Barrier(parties or cap, timeout=20)

    def hold(_req: LLMRequest) -> None:
        try:
            gate.wait()
        except threading.BrokenBarrierError:
            pass

    p.behaviour = hold
    with clock.freeze(NOW):
        c = mk(model_client=p, ai_monthly_token_cap=cap, ai_user_requests_per_minute=100)
        users = [Api(c, f"burst{i:02d}") for i in range(n)]
        setups = [setup_trip(u) for u in users]
        for u, (trip, _) in zip(users, setups, strict=True):
            assert grant(u, trip).status_code == 201
        results = run_concurrently([lambda u=u, s=s: ask(u, s[0], s[1]) for u, s in zip(users, setups, strict=True)])
    return status_counts(results), used_tokens(database)


def test_in_flight_calls_count_at_their_maximum_so_only_one_call_fits_a_small_cap(mk, database):
    """An unsettled reservation counts at its maximum (prompt estimate + output limit), so with a cap of 3 tokens one
    call passes and every other concurrent caller is refused while it is in flight."""
    counts, used = _all_in_flight_at_once(mk, database, cap=3, n=8, parties=1)
    assert counts == {201: 1, 503: 7}, counts
    assert used == 10


# Was test_BUG_ (budget.py counted an in-flight call as 1 token, so N concurrent calls all passed while used + N < cap
# and the cap was overshot by about N calls). Fixed in WP-PROVIDERS-INTEGRATION: in-flight calls count at their
# maximum, so the documented bound holds: the cap is overshot by at most one call's own size.
def test_concurrent_calls_overshoot_the_monthly_cap_by_at_most_one_call(mk, database):
    cap, size = 3, 10
    counts, used = _all_in_flight_at_once(mk, database, cap=cap, n=8, parties=1)
    assert counts.get(201, 0) >= 1
    assert used <= cap - 1 + size, f"monthly cap {cap} overshot to {used} tokens by {counts.get(201)} concurrent calls"


# =====================================================================================================================
# 6. Provider-specific accounting; one global monthly budget across providers
# =====================================================================================================================
def test_usage_rows_name_the_provider_and_model_that_actually_ran(mk, database):
    vendor = VendorProvider(7, 3, reply_model_id="qa-vendor-model-2026-10-snapshot")
    b = Api(mk(model_client=vendor), "alice")
    trip, d = setup_trip(b)
    assert grant(b, trip, texts=VENDOR_TEXTS).status_code == 201
    assert ask(b, trip, d).status_code == 201

    def down(_req: LLMRequest) -> None:
        raise LLMUnavailableError("down")

    vendor.behaviour = down
    assert ask(b, trip, d).status_code == 503
    legacy = Api(mk(model_client=ai.MockModelClient()), "alice")  # legacy text client: mock identity
    assert grant(legacy, trip).status_code == 201
    assert ask(legacy, trip, d).status_code == 201
    rows = usage(database)
    got = sorted((u.provider_id, u.model_id, u.status, u.usage_source) for u in rows)
    assert got == [
        # the legacy text client runs under the mock identity; its usage is estimated
        ("mock", "mock-llm-1", "ok", "estimated"),
        # error: nothing reported, so the provider's configured model id
        ("qa-vendor", "qa-vendor-model", "error", None),
        # ok: the model id the provider reported for this response
        ("qa-vendor", "qa-vendor-model-2026-10-snapshot", "ok", "reported"),
    ]
    tokens = {(u.provider_id, u.status): (u.input_tokens, u.output_tokens) for u in rows}
    assert tokens[("qa-vendor", "ok")] == (7, 3) and tokens[("qa-vendor", "error")] == (0, 0)
    assert all(n > 0 for n in tokens[("mock", "ok")])


def test_monthly_budget_is_global_across_providers_and_users_and_rate_limit_is_per_user(mk, database):
    """budget.py: the monthly budget is "the sum of input+output tokens of all users' calls" (no provider filter), and
    the per-user rate limit counts the user's calls under any provider."""
    mock_p, vendor_p = RecordingProvider(5, 5), VendorProvider(5, 5)
    with clock.freeze(NOW) as f:
        a = mk(model_client=mock_p, ai_monthly_token_cap=35, ai_user_requests_per_minute=2)
        b = mk(model_client=vendor_p, ai_monthly_token_cap=35, ai_user_requests_per_minute=2)
        alice_a, alice_b, bob_b = Api(a, "alice"), Api(b, "alice"), Api(b, "bob")
        trip, d = setup_trip(alice_a)
        btrip, bd = setup_trip(bob_b)
        assert grant(alice_a, trip).status_code == 201
        assert ask(alice_a, trip, d).status_code == 201  # mock: 10
        assert grant(alice_b, trip, texts=VENDOR_TEXTS).status_code == 201
        assert ask(alice_b, trip, d).status_code == 201  # vendor: 20
        # alice's rate window holds one mock and one vendor call: the switch did not reset it.
        r = ask(alice_b, trip, d)
        assert r.status_code == 429, r.text
        assert grant(bob_b, btrip, texts=VENDOR_TEXTS).status_code == 201
        assert ask(bob_b, btrip, bd).status_code == 201  # vendor: 30 < 35 before the call
        f.move_to(NOW + timedelta(seconds=61))
        r = ask(alice_b, trip, d)  # 30 used of 35 -> passes, overshoots to 40
        assert r.status_code == 201
        for c, api, t, dd in ((a, Api(a, "carol"), None, None), (b, bob_b, btrip, bd)):
            assert c.get("/v1/meta/ai").json()["status"] == "budget_exhausted"
            if t is not None:
                r = ask(api, t, dd)
                assert r.status_code == 503 and r.json()["detail"]["reason"] == "budget_exhausted"
    assert used_tokens(database) == 40
    assert sorted(u.provider_id for u in usage(database)) == ["mock", "qa-vendor", "qa-vendor", "qa-vendor"]


# =====================================================================================================================
# 7. Clear limit states, no cross-user leakage
# =====================================================================================================================
META_KEYS = {"status", "provider_id", "display_name", "message"}


def test_meta_ai_is_user_independent_and_carries_no_counts(mk, database):
    p = RecordingProvider(5, 5)
    with clock.freeze(NOW):
        c = mk(model_client=p, ai_monthly_token_cap=20, ai_user_requests_per_minute=1)
        alice, bob = Api(c, "alice"), Api(c, "bob")
        anon = c.get("/v1/meta/ai")
        assert anon.status_code == 200 and anon.json() == {
            "status": "available",
            "provider_id": "mock",
            "display_name": ai.MOCK_DISPLAY_NAME,
            "message": None,
        }
        trip, d = setup_trip(alice)
        assert grant(alice, trip).status_code == 201
        assert ask(alice, trip, d).status_code == 201
        assert ask(alice, trip, d).status_code == 429  # alice is rate limited ...
        views = [alice.get("/v1/meta/ai").json(), bob.get("/v1/meta/ai").json(), c.get("/v1/meta/ai").json()]
        assert views == [anon.json()] * 3  # ... which the public status never reveals
        bt, bd = setup_trip(bob)
        assert grant(bob, bt).status_code == 201
        assert ask(bob, bt, bd).status_code == 201  # 20 used: cap reached
        exhausted = {
            "status": "budget_exhausted",
            "provider_id": "mock",
            "display_name": ai.MOCK_DISPLAY_NAME,
            "message": budget.BUDGET_EXHAUSTED_MESSAGE,
        }
        for view in (alice.get("/v1/meta/ai"), bob.get("/v1/meta/ai"), c.get("/v1/meta/ai")):
            assert view.json() == exhausted and set(view.json()) == META_KEYS
            assert "20" not in view.text and "alice" not in view.text and "bob" not in view.text
    off = mk(ai_provider="disabled")
    assert off.get("/v1/meta/ai").json() == {
        "status": "disabled",
        "provider_id": None,
        "display_name": None,
        "message": budget.DISABLED_MESSAGE,
    }


def test_429_and_503_bodies_are_exact_and_retry_after_is_computed_from_the_callers_own_calls(mk, database):
    p = RecordingProvider(5, 5)
    t0 = NOW
    with clock.freeze(t0) as f:
        c = mk(model_client=p, ai_monthly_token_cap=40, ai_user_requests_per_minute=1)
        alice, bob = Api(c, "alice"), Api(c, "bob")
        at, ad = setup_trip(alice)
        bt, bd = setup_trip(bob)
        assert grant(alice, at).status_code == 201 and grant(bob, bt).status_code == 201
        assert ask(alice, at, ad).status_code == 201  # alice at t0
        f.move_to(t0 + timedelta(seconds=40))
        assert ask(bob, bt, bd).status_code == 201  # bob at t0+40
        f.move_to(t0 + timedelta(seconds=45))
        ra, rb = ask(alice, at, ad), ask(bob, bt, bd)
        for r, expected in ((ra, 15), (rb, 55)):  # each from the caller's own oldest call, never the other's
            assert r.status_code == 429
            assert r.json() == {
                "detail": {"code": "AI_RATE_LIMITED", "message": budget.RATE_LIMITED_MESSAGE, "retry_after_s": expected}
            }
            assert r.headers["Retry-After"] == str(expected)
        f.move_to(t0 + timedelta(seconds=120))
        assert ask(alice, at, ad).status_code == 201  # 30 used
        assert ask(bob, bt, bd).status_code == 201  # 40 used: cap reached
        f.move_to(t0 + timedelta(seconds=240))
        for api, t, dd in ((alice, at, ad), (bob, bt, bd)):
            r = ask(api, t, dd)
            assert r.status_code == 503
            assert r.json() == {
                "detail": {
                    "code": "AI_PROPOSER_UNAVAILABLE",
                    "message": budget.BUDGET_EXHAUSTED_MESSAGE,
                    "reason": "budget_exhausted",
                }
            }
            assert "Retry-After" not in r.headers  # a monthly cap has no meaningful retry time
            assert "40" not in r.text and "alice" not in r.text and "bob" not in r.text
    off = Api(mk(ai_provider="disabled"), "alice")
    r = ask(off, at, ad)
    assert r.status_code == 503 and r.json() == {
        "detail": {"code": "AI_PROPOSER_UNAVAILABLE", "message": budget.DISABLED_MESSAGE, "reason": "disabled"}
    }
    assert p.calls == 4
