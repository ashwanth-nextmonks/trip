"""`alembic check` on the postgis/postgis image must ignore extension-owned tables (spatial_ref_sys, tiger, topology)
while still reporting genuine drift between our models and the database."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Column, Engine, Integer, MetaData, String, Table, text

from alembic import command
from app.db import Base, make_engine
from app.migration_filters import POSTGIS_SCHEMAS, POSTGIS_TABLES, include_name, include_object
from tests.test_migrations import _cfg


@pytest.fixture
def engine(tmp_path) -> Iterator[Engine]:
    """A SQLite database upgraded to head through alembic/env.py (which wires in the same filters)."""
    url = f"sqlite:///{(tmp_path / 'filter.db').as_posix()}"
    eng = make_engine(url)
    command.upgrade(_cfg(url), "head")
    yield eng
    eng.dispose()


def diff(engine: Engine, metadata: MetaData = Base.metadata) -> list[Any]:
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"include_object": include_object, "include_name": include_name})
        return compare_metadata(ctx, metadata)


def ops(d: list[Any]) -> list[tuple[str, ...]]:
    """(op, table[, column]) for each top-level diff entry."""
    out: list[tuple[str, ...]] = []
    for entry in d:
        if entry[0] in ("add_table", "remove_table"):
            out.append((entry[0], entry[1].name))
        elif entry[0] in ("add_index", "remove_index"):
            out.append((entry[0], entry[1].table.name, entry[1].name))
        elif entry[0] in ("add_column", "remove_column"):
            out.append((entry[0], entry[2], entry[3].name))
        else:
            out.append((str(entry[0]),))
    return out


def test_head_matches_models(engine):
    assert diff(engine) == []


def test_postgis_tables_and_their_indexes_are_ignored(engine):
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE spatial_ref_sys (srid INTEGER PRIMARY KEY, auth_name VARCHAR(256))"))
        conn.execute(text("CREATE INDEX ix_spatial_ref_sys_auth ON spatial_ref_sys (auth_name)"))
        conn.execute(text("CREATE TABLE place (gid INTEGER PRIMARY KEY, name VARCHAR(100))"))
        conn.execute(text("CREATE INDEX idx_tiger_place_name ON place (name)"))
    assert diff(engine) == []


def test_stray_non_postgis_table_is_still_reported(engine):
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE spatial_ref_sys (srid INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE stray_table (id INTEGER PRIMARY KEY, name VARCHAR(10))"))
        conn.execute(text("CREATE INDEX ix_stray_name ON stray_table (name)"))
    assert ops(diff(engine)) == [("remove_index", "stray_table", "ix_stray_name"), ("remove_table", "stray_table")]


def _metadata_copy() -> MetaData:
    md = MetaData()
    for table in Base.metadata.tables.values():
        table.to_metadata(md)
    return md


def test_model_column_missing_from_database_is_reported(engine):
    md = _metadata_copy()
    md.tables["trips"].append_column(Column("wp1_extra", String(10), nullable=True))
    assert ops(diff(engine, md)) == [("add_column", "trips", "wp1_extra")]


def test_column_dropped_from_database_is_reported(engine):
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE traveler_profiles DROP COLUMN pet_species"))
    assert ops(diff(engine)) == [("add_column", "traveler_profiles", "pet_species")]


def test_stray_column_and_index_on_our_tables_are_reported(engine):
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE places ADD COLUMN stray_col VARCHAR(10)"))
        conn.execute(text("CREATE INDEX ix_places_stray ON places (stray_col)"))
    assert sorted(ops(diff(engine))) == [
        ("remove_column", "places", "stray_col"),
        ("remove_index", "places", "ix_places_stray"),
    ]


def test_postgis_like_index_names_on_our_tables_are_reported(engine):
    # The filter keys on the parent table, never on the object's own name: an index named like a tiger/PostGIS
    # object (or literally like a PostGIS table) on one of our tables is still drift.
    with engine.begin() as conn:
        conn.execute(text("CREATE INDEX idx_tiger_x ON places (slug, id)"))
        conn.execute(text("CREATE INDEX spatial_ref_sys ON trips (title)"))
        conn.execute(text("CREATE INDEX place ON bookings (id, trip_id)"))
    assert sorted(ops(diff(engine))) == [
        ("remove_index", "bookings", "place"),
        ("remove_index", "places", "idx_tiger_x"),
        ("remove_index", "trips", "spatial_ref_sys"),
    ]


@pytest.mark.parametrize("name", ["tiger_place", "places_lookup", "spatial_ref_sys_backup", "topology_layer", "zip"])
def test_tables_merely_resembling_postgis_names_are_reported(engine, name):
    assert name not in POSTGIS_TABLES
    with engine.begin() as conn:
        conn.execute(text(f"CREATE TABLE {name} (id INTEGER PRIMARY KEY)"))
    assert ops(diff(engine)) == [("remove_table", name)]


def test_postgis_named_table_in_our_metadata_is_never_skipped(engine):
    md = _metadata_copy()
    Table("place", md, Column("id", Integer, primary_key=True))
    assert ops(diff(engine, md)) == [("add_table", "place")]


def test_postgis_set_never_overlaps_our_tables():
    assert len(POSTGIS_TABLES) == 37
    assert not POSTGIS_TABLES & set(Base.metadata.tables)
    assert "places" in Base.metadata.tables and "place" in POSTGIS_TABLES


def test_extension_schemas_are_not_reflected():
    for schema in POSTGIS_SCHEMAS:
        assert include_name(schema, "schema", {}) is False
    assert include_name("public", "schema", {}) is True
    assert include_name(None, "schema", {}) is True
    assert include_name("place", "table", {"schema_name": None}) is True
