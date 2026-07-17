from __future__ import annotations

import hashlib
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from webarchiver.db.alembic_version import (
    ALEMBIC_VERSION_TABLE,
    ensure_alembic_version_table_width,
)
from webarchiver.db.models import Base

FINAL_SCHEMA_REVISION = "0100_drop_crawl_plans_due_index"


def build_schema_status(bind: Engine | Connection) -> dict[str, object]:
    connection, close = _connection(bind)
    try:
        inspector = sa.inspect(connection)
        actual_tables = set(inspector.get_table_names())
        expected_tables = set(Base.metadata.tables)

        missing_tables = sorted(expected_tables - actual_tables)
        extra_tables = sorted(actual_tables - expected_tables - {ALEMBIC_VERSION_TABLE})
        missing_columns: dict[str, list[str]] = {}
        extra_columns: dict[str, list[str]] = {}
        missing_indexes: dict[str, list[list[str]]] = {}
        extra_indexes: dict[str, list[list[str]]] = {}
        compared_tables = sorted(expected_tables & actual_tables)
        for table_name in compared_tables:
            expected_columns = set(Base.metadata.tables[table_name].columns.keys())
            actual_columns = {column["name"] for column in inspector.get_columns(table_name)}
            missing = sorted(expected_columns - actual_columns)
            extra = sorted(actual_columns - expected_columns)
            if missing:
                missing_columns[table_name] = missing
            if extra:
                extra_columns[table_name] = extra
            expected_index_columns = _index_column_sets(Base.metadata.tables[table_name].indexes)
            actual_index_columns = _actual_index_column_sets(inspector, table_name)
            missing_table_indexes = sorted(expected_index_columns - actual_index_columns)
            extra_table_indexes = sorted(actual_index_columns - expected_index_columns)
            if missing_table_indexes:
                missing_indexes[table_name] = [list(columns) for columns in missing_table_indexes]
            if extra_table_indexes:
                extra_indexes[table_name] = [list(columns) for columns in extra_table_indexes]

        revisions = _read_alembic_revisions(connection, inspector)
        current_revision = revisions[0] if len(revisions) == 1 else None
        revision_ready = revisions == [FINAL_SCHEMA_REVISION]
        structure_ready = not missing_tables and not missing_columns and not missing_indexes
        ready = revision_ready and structure_ready
        reasons = _schema_reasons(
            revision_ready=revision_ready,
            revisions=revisions,
            missing_tables=missing_tables,
            missing_columns=missing_columns,
            missing_indexes=missing_indexes,
        )
        return {
            "status": "ready" if ready else "not_ready",
            "expected_revision": FINAL_SCHEMA_REVISION,
            "current_revision": current_revision,
            "revisions": revisions,
            "revision_ready": revision_ready,
            "structure_ready": structure_ready,
            "fingerprint": _metadata_fingerprint(),
            "missing_tables": missing_tables,
            "extra_tables": extra_tables,
            "missing_columns": missing_columns,
            "extra_columns": extra_columns,
            "missing_indexes": missing_indexes,
            "extra_indexes": extra_indexes,
            "reasons": reasons or ["database schema matches ORM metadata"],
        }
    finally:
        if close:
            connection.close()


def reset_schema(bind: Engine | Connection) -> dict[str, object]:
    connection, close = _connection(bind)
    transaction = connection.begin()
    try:
        _drop_existing_tables(connection)
        Base.metadata.create_all(bind=connection)
        ensure_alembic_version_table_width(connection)
        connection.execute(sa.text(f"DELETE FROM {ALEMBIC_VERSION_TABLE}"))
        connection.execute(
            sa.text(f"INSERT INTO {ALEMBIC_VERSION_TABLE} (version_num) VALUES (:revision)"),
            {"revision": FINAL_SCHEMA_REVISION},
        )
        transaction.commit()
    except Exception:
        transaction.rollback()
        raise
    finally:
        if close:
            connection.close()
    return build_schema_status(bind)


