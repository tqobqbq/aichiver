from __future__ import annotations

from functools import cache
import hashlib

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from aichiver.db.models import Base
from aichiver.db.schema_status.constraints import (
    _check_signature_sort_key,
    _format_check_signature,
    _format_foreign_key_signature,
    _format_unique_signature,
    _metadata_check_signatures,
    _metadata_foreign_key_signatures,
    _metadata_unique_signatures,
)
from aichiver.db.schema_status.indexes import _metadata_index_fingerprint
from aichiver.db.schema_status.sequences import _expected_sequence_domain
from aichiver.db.schema_status.tables import (
    PROJECT_SECOND_FUNCTION_SQL,
    _format_column_names,
    _metadata_server_default,
    _normalize_function_body,
    _normalize_type_name,
)
from aichiver.db.sequence_policy import SEQUENCE_CACHE_BY_COLUMN


@cache
def _metadata_fingerprint() -> str:
    dialect = postgresql.dialect()
    parts: list[str] = [
        "ownership=database_owner",
        "alembic_version:owner=database_owner:persistence=permanent",
        "project_second_function="
        + _normalize_function_body(PROJECT_SECOND_FUNCTION_SQL),
        "sequence_policy="
        + ",".join(
            _sequence_policy_fingerprint(identity, cache, dialect=dialect)
            for identity, cache in sorted(SEQUENCE_CACHE_BY_COLUMN.items())
        ),
    ]
    for table in sorted(Base.metadata.tables.values(), key=lambda item: item.name):
        parts.append(_metadata_table_fingerprint(table, dialect=dialect))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _metadata_table_fingerprint(
    table: sa.Table,
    *,
    dialect: sa.Dialect,
) -> str:
    columns = ",".join(
        _metadata_column_fingerprint(column, dialect=dialect)
        for column in table.columns
    )
    indexes = ";".join(
        _metadata_index_fingerprint(index)
        for index in sorted(table.indexes, key=lambda item: item.name or "")
    )
    unique_constraints = ";".join(
        _format_unique_signature(signature)
        for signature in sorted(_metadata_unique_signatures(table))
    )
    foreign_keys = ";".join(
        _format_foreign_key_signature(signature)
        for signature in sorted(_metadata_foreign_key_signatures(table))
    )
    checks = ";".join(
        _format_check_signature(signature)
        for signature in sorted(
            _metadata_check_signatures(table),
            key=_check_signature_sort_key,
        )
    )
    primary_key = _format_column_names(
        tuple(column.name for column in table.primary_key.columns)
    )
    storage = (
        "ordinary_nonpartition"
        if table.name in {"get_captures", "post_captures"}
        else "table"
    )
    return (
        f"{table.name}:owner=database_owner:persistence=permanent:"
        f"storage={storage}:"
        f"columns={columns}:primary_key=({primary_key}):indexes={indexes}:"
        f"unique_constraints={unique_constraints}:foreign_keys={foreign_keys}:"
        f"checks={checks}"
    )


def _sequence_policy_fingerprint(
    identity: str,
    cache: int,
    *,
    dialect: sa.Dialect,
) -> str:
    table_name, _, column_name = identity.partition(".")
    column = Base.metadata.tables[table_name].columns[column_name]
    data_type, minimum, maximum = _expected_sequence_domain(
        column,
        dialect=dialect,
    )
    return (
        f"{identity}:owner=database_owner:persistence=permanent:"
        f"cache={cache}:type={data_type}:min={minimum}:max={maximum}"
    )


def _metadata_column_fingerprint(
    column: sa.Column[object],
    *,
    dialect: sa.Dialect,
) -> str:
    default = _metadata_server_default(column)
    identity = column.identity
    identity_signature = (
        None if identity is None else f"always={identity.always}:cache={identity.cache}"
    )
    return (
        f"{column.name}:{_normalize_type_name(column.type.compile(dialect=dialect))}:"
        f"nullable={column.nullable}:primary_key={column.primary_key}:"
        f"autoincrement={column.autoincrement}:default={default!r}:"
        f"identity={identity_signature!r}"
    )
