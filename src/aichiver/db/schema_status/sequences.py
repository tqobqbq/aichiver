from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aichiver.db.models import Base
from aichiver.db.sequence_policy import SEQUENCE_CACHE_BY_COLUMN
from aichiver.db.schema_status.tables import (
    _normalize_default,
    _normalize_type_name,
)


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
    """Verify every table-owned ID sequence and its reviewed cache policy."""

    rows = connection.execute(sa.text("""
            SELECT table_class.relname AS table_name,
                   owned_attribute.attname AS column_name,
                   sequence_class.relname AS sequence_name,
                   pg_catalog.pg_get_userbyid(
                       sequence_class.relowner
                   ) AS sequence_owner,
                   sequence_class.relpersistence AS sequence_persistence,
                   sequence_catalog.seqstart AS start_value,
                   sequence_catalog.seqincrement AS increment_by,
                   pg_catalog.format_type(
                       sequence_catalog.seqtypid,
                       NULL
                   ) AS data_type,
                   sequence_catalog.seqmin AS minimum_value,
                   sequence_catalog.seqmax AS maximum_value,
                   sequence_catalog.seqcache AS cache_size,
                   sequence_catalog.seqcycle AS cycle,
                   sequence_dependency.deptype AS dependency_type,
                   owned_attribute.attidentity AS identity_kind,
                   pg_catalog.pg_get_expr(
                       attribute_default.adbin,
                       attribute_default.adrelid
                   ) AS column_default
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
            LEFT JOIN pg_catalog.pg_attrdef AS attribute_default
              ON attribute_default.adrelid = table_class.oid
             AND attribute_default.adnum = owned_attribute.attnum
            WHERE sequence_class.relkind = 'S'
              AND sequence_namespace.nspname = current_schema()
              AND table_namespace.nspname = current_schema()
            ORDER BY table_class.relname, owned_attribute.attname
            """)).mappings()
    actual: dict[str, dict[str, object]] = {}
    drift: list[str] = []
    for row in rows:
        identity = f"{row['table_name']}.{row['column_name']}"
        if identity in actual:
            drift.append(f"{identity} owns more than one sequence")
            continue
        actual[identity] = dict(row)

    expected = {
        identity: cache
        for identity, cache in SEQUENCE_CACHE_BY_COLUMN.items()
        if identity.partition(".")[0] in actual_tables
    }
    for identity in sorted(expected.keys() - actual.keys()):
        drift.append(f"{identity} is missing its owned sequence")
    for identity in sorted(actual.keys() - expected.keys()):
        row = actual[identity]
        drift.append(f"{identity} has unexpected owned sequence {row['sequence_name']}")
    for identity in sorted(expected.keys() & actual.keys()):
        row = actual[identity]
        expected_cache = expected[identity]
        drift.extend(
            _sequence_owner_persistence_drift(
                identity,
                row,
                expected_owner=expected_owner,
            )
        )
        if int(row["cache_size"]) != expected_cache:
            drift.append(
                f"{identity} sequence cache is {row['cache_size']}; "
                f"expected {expected_cache}"
            )
        if int(row["start_value"]) != 1 or int(row["increment_by"]) != 1:
            drift.append(
                f"{identity} sequence start/increment is "
                f"{row['start_value']}/{row['increment_by']}; expected 1/1"
            )
        if bool(row["cycle"]):
            drift.append(f"{identity} sequence must not cycle")
        table_name, _, column_name = identity.partition(".")
        column = Base.metadata.tables[table_name].columns[column_name]
        expected_data_type, expected_minimum, expected_maximum = (
            _expected_sequence_domain(column, dialect=connection.dialect)
        )
        if str(row["data_type"]) != expected_data_type:
            drift.append(
                f"{identity} sequence type is {row['data_type']!r}; "
                f"expected {expected_data_type!r}"
            )
        if (
            int(row["minimum_value"]) != expected_minimum
            or int(row["maximum_value"]) != expected_maximum
        ):
            drift.append(
                f"{identity} sequence min/max is "
                f"{row['minimum_value']}/{row['maximum_value']}; expected "
                f"{expected_minimum}/{expected_maximum}"
            )
        metadata_identity = column.identity
        expected_dependency = "i" if metadata_identity is not None else "a"
        if row["dependency_type"] != expected_dependency:
            kind = "identity" if expected_dependency == "i" else "serial"
            drift.append(f"{identity} sequence must use {kind} ownership")
        actual_identity_kind = str(row["identity_kind"] or "")
        actual_default = _normalize_default(row["column_default"])
        if metadata_identity is not None:
            expected_identity_kind = "a" if metadata_identity.always else "d"
            if actual_identity_kind != expected_identity_kind:
                drift.append(
                    f"{identity} identity kind is {actual_identity_kind!r}; "
                    f"expected {expected_identity_kind!r}"
                )
            if actual_default is not None:
                drift.append(
                    f"{identity} identity has unexpected catalog default "
                    f"{actual_default!r}"
                )
        else:
            if actual_identity_kind:
                drift.append(
                    f"{identity} must use a serial default, not identity kind "
                    f"{actual_identity_kind!r}"
                )
            expected_default = _normalize_default(
                f"nextval('{row['sequence_name']}'::regclass)"
            )
            if actual_default != expected_default:
                drift.append(
                    f"{identity} sequence default is {actual_default!r}; "
                    f"expected {expected_default!r}"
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


def _expected_sequence_domain(
    column: sa.Column[object],
    *,
    dialect: sa.Dialect,
) -> tuple[str, int, int]:
    type_name = _normalize_type_name(column.type.compile(dialect=dialect))
    domains = {
        "SMALLINT": ("smallint", 1, 2**15 - 1),
        "INTEGER": ("integer", 1, 2**31 - 1),
        "BIGINT": ("bigint", 1, 2**63 - 1),
    }
    try:
        return domains[type_name]
    except KeyError as exc:
        raise RuntimeError(
            f"sequence-managed column {column.table.name}.{column.name} "
            f"has unsupported type {type_name}"
        ) from exc
