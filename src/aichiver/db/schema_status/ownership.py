from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aichiver.db.models import Base
from aichiver.db.schema import PROJECT_SECOND_FUNCTION_NAME
from aichiver.db.schema_status.tables import (
    ALEMBIC_VERSION_TABLE,
)


@dataclass(frozen=True, slots=True)
class OwnershipStatus:
    database_owner: str
    drift: list[str]


def inspect_ownership(
    connection: Connection,
    actual_tables: set[str] | frozenset[str],
) -> OwnershipStatus:
    database_owner = _database_owner(connection)
    return OwnershipStatus(
        database_owner=database_owner,
        drift=_owner_drift(
            connection,
            set(actual_tables),
            expected_owner=database_owner,
        ),
    )


def _database_owner(connection: Connection) -> str:
    owner = connection.scalar(sa.text("""
            SELECT pg_catalog.pg_get_userbyid(current_database_row.datdba)
            FROM pg_catalog.pg_database AS current_database_row
            WHERE current_database_row.datname = current_database()
            """))
    if not owner:
        raise RuntimeError("current database owner cannot be resolved")
    return str(owner)


def _owner_drift(
    connection: Connection,
    actual_tables: set[str],
    *,
    expected_owner: str,
) -> list[str]:
    observed: dict[str, str] = {}
    schema_row = connection.execute(sa.text("""
            SELECT schema_namespace.nspname AS schema_name,
                   schema_owner_role.rolname AS object_owner
            FROM pg_catalog.pg_namespace AS schema_namespace
            JOIN pg_catalog.pg_roles AS schema_owner_role
              ON schema_owner_role.oid = schema_namespace.nspowner
            WHERE schema_namespace.nspname = current_schema()
            """)).mappings().one_or_none()
    if schema_row is None:
        return ["current schema owner cannot be resolved"]
    declared_schema_owner = str(schema_row["object_owner"])
    observed[f"schema {schema_row['schema_name']}"] = (
        expected_owner
        if declared_schema_owner == "pg_database_owner"
        else declared_schema_owner
    )

    table_names = (set(Base.metadata.tables) | {ALEMBIC_VERSION_TABLE}) & actual_tables
    if table_names:
        table_rows = connection.execute(
            sa.text("""
                SELECT relation_class.relname AS table_name,
                       pg_catalog.pg_get_userbyid(
                           relation_class.relowner
                       ) AS object_owner
                FROM pg_catalog.pg_class AS relation_class
                JOIN pg_catalog.pg_namespace AS relation_namespace
                  ON relation_namespace.oid = relation_class.relnamespace
                WHERE relation_namespace.nspname = current_schema()
                  AND relation_class.relname = ANY(:table_names)
                """),
            {"table_names": sorted(table_names)},
        ).mappings()
        for row in table_rows:
            observed[f"table {row['table_name']}"] = str(row["object_owner"])

    function_rows = (
        connection.execute(
            sa.text("""
            SELECT pg_catalog.pg_get_userbyid(
                       function_proc.proowner
                   ) AS object_owner
            FROM pg_catalog.pg_proc AS function_proc
            JOIN pg_catalog.pg_namespace AS function_namespace
              ON function_namespace.oid = function_proc.pronamespace
            WHERE function_namespace.nspname = 'public'
              AND function_proc.proname = :function_name
              AND pg_catalog.oidvectortypes(function_proc.proargtypes) =
                  'timestamp with time zone'
            """),
            {"function_name": PROJECT_SECOND_FUNCTION_NAME},
        )
        .mappings()
        .all()
    )
    if len(function_rows) == 1:
        observed["function public.aichiver_project_second(timestamptz)"] = str(
            function_rows[0]["object_owner"]
        )
    return _owner_signature_drift(expected_owner, observed)


def _owner_signature_drift(
    expected_owner: str,
    observed: dict[str, str],
) -> list[str]:
    return [
        f"{identity} owner is {owner!r}; expected {expected_owner!r}"
        for identity, owner in sorted(observed.items())
        if owner != expected_owner
    ]
