"""WP-PROVIDERS-INTEGRATION migration acceptance: the provider migration (0006 on wp-arch/providers) now runs as 0007
after the tombstone migration 0006. Every upgrade path must keep users, trips, raw imports, versions, protected
bookings, consents, tombstones and the server instance id unchanged; the downgrade 0007 -> 0006 only removes what
0007 added. Runs on SQLite, and on PostgreSQL/PostGIS when TEST_DATABASE_URL is set (CI job "backend on
PostgreSQL/PostGIS"). Synthetic data only."""

from __future__ import annotations

import os
from typing import Any

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from alembic import command
from app.db import Base, make_engine
from tests.test_migrations import _cfg, _our_tables

OWNER_A, OWNER_B = "mig-owner-a", "mig-owner-b"
TS = "2026-10-01 00:00:00"


@pytest.fixture
def url(tmp_path) -> Any:
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(tmp_path / 'mig_accept.db').as_posix()}"
    engine = make_engine(url)
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    engine.dispose()
    yield url
    # Leave a shared PostgreSQL database empty for the next test.
    command.downgrade(_cfg(url), "base")


def _version(engine) -> str | None:
    with engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()


def _seed_pre_pr2(conn) -> None:
    """Rows a 0005 database (before PR #2) holds: two accounts, a trip with its raw import, versions, a confirmed
    hard booking and an AI consent."""
    for uid in (OWNER_A, OWNER_B):
        conn.execute(text("INSERT INTO users (id, created_at) VALUES (:id, :ts)"), {"id": uid, "ts": TS})
    conn.execute(
        text(
            "INSERT INTO trips (id, owner_id, title, start_date, end_date, created_at) VALUES "
            "('mig-trip-1', :o, 'Synthetic trip', '2026-10-21', '2026-10-27', :ts)"
        ),
        {"o": OWNER_A, "ts": TS},
    )
    conn.execute(
        text(
            "INSERT INTO raw_imports (id, trip_id, source_type, source_label, payload_text, payload_sha256, "
            "imported_by, imported_at) VALUES ('mig-raw-1', 'mig-trip-1', 'screenshot_json', 'synthetic', "
            "'{\"x\": 1}', :sha, :o, :ts)"
        ),
        {"sha": "1" * 64, "o": OWNER_A, "ts": TS},
    )
    for n, status in ((1, "imported"), (2, "draft")):
        conn.execute(
            text(
                "INSERT INTO trip_versions (id, trip_id, version_number, status, revision, origin, content, "
                "content_sha256, created_by, created_at) VALUES (:id, 'mig-trip-1', :n, :st, 1, 'import', "
                "'{\"days\": []}', :sha, :o, :ts)"
            ),
            {"id": f"mig-ver-{n}", "n": n, "st": status, "sha": str(n) * 64, "o": OWNER_A, "ts": TS},
        )
    conn.execute(
        text(
            "INSERT INTO bookings (id, trip_id, day_date, kind, label, raw_text, time_qualifier, tz_status, status, "
            "is_hard, source_pointer, revision, updated_at, planned_local_time, planned_tz) VALUES ('mig-book-1', "
            "'mig-trip-1', '2026-10-23', 'tour', 'Synthetic tour', 'Tour 08:00', 'exact', 'confirmed', 'confirmed', "
            ":hard, 'days[2]', 3, :ts, '08:00', 'America/Phoenix')"
        ),
        {"hard": True, "ts": TS},
    )
    conn.execute(
        text(
            "INSERT INTO ai_consents (id, user_id, trip_id, scope, policy_version, consent_text_sha256, granted_at)"
            " VALUES ('mig-consent-1', :o, 'mig-trip-1', 'ai_edit_proposals', '2026-10-12.2', :sha, :ts)"
        ),
        {"o": OWNER_A, "sha": "0" * 64, "ts": TS},
    )


def _seed_pr2(conn) -> None:
    """Rows only a 0006 database (PR #2) holds: a trip of owner B deleted with a tombstone."""
    conn.execute(
        text("INSERT INTO trip_tombstones (trip_id, owner_id, deleted_at) VALUES ('mig-gone-1', :o, :ts)"),
        {"o": OWNER_B, "ts": "2026-12-01 10:00:00"},
    )


def _snapshot(conn) -> dict[str, Any]:
    q = lambda sql: [tuple(r) for r in conn.execute(text(sql)).all()]  # noqa: E731
    return {
        "users": q("SELECT id FROM users ORDER BY id"),
        "trips": q("SELECT id, owner_id, title FROM trips ORDER BY id"),
        "raw": q("SELECT id, payload_text, payload_sha256 FROM raw_imports ORDER BY id"),
        "versions": q("SELECT id, version_number, status, content_sha256 FROM trip_versions ORDER BY id"),
        "bookings": q("SELECT id, status, is_hard, revision, planned_local_time, planned_tz FROM bookings ORDER BY id"),
        "consents": q("SELECT id, user_id, scope, policy_version, consent_text_sha256 FROM ai_consents ORDER BY id"),
    }


