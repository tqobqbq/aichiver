from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeAlias

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection

from aichiver.db.models import Base

_IndexTermSignature: TypeAlias = tuple[str, str, str, str]
_IndexSignature: TypeAlias = tuple[
    str,
    tuple[_IndexTermSignature, ...],
    bool,
    str,
    str,
    tuple[str, ...],
    bool,
]


@dataclass(frozen=True, slots=True)
class IndexStatus:
    missing_indexes: dict[str, list[str]]
    extra_indexes: dict[str, list[str]]
    extra_unique_indexes: dict[str, list[str]]
    catalog_drift: dict[str, list[str]]


def inspect_indexes(
    connection: Connection,
    inspector: sa.Inspector,
    compared_tables: Sequence[str],
) -> IndexStatus:
    catalog_states = _index_catalog_states(connection)
    missing_indexes: dict[str, list[str]] = {}
    extra_indexes: dict[str, list[str]] = {}
    extra_unique_indexes: dict[str, list[str]] = {}
    catalog_drift: dict[str, list[str]] = {}

    for table_name in compared_tables:
        table = Base.metadata.tables[table_name]
        expected = _metadata_index_signatures(
            table.indexes,
            dialect=connection.dialect,
            table_name=table_name,
        )
        actual = _actual_index_signatures(
            inspector,
            table_name,
            dialect=connection.dialect.name,
        )
        missing = sorted(expected - actual, key=_index_signature_sort_key)
        extra = sorted(actual - expected, key=_index_signature_sort_key)
        if missing:
            missing_indexes[table_name] = [
                _format_index_signature(signature) for signature in missing
            ]
        if extra:
            extra_indexes[table_name] = [
                _format_index_signature(signature) for signature in extra
            ]
            semantic_indexes = [signature for signature in extra if signature[2]]
            if semantic_indexes:
                extra_unique_indexes[table_name] = [
                    _format_index_signature(signature) for signature in semantic_indexes
                ]

        table_catalog_drift = _required_index_catalog_drift(
            table,
            catalog_states,
        )
        if table_catalog_drift:
            catalog_drift[table_name] = table_catalog_drift

    return IndexStatus(
        missing_indexes=missing_indexes,
        extra_indexes=extra_indexes,
        extra_unique_indexes=extra_unique_indexes,
        catalog_drift=catalog_drift,
    )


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


def _metadata_index_signatures(
    indexes: object,
    *,
    dialect: sa.Dialect,
    table_name: str,
) -> set[_IndexSignature]:
    signatures: set[_IndexSignature] = set()
    for index in indexes:
        options = index.dialect_options.get("postgresql")
        predicate = options.get("where") if options is not None else None
        configured_ops = options.get("ops") if options is not None else None
        terms = tuple(
            _index_term_signature(
                expression,
                table_name=table_name,
                opclass=_configured_index_opclass(
                    expression,
                    configured_ops,
                    table_name=table_name,
                    dialect=dialect,
                ),
                dialect=dialect,
            )
            for expression in index.expressions
        )
        signatures.add(
            (
                str(index.name or "<unnamed>"),
                terms,
                bool(index.unique),
                _normalize_predicate(predicate),
                _normalize_access_method(
                    options.get("using") if options is not None else None
                ),
                tuple(
                    _normalize_index_expression(column, table_name=table_name)
                    for column in (
                        options.get("include") if options is not None else ()
                    )
                    or ()
                ),
                bool(
                    options.get("nulls_not_distinct") if options is not None else False
                ),
            )
        )
    return signatures


def _actual_index_signatures(
    inspector: sa.Inspector,
    table_name: str,
    *,
    dialect: str,
) -> set[_IndexSignature]:
    signatures: set[_IndexSignature] = set()
    for index in inspector.get_indexes(table_name):
        # PostgreSQL exposes the backing index of a UNIQUE constraint in both
        # inspector collections.  The constraint is compared separately; its
        # physical shadow is not an independent index.
        if index.get("duplicates_constraint"):
            continue
        options = index.get("dialect_options") or {}
        predicate = options.get(f"{dialect}_where") if hasattr(options, "get") else None
        column_names = list(index.get("column_names") or ())
        expressions = index.get("expressions")
        raw_terms = list(expressions) if expressions is not None else column_names
        sorting = index.get("column_sorting") or {}
        configured_ops = options.get(f"{dialect}_ops") or {}
        terms: list[_IndexTermSignature] = []
        for position, raw_term in enumerate(raw_terms):
            column_name = (
                column_names[position] if position < len(column_names) else None
            )
            candidates = (raw_term, column_name)
            terms.append(
                _index_term_signature(
                    raw_term if raw_term is not None else "<expression>",
                    table_name=table_name,
                    sorting=_index_mapping_value(sorting, candidates) or (),
                    opclass=_index_mapping_value(configured_ops, candidates),
                )
            )
        signatures.add(
            (
                str(index.get("name") or "<unnamed>"),
                tuple(terms),
                bool(index.get("unique")),
                _normalize_predicate(predicate),
                _normalize_access_method(options.get(f"{dialect}_using")),
                tuple(
                    _normalize_index_expression(column, table_name=table_name)
                    for column in options.get(f"{dialect}_include", ()) or ()
                ),
                bool(options.get(f"{dialect}_nulls_not_distinct", False)),
            )
        )
    return signatures