def _drop_existing_tables(connection: Connection) -> None:
    inspector = sa.inspect(connection)
    table_names = sorted(name for name in inspector.get_table_names() if not name.startswith("sqlite_"))
    if not table_names:
        return
    preparer = connection.dialect.identifier_preparer
    if connection.dialect.name == "postgresql":
        schema_name = connection.execute(sa.text("SELECT current_schema()")).scalar()
        for table_name in table_names:
            qualified = _qualified_table(preparer, table_name, schema_name=schema_name)
            connection.execute(sa.text(f"DROP TABLE IF EXISTS {qualified} CASCADE"))
        return
    if connection.dialect.name == "sqlite":
        connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
        try:
            for table_name in table_names:
                connection.execute(sa.text(f"DROP TABLE IF EXISTS {preparer.quote(table_name)}"))
        finally:
            connection.execute(sa.text("PRAGMA foreign_keys=ON"))
        return
    metadata = sa.MetaData()
    for table_name in table_names:
        sa.Table(table_name, metadata)
    metadata.drop_all(bind=connection)


def _qualified_table(preparer: sa.sql.compiler.IdentifierPreparer, table_name: str, *, schema_name: str | None) -> str:
    table = preparer.quote(table_name)
    return f"{preparer.quote_schema(schema_name)}.{table}" if schema_name else table


def _connection(bind: Engine | Connection) -> tuple[Connection, bool]:
    if isinstance(bind, Engine):
        return bind.connect(), True
    return bind, False


def _read_alembic_revisions(connection: Connection, inspector: sa.Inspector) -> list[str]:
    if not inspector.has_table(ALEMBIC_VERSION_TABLE):
        return []
    rows = connection.execute(
        sa.text(f"SELECT version_num FROM {ALEMBIC_VERSION_TABLE} ORDER BY version_num")
    ).scalars()
    return [str(row) for row in rows]


def _schema_reasons(
    *,
    revision_ready: bool,
    revisions: Sequence[str],
    missing_tables: Sequence[str],
    missing_columns: dict[str, list[str]],
    missing_indexes: dict[str, list[list[str]]],
) -> list[str]:
    reasons: list[str] = []
    if not revision_ready:
        observed = ", ".join(revisions) if revisions else "<none>"
        reasons.append(f"Alembic revision is {observed}; expected {FINAL_SCHEMA_REVISION}")
    if missing_tables:
        reasons.append(f"Missing tables: {', '.join(missing_tables[:8])}")
    if missing_columns:
        fragments = [
            f"{table}.{column}"
            for table, columns in sorted(missing_columns.items())
            for column in columns
        ]
        reasons.append(f"Missing columns: {', '.join(fragments[:12])}")
    if missing_indexes:
        fragments = [
            f"{table}({', '.join(columns)})"
            for table, index_columns in sorted(missing_indexes.items())
            for columns in index_columns
        ]
        reasons.append(f"Missing indexes: {', '.join(fragments[:8])}")
    return reasons


def _index_column_sets(indexes: object) -> set[tuple[str, ...]]:
    return {
        tuple(column.name for column in index.columns)
        for index in indexes
        if tuple(column.name for column in index.columns)
    }


def _actual_index_column_sets(inspector: sa.Inspector, table_name: str) -> set[tuple[str, ...]]:
    return {
        tuple(column_names)
        for index in inspector.get_indexes(table_name)
        if (column_names := index.get("column_names"))
    }


def _metadata_fingerprint() -> str:
    parts: list[str] = []
    for table in sorted(Base.metadata.tables.values(), key=lambda item: item.name):
        columns = ",".join(column.name for column in table.columns)
        indexes = ";".join(
            ",".join(column.name for column in index.columns)
            for index in sorted(
                table.indexes,
                key=lambda item: tuple(column.name for column in item.columns),
            )
            if tuple(column.name for column in index.columns)
        )
        parts.append(f"{table.name}:columns={columns}:indexes={indexes}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
