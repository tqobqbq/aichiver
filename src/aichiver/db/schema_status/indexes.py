"""Index options and usability omitted by Alembic's PostgreSQL comparator."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aichiver.db.models import Base


def inspect_indexes(
    connection: Connection, inspector: sa.Inspector, compared_tables: Sequence[str]
) -> dict[str, list[str]]:
    states = _index_catalog_states(connection)
    drift: dict[str, list[str]] = {}
    for table_name in compared_tables:
        table = Base.metadata.tables[table_name]
        items = _required_index_catalog_drift(table, states)
        reflected = {item["name"]: item for item in inspector.get_indexes(table_name)}
        for index in table.indexes:
            actual = reflected.get(index.name)
            if actual is None:
                continue
            expected_options = index.dialect_options["postgresql"]
            actual_options = actual.get("dialect_options", {})
            for option, default in (("using", "btree"), ("ops", {}), ("include", ())):
                expected = expected_options.get(option) or default
                observed = actual_options.get(f"postgresql_{option}") or default
                if option == "include":
                    expected, observed = tuple(expected), tuple(observed)
                if expected != observed:
                    items.append(f"{index.name} {option} is {observed!r}; expected {expected!r}")
            expected_where = _normalize_predicate(expected_options.get("where"))
            actual_where = _normalize_predicate(actual_options.get("postgresql_where"))
            if expected_where != actual_where:
                items.append(f"{index.name} predicate is {actual_where!r}; expected {expected_where!r}")
        if items:
            drift[table_name] = items
    return drift


def _index_catalog_states(
    connection: Connection,
) -> dict[tuple[str, str], tuple[bool, bool, bool]]:
    rows = connection.execute(sa.text("""
            SELECT table_class.relname AS table_name,
                   index_class.relname AS index_name,
                   index_catalog.indisvalid AS is_valid,
                   index_catalog.indisready AS is_ready,
                   index_catalog.indislive AS is_live
            FROM pg_catalog.pg_index AS index_catalog
            JOIN pg_catalog.pg_class AS table_class
              ON table_class.oid = index_catalog.indrelid
            JOIN pg_catalog.pg_namespace AS table_namespace
              ON table_namespace.oid = table_class.relnamespace
            JOIN pg_catalog.pg_class AS index_class
              ON index_class.oid = index_catalog.indexrelid
            WHERE table_namespace.nspname = current_schema()
            """)).mappings()
    return {
        (str(row["table_name"]), str(row["index_name"])): (
            bool(row["is_valid"]),
            bool(row["is_ready"]),
            bool(row["is_live"]),
        )
        for row in rows
    }


def _required_index_catalog_drift(
    table: sa.Table,
    catalog_states: dict[tuple[str, str], tuple[bool, bool, bool]],
) -> list[str]:
    drift: list[str] = []
    for index in sorted(table.indexes, key=lambda item: item.name or ""):
        index_name = str(index.name or "<unnamed>")
        state = catalog_states.get((table.name, index_name))
        if state is None:
            drift.append(f"{index_name} catalog row is missing")
            continue
        is_valid, is_ready, is_live = state
        if not (is_valid and is_ready and is_live):
            drift.append(
                f"{index_name} state is valid={is_valid}, ready={is_ready}, "
                f"live={is_live}; expected all true"
            )
    return drift


def _normalize_predicate(predicate: object | None) -> str:
    if predicate is None:
        return ""
    return " ".join(
        str(predicate)
        .casefold()
        .replace('"', "")
        .replace("(", " ")
        .replace(")", " ")
        .split()
    )