def _configured_index_opclass(
    expression: object,
    configured_ops: object,
    *,
    table_name: str,
    dialect: sa.Dialect,
) -> object | None:
    if not hasattr(configured_ops, "get"):
        return None
    candidates: list[object | None] = [
        getattr(expression, "key", None),
        getattr(expression, "name", None),
    ]
    element = expression
    while hasattr(element, "element"):
        element = element.element
        candidates.extend(
            (getattr(element, "key", None), getattr(element, "name", None))
        )
    candidates.append(
        _normalize_index_expression(
            expression,
            table_name=table_name,
            dialect=dialect,
        )
    )
    return _index_mapping_value(configured_ops, candidates)


def _index_mapping_value(
    mapping: object, candidates: Sequence[object | None]
) -> object | None:
    if not hasattr(mapping, "get"):
        return None
    for candidate in candidates:
        if candidate is None:
            continue
        value = mapping.get(candidate)
        if value is not None:
            return value
        value = mapping.get(str(candidate))
        if value is not None:
            return value
    return None


def _index_term_signature(
    expression: object,
    *,
    table_name: str,
    sorting: Sequence[object] = (),
    opclass: object | None = None,
    dialect: sa.Dialect | None = None,
) -> _IndexTermSignature:
    normalized = _normalize_index_expression(
        expression,
        table_name=table_name,
        dialect=dialect,
    )
    nulls_match = re.search(r"\s+nulls\s+(first|last)\s*$", normalized)
    explicit_nulls = nulls_match.group(1) if nulls_match else None
    if nulls_match:
        normalized = normalized[: nulls_match.start()].strip()
    direction_match = re.search(r"\s+(asc|desc)\s*$", normalized)
    direction = direction_match.group(1) if direction_match else "asc"
    if direction_match:
        normalized = normalized[: direction_match.start()].strip()

    normalized_sorting = {str(item).casefold() for item in sorting}
    if "desc" in normalized_sorting:
        direction = "desc"
    elif "asc" in normalized_sorting:
        direction = "asc"
    if "nulls_first" in normalized_sorting:
        explicit_nulls = "first"
    elif "nulls_last" in normalized_sorting:
        explicit_nulls = "last"
    nulls = explicit_nulls or ("first" if direction == "desc" else "last")
    normalized_opclass = (
        "<default>"
        if opclass is None
        else " ".join(str(opclass).casefold().replace('"', "").split())
    )
    return normalized, direction, nulls, normalized_opclass


def _normalize_index_expression(
    expression: object,
    *,
    table_name: str,
    dialect: sa.Dialect | None = None,
) -> str:
    if hasattr(expression, "compile"):
        value = str(
            expression.compile(
                dialect=dialect or postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
    else:
        value = str(expression)
    normalized = " ".join(value.casefold().replace('"', "").split())
    return re.sub(
        rf"\b{re.escape(table_name.casefold())}\.",
        "",
        normalized,
    )


def _normalize_access_method(method: object | None) -> str:
    if not method:
        return "btree"
    return " ".join(str(method).casefold().split())


def _normalize_predicate(predicate: object | None) -> str:
    if predicate is None:
        return ""
    value = " ".join(str(predicate).lower().replace('"', "").split())
    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    return value


def _format_index_signature(
    signature: _IndexSignature,
) -> str:
    name, terms, unique, predicate, access_method, include, nulls_not_distinct = (
        signature
    )
    kind = "UNIQUE INDEX" if unique else "INDEX"
    where = f" WHERE {predicate}" if predicate else ""
    include_clause = f" INCLUDE ({', '.join(include)})" if include else ""
    nulls_clause = " NULLS NOT DISTINCT" if nulls_not_distinct else ""
    formatted_terms = ", ".join(
        f"{expression} {direction.upper()} NULLS {nulls.upper()} OPCLASS {opclass}"
        for expression, direction, nulls, opclass in terms
    )
    return (
        f"{name} {kind} USING {access_method} ({formatted_terms})"
        f"{include_clause}{nulls_clause}{where}"
    )


def _index_signature_sort_key(
    signature: _IndexSignature,
) -> _IndexSignature:
    return signature


def _metadata_index_fingerprint(index: sa.Index) -> str:
    signature = next(
        iter(
            _metadata_index_signatures(
                {index},
                dialect=postgresql.dialect(),
                table_name=index.table.name,
            )
        )
    )
    return _format_index_signature(signature) + " STATE VALID READY LIVE"
