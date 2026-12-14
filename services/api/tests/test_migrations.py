"""Alembic migrations must build the same schema the ORM expects, and must downgrade cleanly."""

from __future__ import annotations

import os
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect

from alembic import command
from app.db import Base, make_engine
from app.migration_filters import POSTGIS_TABLES, include_name, include_object

API_ROOT = Path(__file__).resolve().parents[1]


def _cfg(url: str) -> Config:
    cfg = Config(str(API_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(API_ROOT / "alembic"))
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


def _our_tables(engine) -> set[str]:
    """Tables left in the database, minus those the PostGIS extensions own (never created or dropped by us)."""
    return set(inspect(engine).get_table_names()) - POSTGIS_TABLES


def test_upgrade_matches_models_and_downgrades(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(tmp_path / 'mig.db').as_posix()}"
    engine = make_engine(url)
    Base.metadata.drop_all(engine)
    command.upgrade(_cfg(url), "head")
    with engine.connect() as conn:
        # The same filters alembic/env.py uses, so the postgis image's extension tables are not reported.
        ctx = MigrationContext.configure(conn, opts={"include_object": include_object, "include_name": include_name})
        diff = compare_metadata(ctx, Base.metadata)
    assert diff == [], diff
    assert "uq_one_published_version" in {i["name"] for i in inspect(engine).get_indexes("trip_versions")}
    command.downgrade(_cfg(url), "base")
    assert _our_tables(engine) <= {"alembic_version"}
    engine.dispose()


def test_downgrade_with_catalog_data(tmp_path):
    """Downgrades must also work on a populated database (SQLite table recreation trips foreign keys)."""
    from sqlalchemy.orm import Session

    from app.places.seed import load_fixture

    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(tmp_path / 'mig_data.db').as_posix()}"
    engine = make_engine(url)
    Base.metadata.drop_all(engine)
    command.upgrade(_cfg(url), "head")
    with Session(engine) as s:
        assert load_fixture(s)["facts"] == 8
    command.downgrade(_cfg(url), "base")
    assert _our_tables(engine) <= {"alembic_version"}
    engine.dispose()


def test_0007_ai_usage_and_provider_consent_round_trip(tmp_path):
    """0007 (0006 on wp-arch/providers, renumbered after the tombstone migration) adds ai_usage and provider-bound
    consent columns; existing consent rows survive both ways and are left without a provider (so they no longer count
    as consent)."""
    from sqlalchemy import text

    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(tmp_path / 'mig_0007.db').as_posix()}"
    engine = make_engine(url)
    Base.metadata.drop_all(engine)
    command.upgrade(_cfg(url), "0006")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, created_at) VALUES ('alice', '2026-10-01 00:00:00')"))
        conn.execute(
            text(
                "INSERT INTO trips (id, owner_id, title, start_date, end_date, created_at) VALUES "
                "('t1', 'alice', 'Trip', '2026-10-21', '2026-10-27', '2026-10-01 00:00:00')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO ai_consents (id, user_id, trip_id, scope, policy_version, consent_text_sha256, granted_at)"
                " VALUES ('c1', 'alice', 't1', 'ai_edit_proposals', '2026-10-12.2', :sha, '2026-10-01 00:00:00')"
            ),
            {"sha": "0" * 64},
        )
    assert "ai_usage" not in _our_tables(engine)
    command.upgrade(_cfg(url), "0007")
    insp = inspect(engine)
    assert "ai_usage" in insp.get_table_names()
    assert {"provider_id", "consent_text_version"} <= {c["name"] for c in insp.get_columns("ai_consents")}
    assert {"ix_ai_usage_user_created", "ix_ai_usage_created"} <= {i["name"] for i in insp.get_indexes("ai_usage")}
    # Usage rows outlive their trip and their user (anonymised), so the rate limit and monthly cap cannot be reset.
    cols = {c["name"]: c for c in insp.get_columns("ai_usage")}
    assert cols["user_id"]["nullable"] is True and cols["trip_id"]["nullable"] is True
    fks = {fk["referred_table"]: fk for fk in insp.get_foreign_keys("ai_usage")}
    assert fks["users"]["constrained_columns"] == ["user_id"]
    assert fks["trips"]["constrained_columns"] == ["trip_id"]
    assert (fks["users"]["options"].get("ondelete") or "").upper() == "SET NULL"
    assert (fks["trips"]["options"].get("ondelete") or "").upper() == "SET NULL"
    with engine.begin() as conn:
        row = conn.execute(text("SELECT provider_id, consent_text_version FROM ai_consents WHERE id = 'c1'")).one()
        assert tuple(row) == (None, None)
        conn.execute(
            text(
                "INSERT INTO ai_usage (id, user_id, trip_id, provider_id, model_id, status, created_at) VALUES "
                "('u1', 'alice', 't1', 'mock', 'mock-llm-1', 'reserved', '2026-12-13 00:00:00')"
            )
        )
        assert tuple(conn.execute(text("SELECT input_tokens, output_tokens FROM ai_usage")).one()) == (0, 0)
        conn.execute(
            text(
                "INSERT INTO ai_usage (id, user_id, trip_id, provider_id, model_id, status, created_at) VALUES "
                "('u2', NULL, NULL, 'mock', 'mock-llm-1', 'ok', '2026-12-13 00:00:00')"
            )
        )
    command.downgrade(_cfg(url), "0006")
    insp = inspect(engine)
    assert "ai_usage" not in insp.get_table_names()
    assert {"trip_tombstones", "server_instance"} <= set(insp.get_table_names())
    assert "provider_id" not in {c["name"] for c in insp.get_columns("ai_consents")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM ai_consents")).scalar() == 1
    command.downgrade(_cfg(url), "base")
    engine.dispose()
