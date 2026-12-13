"""Alembic autogenerate filters. The postgis/postgis image installs PostGIS, tiger geocoder and topology objects and
puts their schemas on search_path, so `alembic check` reflects them as unqualified tables that our models lack and
proposes dropping them. Only those extension-owned objects are ignored; our own tables are always compared.

Kept outside alembic/env.py because importing env.py runs migrations."""

from __future__ import annotations

from typing import Any

# Tables owned by the postgis, postgis_tiger_geocoder and postgis_topology extensions.
POSTGIS_TABLES = frozenset(
    {
        "spatial_ref_sys",
        "topology",
        "layer",
        "geocode_settings",
        "geocode_settings_default",
        "loader_platform",
        "loader_variables",
        "loader_lookuptables",
        "pagc_gaz",
        "pagc_lex",
        "pagc_rules",
        "addr",
        "addrfeat",
        "bg",
        "county",
        "county_lookup",
        "countysub_lookup",
        "cousub",
        "direction_lookup",
        "edges",
        "faces",
        "featnames",
        "place",
        "place_lookup",
        "secondary_unit_lookup",
        "state",
        "state_lookup",
        "street_type_lookup",
        "tabblock",
        "tabblock20",
        "tract",
        "zcta5",
        "zip_lookup",
        "zip_lookup_all",
        "zip_lookup_base",
        "zip_state",
        "zip_state_loc",
    }
)
POSTGIS_SCHEMAS = frozenset({"tiger", "tiger_data", "topology"})


def _table_name(obj: Any, type_: str) -> str | None:
    if type_ == "table":
        return str(obj.name)
    table = getattr(obj, "table", None)  # indexes, constraints and columns hang off their parent table
    return str(table.name) if table is not None else None


def include_object(obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any) -> bool:
    """Skip a reflected object with no model counterpart only when it belongs to a PostGIS-owned table."""
    if not reflected or compare_to is not None:
        return True
    return _table_name(obj, type_) not in POSTGIS_TABLES


def include_name(name: str | None, type_: str, parent_names: Any) -> bool:
    """Never reflect the extension schemas themselves."""
    return not (type_ == "schema" and name in POSTGIS_SCHEMAS)
