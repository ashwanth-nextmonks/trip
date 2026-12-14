"""WP-OFFLINE (backend): a positive, owner-scoped "this trip was deleted on THIS server" signal.

Deleting a trip is a hard delete, so a 404 alone cannot tell "deleted by its owner" from "never existed here",
"another user's trip" or "the server database was reset". A content-free tombstone row, written in the same
commit as the delete, plus a per-database server instance id, lets the mobile app tell these apart."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete as sa_delete
from sqlalchemy import select

from app import clock
from app.db import Base, Database
from app.main import create_app
from app.models import AuditEvent, ServerInstance, Trip, TripTombstone
from app.retention import AUDIT_TTL, TOMBSTONE_TTL, purge_expired
from app.services import server_instance_id
from tests.conftest import Api, make_settings

STATUS_KEYS = {"trip_id", "state", "deleted_at", "server_instance_id"}
NOT_FOUND = {"code": "TRIP_NOT_FOUND", "message": "Trip not found"}


def T(trip_id: str) -> str:
    return f"/v1/trips/{trip_id}"


def status(api: Api, trip_id: str):
    return api.get(f"{T(trip_id)}/status")


def import_fixture(api: Api) -> dict[str, Any]:
    r = api.post("/v1/trips/import-pilot-fixture")
    assert r.status_code == 201, r.text
    return r.json()


def assert_not_found(r) -> None:
    assert r.status_code == 404, r.text
    assert r.json() == {"detail": NOT_FOUND}
    assert r.headers["cache-control"] == "no-store"


def tombstones(database: Database) -> list[TripTombstone]:
    with database.sessionmaker() as s:
        return list(s.scalars(select(TripTombstone)))


def aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=clock.utcnow().tzinfo)


# --- status endpoint ----------------------------------------------------------------------------
def test_status_active(api, imported):
    r = status(api, imported["id"])
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert set(body) == STATUS_KEYS  # no trip content: no title, dates, bookings or travelers
    assert body["trip_id"] == imported["id"] and body["state"] == "active" and body["deleted_at"] is None
    assert body["server_instance_id"]


def test_status_deleted_after_owner_delete(api, imported, database):
    before = clock.utcnow()
    assert api.delete(T(imported["id"])).status_code == 204
    r = status(api, imported["id"])
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert set(body) == STATUS_KEYS
    assert body["trip_id"] == imported["id"] and body["state"] == "deleted"
    deleted_at = datetime.fromisoformat(body["deleted_at"])
    assert deleted_at.tzinfo is not None and deleted_at >= before - timedelta(seconds=1)
    assert imported["title"] not in r.text


def test_status_unknown_trip_is_404(api, imported):
    assert_not_found(status(api, "00000000-0000-4000-8000-000000000000"))
    assert_not_found(status(api, "not-a-uuid"))


def test_status_requires_auth_like_other_trip_routes(client, imported):
    r = client.get(f"{T(imported['id'])}/status")
    assert r.status_code == 401
    assert r.json() == client.get(T(imported["id"])).json()


def test_other_user_gets_404_for_active_and_tombstoned_trip(api, other_api, imported):
    assert_not_found(status(other_api, imported["id"]))
    assert api.delete(T(imported["id"])).status_code == 204
    assert_not_found(status(other_api, imported["id"]))
    assert status(api, imported["id"]).json()["state"] == "deleted"


def test_status_does_not_create_users(client, database, imported):
    from app.models import User

    Api(client, "nobody").get(f"{T(imported['id'])}/status")
    with database.sessionmaker() as s:
        assert s.get(User, "nobody") is None


# --- delete writes the tombstone ------------------------------------------------------------------
def test_tombstone_written_in_same_commit_as_delete(api, imported, database):
    assert tombstones(database) == []
    assert api.delete(T(imported["id"])).status_code == 204
    rows = tombstones(database)
    assert [(t.trip_id, t.owner_id) for t in rows] == [(imported["id"], "alice")]
    with database.sessionmaker() as s:
        assert s.get(Trip, imported["id"]) is None


def test_failed_delete_writes_no_tombstone(api, other_api, imported, database, monkeypatch):
    # Not the owner: nothing deleted, nothing recorded.
    assert other_api.delete(T(imported["id"])).status_code == 404
    assert tombstones(database) == []

    # The commit itself fails: the hard delete and the tombstone roll back together.
    from sqlalchemy.orm import Session

    def boom(self: Session) -> None:
        raise RuntimeError("simulated commit failure")

    monkeypatch.setattr(Session, "commit", boom)
    with TestClient(api.client.app, raise_server_exceptions=False) as c:
        assert Api(c, "alice").delete(T(imported["id"])).status_code == 500
    monkeypatch.undo()
    assert tombstones(database) == []
    assert status(api, imported["id"]).json()["state"] == "active"


def test_repeat_delete_is_idempotent(api, imported, database):
    assert api.delete(T(imported["id"])).status_code == 204
    again = api.delete(T(imported["id"]))
    assert again.status_code == 404 and again.json() == {"detail": NOT_FOUND}  # unchanged pre-existing behaviour
    assert len(tombstones(database)) == 1
    assert status(api, imported["id"]).json()["state"] == "deleted"


def trip_deleted_audits(database: Database, user: str = "alice") -> int:
    with database.sessionmaker() as s:
        return len(
            s.scalars(select(AuditEvent).where(AuditEvent.user_id == user, AuditEvent.action == "trip.deleted")).all()
        )


def test_second_delete_writes_nothing(api, imported, database):
    assert api.delete(T(imported["id"])).status_code == 204
    first = [(t.trip_id, aware(t.deleted_at)) for t in tombstones(database)]
    again = api.delete(T(imported["id"]))
    assert again.status_code == 404 and again.json() == {"detail": NOT_FOUND}
    assert [(t.trip_id, aware(t.deleted_at)) for t in tombstones(database)] == first
    assert trip_deleted_audits(database) == 1


def test_concurrent_delete_loser_gets_404_and_changes_nothing(api, imported, database, monkeypatch):
    """Two deletes of the same trip where the second read the trip before the first committed (simulated by handing
    the second request the row as it was read before the first delete; on PostgreSQL the row lock serialises them,
    on SQLite both can read it). The loser's DELETE removes no row: it must answer the plain 404, keep the first
    deleted_at and write no second trip.deleted audit event."""
    from app import services

    with database.sessionmaker() as s:
        stale = s.get(Trip, imported["id"])
    assert stale is not None
    assert api.delete(T(imported["id"])).status_code == 204
    first = [(t.trip_id, aware(t.deleted_at)) for t in tombstones(database)]
    assert trip_deleted_audits(database) == 1

    monkeypatch.setattr(services, "get_trip", lambda db, user_id, trip_id, *, lock=False: stale)
    loser = api.delete(T(imported["id"]))
    monkeypatch.undo()

    assert loser.status_code == 404 and loser.json() == {"detail": NOT_FOUND}
    assert [(t.trip_id, aware(t.deleted_at)) for t in tombstones(database)] == first
    assert trip_deleted_audits(database) == 1
    assert status(api, imported["id"]).json()["deleted_at"] == first[0][1].isoformat()


def test_tombstone_survives_restart(api, imported, database):
    assert api.delete(T(imported["id"])).status_code == 204
    first = status(api, imported["id"]).json()
    url = database.engine.url.render_as_string(hide_password=False)  # str(url) masks a password as ***
    fresh = Database(url)  # new engine and sessions on the same database
    try:
        app = create_app(make_settings(url), database=fresh)
        with TestClient(app) as c:
            again = Api(c, "alice").get(f"{T(imported['id'])}/status").json()
    finally:
        fresh.engine.dispose()
    assert again == first


# --- erasure and retention ------------------------------------------------------------------------
def test_delete_me_removes_tombstones_and_writes_none(api, other_api, imported, database):
    second = import_fixture(api)
    theirs = import_fixture(other_api)
    assert other_api.delete(T(theirs["id"])).status_code == 204
    assert api.delete(T(imported["id"])).status_code == 204
    assert api.delete("/v1/me").status_code == 204
    rows = tombstones(database)
    assert [(t.trip_id, t.owner_id) for t in rows] == [(theirs["id"], "mallory")]  # other users untouched
    assert_not_found(status(api, imported["id"]))
    assert_not_found(status(api, second["id"]))  # erased by DELETE /me, not confirmed as deleted
    assert status(other_api, theirs["id"]).json()["state"] == "deleted"


def test_tombstone_ttl_is_audit_ttl():
    assert TOMBSTONE_TTL == AUDIT_TTL == timedelta(days=400)


def test_purge_after_400_days_not_before(api, imported, database):
    assert api.delete(T(imported["id"])).status_code == 204
    with database.sessionmaker() as s:
        deleted_at = aware(s.scalars(select(TripTombstone.deleted_at)).one())
        assert purge_expired(s, deleted_at + timedelta(days=399))["tombstones_deleted"] == 0
        assert purge_expired(s, deleted_at + TOMBSTONE_TTL)["tombstones_deleted"] == 0
    assert status(api, imported["id"]).json()["state"] == "deleted"
    with database.sessionmaker() as s:
        assert purge_expired(s, deleted_at + timedelta(days=401))["tombstones_deleted"] == 1
    assert_not_found(status(api, imported["id"]))


DELETE_AT = datetime(2026, 10, 27, 23, 30, 0, 123456, tzinfo=UTC)  # synthetic instant


@pytest.mark.parametrize(
    ("offset", "visible"),
    [
        (TOMBSTONE_TTL - timedelta(microseconds=1), True),
        (TOMBSTONE_TTL, True),
        (TOMBSTONE_TTL + timedelta(microseconds=1), False),
        (TOMBSTONE_TTL + timedelta(days=30), False),
    ],
    ids=["400d-1us", "400d-exact", "400d+1us", "430d"],
)
def test_status_ignores_tombstones_past_retention_even_if_not_purged(api, imported, database, offset, visible):
    """The documented 400-day retention holds without the purge job: past it, /status answers the plain 404, at the
    same boundary as the purge (which deletes deleted_at < now - TOMBSTONE_TTL)."""
    with clock.freeze(DELETE_AT):
        assert api.delete(T(imported["id"])).status_code == 204
    with clock.freeze(DELETE_AT + offset):
        r = status(api, imported["id"])
    if visible:
        assert r.status_code == 200 and r.json()["state"] == "deleted", r.text
    else:
        assert_not_found(r)
    assert len(tombstones(database)) == 1  # the route itself never deletes the row
    with database.sessionmaker() as s:  # the purge at the same instant agrees, and is rolled back
        assert purge_expired(s, DELETE_AT + offset)["tombstones_deleted"] == (0 if visible else 1)
        s.rollback()


# --- server instance id ---------------------------------------------------------------------------
def _fresh_schema(database: Database) -> None:
    Base.metadata.drop_all(database.engine)
    Base.metadata.create_all(database.engine)


def test_server_instance_id_is_created_in_the_request_session(database, monkeypatch):
    """No second engine connection/transaction: the lazy insert runs in the caller's session."""
    from sqlalchemy.engine import Engine

    _fresh_schema(database)

    def no_side_connection(self, *a, **kw):  # type: ignore[no-untyped-def]
        raise AssertionError("server_instance_id opened its own engine transaction")

    monkeypatch.setattr(Engine, "begin", no_side_connection)
    with database.sessionmaker() as s:
        created = server_instance_id(s)
    monkeypatch.undo()
    with database.sessionmaker() as s:
        assert [r.instance_id for r in s.scalars(select(ServerInstance))] == [created]


