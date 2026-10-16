from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aichiver.db.models import Base
from aichiver.integer_limits import (
    SIGNED_INT16_MAX,
    SIGNED_INT32_MAX,
    SIGNED_INT64_MAX,
)

_TYPE_MAXIMUM = {
    "smallint": SIGNED_INT16_MAX,
    "integer": SIGNED_INT32_MAX,
    "bigint": SIGNED_INT64_MAX,
}


@dataclass(frozen=True, slots=True)
class SequenceStatus:
    drift: list[str]


def inspect_sequences(
    connection: Connection,
    actual_tables: set[str] | frozenset[str],
    *,
    expected_owner: str,
) -> SequenceStatus:
    return SequenceStatus(
        drift=_sequence_policy_drift(
            connection,
            set(actual_tables),
            expected_owner=expected_owner,
        )
    )


def _sequence_policy_drift(
    connection: Connection,
    actual_tables: set[str],
    *,
    expected_owner: str,
) -> list[str]:
    """Verify every table-owned sequence against its ORM identity."""

    rows = connection.execute(sa.text("""
            SELECT table_class.relname AS table_name,
                   owned_attribute.attname AS column_name,
                   sequence_class.relname AS sequence_name,
                   pg_catalog.pg_get_userbyid(
                       sequence_class.relowner
                   ) AS sequence_owner,
                   sequence_class.relpersistence AS sequence_persistence,
                   sequence_dependency.deptype AS dependency_type,
                   owned_attribute.attidentity AS identity_kind,
                   pg_catalog.format_type(
                       sequence_catalog.seqtypid,
                       NULL
                   ) AS type,
                   sequence_catalog.seqstart AS start,
                   sequence_catalog.seqincrement AS increment,
                   sequence_catalog.seqmin AS minvalue,
                   sequence_catalog.seqmax AS maxvalue,
                   sequence_catalog.seqcache AS cache,
                   sequence_catalog.seqcycle AS cycle
            FROM pg_catalog.pg_class AS sequence_class
            JOIN pg_catalog.pg_namespace AS sequence_namespace
              ON sequence_namespace.oid = sequence_class.relnamespace
            JOIN pg_catalog.pg_sequence AS sequence_catalog
              ON sequence_catalog.seqrelid = sequence_class.oid
            JOIN pg_catalog.pg_depend AS sequence_dependency
              ON sequence_dependency.classid = 'pg_catalog.pg_class'::regclass
             AND sequence_dependency.objid = sequence_class.oid
             AND sequence_dependency.refclassid = 'pg_catalog.pg_class'::regclass
             AND sequence_dependency.refobjsubid > 0
             AND sequence_dependency.deptype IN ('a', 'i')
            JOIN pg_catalog.pg_class AS table_class
              ON table_class.oid = sequence_dependency.refobjid
            JOIN pg_catalog.pg_namespace AS table_namespace
              ON table_namespace.oid = table_class.relnamespace
            JOIN pg_catalog.pg_attribute AS owned_attribute
              ON owned_attribute.attrelid = table_class.oid
             AND owned_attribute.attnum = sequence_dependency.refobjsubid
            WHERE sequence_class.relkind = 'S'
              AND sequence_namespace.nspname = current_schema()
              AND table_namespace.nspname = current_schema()
            ORDER BY table_class.relname, owned_attribute.attname
            """)).mappings()
    actual: dict[str, dict[str, object]] = {}
    drift: list[str] = []
    for row in rows:
        if row["table_name"] not in Base.metadata.tables:
            continue
        identity = f"{row['table_name']}.{row['column_name']}"
        if identity in actual:
            drift.append(f"{identity} owns more than one sequence")
            continue
        actual[identity] = dict(row)

    expected = {
        f"{table.name}.{column.name}": column
        for table in Base.metadata.sorted_tables
        if table.name in actual_tables
        for column in table.columns
        if column.identity is not None
    }
    for identity in sorted(expected.keys() - actual.keys()):
        drift.append(f"{identity} is missing its identity sequence")
    for identity in sorted(actual.keys() - expected.keys()):
        row = actual[identity]
        drift.append(f"{identity} has unexpected owned sequence {row['sequence_name']}")
    for identity in sorted(expected.keys() & actual.keys()):
        row = actual[identity]
        column = expected[identity]
        drift.extend(
            _sequence_owner_persistence_drift(
                identity,
                row,
                expected_owner=expected_owner,
            )
        )
        always = bool(column.identity.always)
        if row["dependency_type"] != "i" or row["identity_kind"] != (
            "a" if always else "d"
        ):
            mode = "ALWAYS" if always else "BY DEFAULT"
            drift.append(f"{identity} must be a GENERATED {mode} AS IDENTITY column")
        policy = _expected_sequence_policy(column, dialect=connection.dialect)
        for field, expected_value in policy.items():
            if row[field] != expected_value:
                drift.append(
                    f"{identity} sequence {field} is {row[field]!r}; "
                    f"expected {expected_value!r}"
                )
    return drift


def _sequence_owner_persistence_drift(
    identity: str,
    row: dict[str, object],
    *,
    expected_owner: str,
) -> list[str]:
    drift: list[str] = []
    if str(row["sequence_owner"]) != expected_owner:
        drift.append(
            f"{identity} sequence owner is {row['sequence_owner']!r}; "
            f"expected {expected_owner!r}"
        )
    if str(row["sequence_persistence"]) != "p":
        drift.append(
            f"{identity} sequence persistence is "
            f"{row['sequence_persistence']!r}; expected 'p'"
        )
    return drift


def _expected_sequence_policy(
    column: sa.Column[object],
    *,
    dialect: sa.Dialect,
) -> dict[str, object]:
    """Return the catalog sequence PostgreSQL creates for ``column.identity``.

    Fields the identity leaves undeclared take PostgreSQL's ascending defaults.
    """

    identity = column.identity
    assert identity is not None
    type_name = column.type.compile(dialect=dialect).lower()
    minimum = 1 if identity.minvalue is None else identity.minvalue
    return {
        "type": type_name,
        "start": minimum if identity.start is None else identity.start,
        "increment": 1 if identity.increment is None else identity.increment,
        "minvalue": minimum,
        "maxvalue": (
            _TYPE_MAXIMUM[type_name]
            if identity.maxvalue is None
            else identity.maxvalue
        ),
        "cache": 1 if identity.cache is None else identity.cache,
        "cycle": bool(identity.cycle),
    }