def _pr2_snapshot(conn) -> dict[str, Any]:
    return {
        "tombstones": [tuple(r) for r in conn.execute(text("SELECT trip_id, owner_id FROM trip_tombstones")).all()],
        "instance": conn.execute(text("SELECT instance_id FROM server_instance WHERE singleton = 1")).scalar(),
    }


def test_revision_graph_has_one_head_and_no_duplicate_ids():
    script = ScriptDirectory.from_config(_cfg("sqlite://"))
    revs = list(script.walk_revisions())
    ids = [r.revision for r in revs]
    assert len(ids) == len(set(ids)), ids
    assert script.get_heads() == ["0007"]
    chain = {r.revision: r.down_revision for r in revs}
    assert chain["0007"] == "0006" and chain["0006"] == "0005"
    assert all(down is None or down in chain for down in chain.values())  # no missing dependency
    assert "tombstones" in script.get_revision("0006").doc and "ai usage" in script.get_revision("0007").doc


def test_path_a_fresh_database_base_to_head(url):
    engine = make_engine(url)
    command.upgrade(_cfg(url), "head")
    assert _version(engine) == "0007"
    assert {"trip_tombstones", "server_instance", "ai_usage"} <= _our_tables(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM server_instance")).scalar() == 1
    engine.dispose()


def test_path_b_pre_pr2_database_upgrades_through_both_migrations(url):
    engine = make_engine(url)
    command.upgrade(_cfg(url), "0005")
    with engine.begin() as conn:
        _seed_pre_pr2(conn)
        before = _snapshot(conn)
    command.upgrade(_cfg(url), "head")
    assert _version(engine) == "0007"
    with engine.connect() as conn:
        assert _snapshot(conn) == before
        assert _pr2_snapshot(conn)["instance"]  # created by 0006
        # Pre-existing grants named no provider, so they no longer count as consent (users re-consent).
        assert conn.execute(text("SELECT provider_id FROM ai_consents")).scalar() is None
        assert conn.execute(text("SELECT count(*) FROM ai_usage")).scalar() == 0
    engine.dispose()


def test_path_c_and_d_pr2_database_0006_to_0007_and_back(url):
    engine = make_engine(url)
    command.upgrade(_cfg(url), "0006")
    with engine.begin() as conn:
        _seed_pre_pr2(conn)
        _seed_pr2(conn)
        before, before_pr2 = _snapshot(conn), _pr2_snapshot(conn)
    assert before_pr2["instance"] and before_pr2["tombstones"] == [("mig-gone-1", OWNER_B)]

    # C: 0006 -> 0007 keeps everything, including the server instance id and the tombstone's owner.
    command.upgrade(_cfg(url), "0007")
    with engine.begin() as conn:
        assert _snapshot(conn) == before and _pr2_snapshot(conn) == before_pr2
        conn.execute(
            text(
                "INSERT INTO ai_usage (id, user_id, trip_id, provider_id, model_id, status, created_at) VALUES "
                "('mig-use-1', :o, 'mig-trip-1', 'mock', 'mock-llm-1', 'ok', :ts)"
            ),
            {"o": OWNER_A, "ts": TS},
        )
        conn.execute(text("UPDATE ai_consents SET provider_id = 'mock', consent_text_version = 'v1'"))

    # D: 0007 -> 0006 removes only what 0007 added; then 0007 again.
    command.downgrade(_cfg(url), "0006")
    assert _version(engine) == "0006"
    insp = inspect(engine)
    assert "ai_usage" not in insp.get_table_names()
    assert "provider_id" not in {c["name"] for c in insp.get_columns("ai_consents")}
    with engine.connect() as conn:
        assert _snapshot(conn) == before and _pr2_snapshot(conn) == before_pr2
    command.upgrade(_cfg(url), "0007")
    with engine.connect() as conn:
        assert _snapshot(conn) == before and _pr2_snapshot(conn) == before_pr2
        # The round trip drops usage rows and consent provider bindings (they did not exist at 0006): consent must
        # be given again, never silently re-attached to a provider.
        assert conn.execute(text("SELECT count(*) FROM ai_usage")).scalar() == 0
        assert conn.execute(text("SELECT provider_id FROM ai_consents")).scalar() is None
    engine.dispose()


def test_path_e_head_to_base_on_a_populated_scratch_database(url):
    engine = make_engine(url)
    command.upgrade(_cfg(url), "0006")
    with engine.begin() as conn:
        _seed_pre_pr2(conn)
        _seed_pr2(conn)
    command.upgrade(_cfg(url), "head")
    command.downgrade(_cfg(url), "base")
    assert _our_tables(engine) <= {"alembic_version"}
    engine.dispose()