def test_lazily_created_instance_id_persists_when_a_read_only_caller_never_commits(database):
    _fresh_schema(database)
    with database.sessionmaker() as s:
        created = server_instance_id(s)
        s.rollback()  # what closing a read-only request's session amounts to
    with database.sessionmaker() as s:
        assert server_instance_id(s) == created


def test_status_on_a_create_all_database_creates_one_stable_id(api, imported, database):
    with database.sessionmaker() as s:
        s.execute(sa_delete(ServerInstance))
        s.commit()
    first = status(api, imported["id"]).json()["server_instance_id"]
    assert status(api, imported["id"]).json()["server_instance_id"] == first
    with database.sessionmaker() as s:
        assert [r.instance_id for r in s.scalars(select(ServerInstance))] == [first]


def test_server_instance_id_stable_across_requests(api, imported):
    ids = {status(api, imported["id"]).json()["server_instance_id"] for _ in range(3)}
    import_fixture(api)
    ids.add(status(api, imported["id"]).json()["server_instance_id"])
    assert len(ids) == 1
    with api.client.app.state.db.sessionmaker() as s:
        assert len(s.scalars(select(ServerInstance)).all()) == 1


def test_server_instance_id_changes_when_database_is_recreated(database):
    with database.sessionmaker() as s:
        first = server_instance_id(s)
        assert server_instance_id(s) == first
    Base.metadata.drop_all(database.engine)
    Base.metadata.create_all(database.engine)
    with database.sessionmaker() as s:
        second = server_instance_id(s)
    assert second != first


