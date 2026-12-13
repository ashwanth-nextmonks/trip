"""QA (adversarial): GET /v1/trips/{trip_id}/status and trip tombstones (WP-OFFLINE backend).

The mobile app removes an offline copy only on a 200 `state: "deleted"` for that exact trip id from the same server
identity, so the server must never answer "deleted" (or "active") for anything except the caller's own trip, must not
let the status route change state, must answer every other case with the one indistinguishable 404, and must keep
tombstones exactly for the retention window. Trip ids are server-generated (uuid4), so "delete then recreate the
same id" is not reachable through the API and is not tested."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import pytest
from sqlalchemy import func, select

from app import clock
from app.models import Trip, TripTombstone
from app.retention import TOMBSTONE_TTL, purge_expired
from tests.conftest import Api

from ._util import T, import_fixture

NOT_FOUND = {"detail": {"code": "TRIP_NOT_FOUND", "message": "Trip not found"}}


def status(api: Api, trip_id: str):
    return api.get(f"{T(quote(trip_id, safe=''))}/status")


def counts(database) -> tuple[int, int]:
    with database.sessionmaker() as s:
        return (
            s.scalar(select(func.count()).select_from(Trip)) or 0,
            s.scalar(select(func.count()).select_from(TripTombstone)) or 0,
        )


def snapshot(r) -> tuple[int, bytes, list[tuple[str, str]]]:
    """Everything a client could observe about a response."""
    return r.status_code, r.content, sorted((k.lower(), v) for k, v in r.headers.items())


# --- hostile trip ids -----------------------------------------------------------------------------
HOSTILE_IDS = [
    "' OR '1'='1",
    "1; DROP TABLE trips;--",
    "%",
    "_",
    "*",
    '"; SELECT pg_sleep(5); --',
    "x" * 5000,
    "\U0001f3dc️-trip-é",
    "İstanbul",  # dotted capital I: case-folding traps
    " ",
    "null",
    "00000000-0000-4000-8000-000000000000",
]


@pytest.mark.parametrize("trip_id", HOSTILE_IDS, ids=lambda s: repr(s[:24]))
def test_hostile_trip_id_is_the_plain_404_and_changes_nothing(api, imported, database, trip_id):
    before = counts(database)
    r = status(api, trip_id)
    assert r.status_code == 404, r.text
    assert r.json() == NOT_FOUND
    assert r.headers["cache-control"] == "no-store"
    assert counts(database) == before
    assert status(api, imported["id"]).json()["state"] == "active"


@pytest.mark.parametrize("trip_id", ["%", "_", "' OR '1'='1"])
def test_wildcard_and_injection_ids_do_not_match_a_real_tombstone(api, imported, database, trip_id):
    assert api.delete(T(imported["id"])).status_code == 204
    r = status(api, trip_id)
    assert r.status_code == 404 and r.json() == NOT_FOUND


@pytest.mark.parametrize("suffix", ["%2Fx", "/..", "%2F.."])
def test_path_tricks_around_a_tombstoned_id_never_reach_a_status_answer(api, imported, suffix):
    """Dot segments / encoded slashes may be routed elsewhere (a plain 404 without our code, which the app treats as
    'could not find out'); they must never produce a 200 status answer."""
    assert api.delete(T(imported["id"])).status_code == 204
    r = api.get(f"/v1/trips/{imported['id']}{suffix}/status")
    assert r.status_code == 404
    assert "deleted" not in r.text and "server_instance_id" not in r.text


def test_dot_dot_trip_id_is_never_a_status_answer(api, imported):
    r = api.get("/v1/trips/../status")  # the client collapses the dot segment: not our route, still no answer
    assert r.status_code == 404
    assert "server_instance_id" not in r.text


@pytest.mark.parametrize(
    "variant",
    [
        lambda i: i.upper(),
        lambda i: f" {i}",
        lambda i: f"{i} ",
        lambda i: i.replace("-", ""),
        lambda i: "{" + i + "}",
        lambda i: i[:-1],
        lambda i: i + "0",
    ],
    ids=["upper", "lead-space", "trail-space", "no-dashes", "braced", "truncated", "extended"],
)
def test_lookalike_of_a_tombstoned_id_is_404_not_deleted(api, imported, variant):
    assert api.delete(T(imported["id"])).status_code == 204
    assert status(api, imported["id"]).json()["state"] == "deleted"
    r = status(api, variant(imported["id"]))
    assert r.status_code == 404 and r.json() == NOT_FOUND


@pytest.mark.parametrize("variant", [str.upper, lambda i: f"{i} "], ids=["upper", "trail-space"])
def test_lookalike_of_an_active_id_is_404_not_active(api, imported, variant):
    r = status(api, variant(imported["id"]))
    assert r.status_code == 404 and r.json() == NOT_FOUND


# --- indistinguishable 404 ------------------------------------------------------------------------
def test_other_users_tombstone_is_byte_identical_to_unknown_id(api, other_api, imported):
    assert api.delete(T(imported["id"])).status_code == 204
    theirs = status(other_api, imported["id"])
    unknown = status(other_api, "00000000-0000-4000-8000-00000000abcd")
    assert theirs.status_code == 404
    assert snapshot(theirs) == snapshot(unknown)


def test_other_users_active_trip_is_byte_identical_to_unknown_id(api, other_api, imported):
    theirs = status(other_api, imported["id"])
    unknown = status(other_api, "00000000-0000-4000-8000-00000000abcd")
    assert snapshot(theirs) == snapshot(unknown)


def test_user_id_differing_only_in_case_does_not_see_the_tombstone(client, api, imported):
    assert api.delete(T(imported["id"])).status_code == 204
    shout = Api(client, "ALICE")
    r = status(shout, imported["id"])
    assert snapshot(r) == snapshot(status(shout, "00000000-0000-4000-8000-00000000abcd"))


def test_erased_users_tombstone_is_byte_identical_to_unknown_id(api, imported):
    assert api.delete(T(imported["id"])).status_code == 204
    assert api.delete("/v1/me").status_code == 204
    assert snapshot(status(api, imported["id"])) == snapshot(status(api, "00000000-0000-4000-8000-00000000abcd"))


# --- the status route is read-only ---------------------------------------------------------------
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_status_route_accepts_no_writes_and_never_deletes_the_trip(client, api, imported, database, method):
    before = counts(database)
    r = client.request(
        method, f"{T(imported['id'])}/status", headers={"X-Dev-User": "alice", "Idempotency-Key": "qa-key-0001"}
    )
    assert r.status_code == 405, r.text
    assert counts(database) == before
    assert status(api, imported["id"]).json()["state"] == "active"


def test_many_status_calls_change_nothing_and_keep_deleted_at_stable(api, imported, database):
    assert api.delete(T(imported["id"])).status_code == 204
    before = counts(database)
    answers = {status(api, imported["id"]).json()["deleted_at"] for _ in range(5)}
    assert len(answers) == 1
    assert counts(database) == before


def test_status_never_carries_trip_content(api, imported):
    assert imported["title"] not in status(api, imported["id"]).text
    assert api.delete(T(imported["id"])).status_code == 204
    r = status(api, imported["id"])
    assert imported["title"] not in r.text
    assert set(r.json()) == {"trip_id", "state", "deleted_at", "server_instance_id"}


# --- retention boundary ---------------------------------------------------------------------------
DELETE_AT = datetime(2026, 10, 27, 23, 30, 0, 123456, tzinfo=UTC)  # 10 PM-ish flight day, synthetic instant


def _delete_at_fixed_instant(api: Api, trip_id: str) -> None:
    with clock.freeze(DELETE_AT):
        assert api.delete(T(trip_id)).status_code == 204


def test_deleted_at_is_the_clock_instant_of_the_delete(api, imported):
    _delete_at_fixed_instant(api, imported["id"])
    with clock.freeze(DELETE_AT):  # status honours the 400-day window; read it inside the window on any wall date
        assert datetime.fromisoformat(status(api, imported["id"]).json()["deleted_at"]) == DELETE_AT


@pytest.mark.parametrize(
    ("offset", "purged"),
    [
        (TOMBSTONE_TTL - timedelta(microseconds=1), False),
        (TOMBSTONE_TTL, False),
        (TOMBSTONE_TTL + timedelta(microseconds=1), True),
        (TOMBSTONE_TTL + timedelta(seconds=1), True),
    ],
    ids=["400d-1us", "400d-exact", "400d+1us", "400d+1s"],
)
def test_purge_boundary_is_exactly_400_days(api, imported, database, offset, purged):
    _delete_at_fixed_instant(api, imported["id"])
    with database.sessionmaker() as s:
        result = purge_expired(s, DELETE_AT + offset)
        s.commit()
    assert result["tombstones_deleted"] == (1 if purged else 0)
    with clock.freeze(DELETE_AT + offset):  # the status answer at the same instant as the purge run
        r = status(api, imported["id"])
    if purged:
        assert r.status_code == 404 and r.json() == NOT_FOUND
    else:
        assert r.json()["state"] == "deleted"


def test_purge_only_touches_expired_tombstones(api, other_api, imported, database):
    old = imported["id"]
    _delete_at_fixed_instant(api, old)
    newer = import_fixture(other_api)["id"]
    with clock.freeze(DELETE_AT + timedelta(days=200)):
        assert other_api.delete(T(newer)).status_code == 204
    with database.sessionmaker() as s:
        assert purge_expired(s, DELETE_AT + TOMBSTONE_TTL + timedelta(days=1))["tombstones_deleted"] == 1
        s.commit()
    assert status(api, old).status_code == 404
    assert status(other_api, newer).json()["state"] == "deleted"


def test_purge_with_naive_now_is_rejected_or_consistent(api, imported, database):
    """A naive `now` must not silently shift the window by the server's UTC offset (purge before 400 days)."""
    _delete_at_fixed_instant(api, imported["id"])
    with database.sessionmaker() as s:
        try:
            n = purge_expired(s, (DELETE_AT + TOMBSTONE_TTL - timedelta(hours=1)).replace(tzinfo=None))[
                "tombstones_deleted"
            ]
        except (TypeError, ValueError):
            return
        s.rollback()
    assert n == 0


# --- under the CI fake clock ---------------------------------------------------------------------
def test_status_under_the_process_clock_including_trip_fake_now(api, imported):
    """Runs plain and with TRIP_FAKE_NOW=2027-06-01T12:00:00Z (CI): deleted_at follows app.clock, not wall time."""
    before = clock.utcnow()
    assert api.delete(T(imported["id"])).status_code == 204
    after = clock.utcnow()
    deleted_at = datetime.fromisoformat(status(api, imported["id"]).json()["deleted_at"])
    assert deleted_at.tzinfo is not None
    assert before - timedelta(seconds=1) <= deleted_at <= after + timedelta(seconds=1)
    fake = os.environ.get("TRIP_FAKE_NOW")
    if fake:
        assert abs(deleted_at - datetime.fromisoformat(fake)) < timedelta(hours=1)
    # Not purged by a run at the same fake "now", purged by one 400 days and a second later.
    with api.client.app.state.db.sessionmaker() as s:
        assert purge_expired(s, after)["tombstones_deleted"] == 0
        assert purge_expired(s, deleted_at + TOMBSTONE_TTL + timedelta(seconds=1))["tombstones_deleted"] == 1
        s.commit()
    assert status(api, imported["id"]).status_code == 404
