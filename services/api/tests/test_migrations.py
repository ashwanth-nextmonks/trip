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

API_ROOT = Path(__file__).resolve().parents[1]


def _cfg(url: str) -> Config:
    cfg = Config(str(API_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(API_ROOT / "alembic"))
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


def test_upgrade_matches_models_and_downgrades(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(tmp_path / 'mig.db').as_posix()}"
    engine = make_engine(url)
    Base.metadata.drop_all(engine)
    command.upgrade(_cfg(url), "head")
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], diff
    assert "uq_one_published_version" in {i["name"] for i in inspect(engine).get_indexes("trip_versions")}
    command.downgrade(_cfg(url), "base")
    assert set(inspect(engine).get_table_names()) <= {"alembic_version"}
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
    assert set(inspect(engine).get_table_names()) <= {"alembic_version"}
    engine.dispose()