def test_server_instance_id_lazy_create_race_keeps_one_row(database):
    """Two sessions both see no row; both try to create it; both end up with the same id."""
    with database.sessionmaker() as a, database.sessionmaker() as b:
        assert a.get(ServerInstance, 1) is None and b.get(ServerInstance, 1) is None
        first = server_instance_id(a)
        assert server_instance_id(b) == first
    with database.sessionmaker() as s:
        assert [r.instance_id for r in s.scalars(select(ServerInstance))] == [first]


def test_server_instance_id_survives_insert_conflict(database, monkeypatch):
    """The lazy insert losing a race (IntegrityError) falls back to the winner's row instead of failing."""
    from app import services

    with database.sessionmaker() as s:
        winner = server_instance_id(s)
    real_get = services.Session.get
    calls = {"n": 0}

    def first_get_misses(self, entity, ident, **kw):  # type: ignore[no-untyped-def]
        if entity is ServerInstance and calls["n"] == 0:
            calls["n"] += 1
            return None
        return real_get(self, entity, ident, **kw)

    monkeypatch.setattr(services.Session, "get", first_get_misses)
    with database.sessionmaker() as s:
        assert server_instance_id(s) == winner
    assert calls["n"] == 1


def test_manifest_carries_server_instance_id(api, imported, seeded):
    r = api.get(f"{T(imported['id'])}/offline-package")
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["server_instance_id"] == status(api, imported["id"]).json()["server_instance_id"]


def test_status_route_is_in_openapi_with_typed_model(client):
    spec = client.app.openapi()
    op = spec["paths"]["/v1/trips/{trip_id}/status"]["get"]
    ref = op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    schema = spec["components"]["schemas"][ref.rsplit("/", 1)[-1]]
    assert set(schema["properties"]) == STATUS_KEYS


@pytest.mark.parametrize("path", ["/v1/trips/pilot/status"])
def test_status_route_does_not_collide_with_legacy_pilot_routes(api, path):
    assert_not_found(api.get(path))
