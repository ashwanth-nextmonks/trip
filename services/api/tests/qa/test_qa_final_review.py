"""Independent QA (WP-OFFLINE-GAPS-FINAL review): server_instance_id idempotency/concurrency and purge_expired
with naive / aware / non-UTC `now`. Runs on the default SQLite test database (TEST_DATABASE_URL switches to PostgreSQL).
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from app import clock
from app.models import ServerInstance, TripTombstone
from app.retention import TOMBSTONE_TTL, purge_expired
from app.services import server_instance_id

DELETE_AT = datetime(2026, 10, 27, 22, 0, tzinfo=UTC)  # the 10 PM flight evening, in UTC


def _count(database) -> int:
    with database.sessionmaker() as s:
        return s.scalar(select(func.count()).select_from(ServerInstance)) or 0


def test_bundled_sqlite_supports_returning():
    print(f"sqlite3.sqlite_version={sqlite3.sqlite_version}")
    assert sqlite3.sqlite_version_info >= (3, 35, 0)  # RETURNING needs 3.35
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v TEXT)")
    assert con.execute("INSERT INTO t VALUES (1, 'a') ON CONFLICT DO NOTHING RETURNING v").fetchall() == [("a",)]
    assert con.execute("INSERT INTO t VALUES (1, 'b') ON CONFLICT DO NOTHING RETURNING v").fetchall() == []


def test_server_instance_id_is_idempotent_in_one_and_many_sessions(database):
    assert _count(database) == 0
    with database.sessionmaker() as s:
        first = server_instance_id(s)
        assert server_instance_id(s) == first
    for _ in range(3):
        with database.sessionmaker() as s:
            assert server_instance_id(s) == first
    assert _count(database) == 1


@pytest.mark.parametrize("threads", [2, 8, 16])
def test_server_instance_id_concurrent_first_use_agrees(database, threads):
    if database.engine.dialect.name != "sqlite":
        pytest.skip("SQLite-specific variant; PostgreSQL is covered by red-proof-postgres-instance-id.log")
    barrier = threading.Barrier(threads)
    results: list[str] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            with database.sessionmaker() as s:
                barrier.wait(timeout=10)
                v = server_instance_id(s)
                s.rollback()  # a read-only route never commits; the id must survive anyway
            with lock:
                results.append(v)
        except BaseException as e:  # noqa: BLE001 - collected and asserted below
            with lock:
                errors.append(e)

    ts = [threading.Thread(target=worker) for _ in range(threads)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=60)
    assert not errors, errors
    assert len(results) == threads and len(set(results)) == 1, results
    assert _count(database) == 1
    with database.sessionmaker() as s:
        assert server_instance_id(s) == results[0]


def test_read_only_routes_return_the_same_id_twice_and_persist_it(api, imported, database):
    a = api.get("/v1/session").json()["server_instance_id"]
    b = api.get("/v1/session").json()["server_instance_id"]
    st = api.get(f"/v1/trips/{imported['id']}/status")
    assert st.status_code == 200, st.text
    st2 = api.get(f"/v1/trips/{imported['id']}/status")
    assert a == b == st.json()["server_instance_id"] == st2.json()["server_instance_id"]
    with database.sessionmaker() as s:  # committed, visible to an unrelated session
        assert s.scalar(select(ServerInstance.instance_id)) == a
    assert _count(database) == 1


def _delete(api, trip_id: str) -> None:
    with clock.freeze(DELETE_AT):
        assert api.delete(f"/v1/trips/{trip_id}").status_code == 204


def test_purge_rejects_naive_now_before_touching_anything(api, imported, database):
    _delete(api, imported["id"])
    with database.sessionmaker() as s:
        with pytest.raises(ValueError, match="timezone-aware"):
            purge_expired(s, (DELETE_AT + TOMBSTONE_TTL + timedelta(days=30)).replace(tzinfo=None))
        assert s.scalar(select(func.count()).select_from(TripTombstone)) == 1
        assert not s.new and not s.dirty and not s.deleted


@pytest.mark.parametrize(
    ("zone", "offset", "purged"),
    [
        # Same instants expressed in other zones must give the same answer as UTC.
        ("America/Denver", timedelta(hours=1), True),  # UTC-7 (MDT) on this date
        ("America/Phoenix", timedelta(hours=1), True),  # UTC-7, no DST
        ("America/Los_Angeles", timedelta(hours=1), True),
        ("Asia/Tokyo", -timedelta(hours=1), False),  # UTC+9: must not purge an hour BEFORE the 400 days
        ("Pacific/Kiritimati", -timedelta(hours=1), False),  # UTC+14
    ],
)
def test_purge_with_an_aware_non_utc_now_is_the_same_instant(api, imported, database, zone, offset, purged):
    _delete(api, imported["id"])
    now = (DELETE_AT + TOMBSTONE_TTL + offset).astimezone(ZoneInfo(zone))
    with database.sessionmaker() as s:
        n = purge_expired(s, now)["tombstones_deleted"]
        s.rollback()
    assert n == (1 if purged else 0), f"{zone}: now={now.isoformat()} dialect={database.engine.dialect.name}"
