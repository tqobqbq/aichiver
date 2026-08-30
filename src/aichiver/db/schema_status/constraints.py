from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeAlias

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aichiver.db.models import Base

_ForeignKeySignature: TypeAlias = tuple[
    tuple[str, ...],
    str,
    str,
    tuple[str, ...],
    str,
    str,
    str,
    bool,
    bool,
    bool,
    bool,
]

_POSTGRESQL_IMPLICIT_CHECK_CAST_RE = re.compile(
    r"::\s*(?:pg_catalog\.)?"
    r"(?:character\s+varying(?:\s*\(\s*\d+\s*\))?|"
    r"double\s+precision|text)"
    r"(?:\s*\[\s*\])?",
    re.IGNORECASE,
)
_BETWEEN_RE = re.compile(
    r"(?P<expression>\b(?:[a-z_][a-z0-9_$]*\s+)?[a-z_][a-z0-9_$]*)"
    r"\s+between\s+(?P<lower>[^\s]+)\s+and\s+(?P<upper>[^\s]+)",
    re.IGNORECASE,
)
_IN_RE = re.compile(
    r"(?P<expression>\b[a-z_][a-z0-9_$]*)\s+in\s+"
    r"(?P<values>'(?:[^']|'')*'(?:\s*,\s*'(?:[^']|'')*')+)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ConstraintStatus:
    missing_unique_constraints: dict[str, list[str]]
    extra_unique_constraints: dict[str, list[str]]
    missing_foreign_keys: dict[str, list[str]]
    extra_foreign_keys: dict[str, list[str]]
    missing_check_constraints: dict[str, list[str]]
    extra_check_constraints: dict[str, list[str]]


def inspect_constraints(
    connection: Connection,
    inspector: sa.Inspector,
    compared_tables: Sequence[str],
    *,
    current_schema: str,
) -> ConstraintStatus:
    catalog_states = _foreign_key_catalog_states(connection)
    missing_unique_constraints: dict[str, list[str]] = {}
    extra_unique_constraints: dict[str, list[str]] = {}
    missing_foreign_keys: dict[str, list[str]] = {}
    extra_foreign_keys: dict[str, list[str]] = {}
    missing_check_constraints: dict[str, list[str]] = {}
    extra_check_constraints: dict[str, list[str]] = {}

    for table_name in compared_tables:
        table = Base.metadata.tables[table_name]
        expected_uniques = _metadata_unique_signatures(table)
        actual_uniques = _actual_unique_signatures(inspector, table_name)
        missing_uniques = sorted(expected_uniques - actual_uniques)
        extra_uniques = sorted(actual_uniques - expected_uniques)
        if missing_uniques:
            missing_unique_constraints[table_name] = [
                _format_unique_signature(signature) for signature in missing_uniques
            ]
        if extra_uniques:
            extra_unique_constraints[table_name] = [
                _format_unique_signature(signature) for signature in extra_uniques
            ]

        expected_foreign_keys = _metadata_foreign_key_signatures(table)
        actual_foreign_keys = _actual_foreign_key_signatures(
            inspector,
            table_name,
            current_schema=current_schema,
            catalog_states=catalog_states,
        )
        missing_fks = sorted(expected_foreign_keys - actual_foreign_keys)
        extra_fks = sorted(actual_foreign_keys - expected_foreign_keys)
        if missing_fks:
            missing_foreign_keys[table_name] = [
                _format_foreign_key_signature(signature) for signature in missing_fks
            ]
        if extra_fks:
            extra_foreign_keys[table_name] = [
                _format_foreign_key_signature(signature) for signature in extra_fks
            ]

        expected_checks = _metadata_check_signatures(table)
        actual_checks = _actual_check_signatures(inspector, table_name)
        missing_checks = sorted(
            expected_checks - actual_checks,
            key=_check_signature_sort_key,
        )
        extra_checks = sorted(
            actual_checks - expected_checks,
            key=_check_signature_sort_key,
        )
        if missing_checks:
            missing_check_constraints[table_name] = [
                _format_check_signature(signature) for signature in missing_checks
            ]
        if extra_checks:
            extra_check_constraints[table_name] = [
                _format_check_signature(signature) for signature in extra_checks
            ]

    return ConstraintStatus(
        missing_unique_constraints=missing_unique_constraints,
        extra_unique_constraints=extra_unique_constraints,
        missing_foreign_keys=missing_foreign_keys,
        extra_foreign_keys=extra_foreign_keys,
        missing_check_constraints=missing_check_constraints,
        extra_check_constraints=extra_check_constraints,
    )


def _metadata_unique_signatures(
    table: sa.Table,
) -> set[tuple[str, tuple[str, ...], bool]]:
    return {
        (
            str(constraint.name or "<unnamed>"),
            tuple(column.name for column in constraint.columns),
            bool(constraint.dialect_options["postgresql"].get("nulls_not_distinct")),
        )
        for constraint in table.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }


def _actual_unique_signatures(
    inspector: sa.Inspector,
    table_name: str,
) -> set[tuple[str, tuple[str, ...], bool]]:
    return {
        (
            str(constraint.get("name") or "<unnamed>"),
            tuple(str(column) for column in constraint.get("column_names") or ()),
            bool(
                (constraint.get("dialect_options") or {}).get(
                    "postgresql_nulls_not_distinct",
                    False,
                )
            ),
        )
        for constraint in inspector.get_unique_constraints(table_name)
    }


def _format_unique_signature(
    signature: tuple[str, tuple[str, ...], bool],
) -> str:
    name, columns, nulls_not_distinct = signature
    nulls_clause = " NULLS NOT DISTINCT" if nulls_not_distinct else ""
    return f"{name} UNIQUE{nulls_clause} ({', '.join(columns)})"


def _foreign_key_catalog_states(
    connection: Connection,
) -> dict[tuple[str, str], tuple[bool, bool]]:
    rows = connection.execute(sa.text("""
            SELECT table_class.relname AS table_name,
                   fk_constraint.conname AS constraint_name,
                   fk_constraint.convalidated AS is_validated,
                   fk_constraint.conenforced AS is_enforced
            FROM pg_catalog.pg_constraint AS fk_constraint
            JOIN pg_catalog.pg_class AS table_class
              ON table_class.oid = fk_constraint.conrelid
            JOIN pg_catalog.pg_namespace AS table_namespace
              ON table_namespace.oid = table_class.relnamespace
            WHERE fk_constraint.contype = 'f'
              AND table_namespace.nspname = current_schema()
            """)).mappings()
    return {
        (str(row["table_name"]), str(row["constraint_name"])): (
            bool(row["is_validated"]),
            bool(row["is_enforced"]),
        )
        for row in rows
    }


def _metadata_foreign_key_signatures(
    table: sa.Table,
) -> set[_ForeignKeySignature]:
    return {
        (
            tuple(element.parent.name for element in constraint.elements),
            _normalize_referred_schema(constraint.referred_table.schema),
            constraint.referred_table.name,
            tuple(element.column.name for element in constraint.elements),
            _normalize_fk_action(constraint.ondelete),
            _normalize_fk_action(constraint.onupdate),
            _normalize_fk_match(constraint.match),
            bool(constraint.deferrable),
            _is_initially_deferred(constraint.initially),
            True,
            True,
        )
        for constraint in table.foreign_key_constraints
    }


def _actual_foreign_key_signatures(
    inspector: sa.Inspector,
    table_name: str,
    *,
    current_schema: str,
    catalog_states: dict[tuple[str, str], tuple[bool, bool]],
) -> set[_ForeignKeySignature]:
    signatures: set[_ForeignKeySignature] = set()
    for constraint in inspector.get_foreign_keys(table_name):
        options = constraint.get("options") or {}
        constraint_name = str(constraint.get("name") or "<unnamed>")
        validated, enforced = catalog_states.get(
            (table_name, constraint_name),
            (False, False),
        )
        signatures.add(
            (
                tuple(
                    str(column)
                    for column in constraint.get("constrained_columns") or ()
                ),
                _normalize_referred_schema(
                    constraint.get("referred_schema"),
                    current_schema=current_schema,
                ),
                str(constraint.get("referred_table") or "<missing>"),
                tuple(
                    str(column) for column in constraint.get("referred_columns") or ()
                ),
                _normalize_fk_action(options.get("ondelete")),
                _normalize_fk_action(options.get("onupdate")),
                _normalize_fk_match(options.get("match")),
                bool(options.get("deferrable", False)),
                _is_initially_deferred(options.get("initially")),
                validated,
                enforced,
            )
        )
    return signatures


def _normalize_referred_schema(
    schema: object | None,
    *,
    current_schema: str | None = None,
) -> str:
    if schema is None or (current_schema is not None and str(schema) == current_schema):
        return "<current>"
    return str(schema)


def _normalize_fk_action(action: object | None) -> str:
    normalized = " ".join(str(action or "NO ACTION").upper().split())
    return "NO ACTION" if normalized == "NO ACTION" else normalized


def _normalize_fk_match(match: object | None) -> str:
    return " ".join(str(match or "NONE").upper().split())


def _is_initially_deferred(initially: object | None) -> bool:
    return " ".join(str(initially or "IMMEDIATE").upper().split()) == "DEFERRED"


def _format_foreign_key_signature(
    signature: _ForeignKeySignature,
) -> str:
    (
        columns,
        referred_schema,
        referred_table,
        referred_columns,
        ondelete,
        onupdate,
        match,
        deferrable,
        initially_deferred,
        validated,
        enforced,
    ) = signature
    deferrability = "DEFERRABLE" if deferrable else "NOT DEFERRABLE"
    initially = "DEFERRED" if initially_deferred else "IMMEDIATE"
    validation = "VALID" if validated else "NOT VALID"
    enforcement = "ENFORCED" if enforced else "NOT ENFORCED"
    return (
        f"FOREIGN KEY ({', '.join(columns)}) REFERENCES "
        f"{referred_schema}.{referred_table} ({', '.join(referred_columns)}) "
        f"MATCH {match} ON DELETE {ondelete} ON UPDATE {onupdate} "
        f"{deferrability} INITIALLY {initially} {validation} {enforcement}"
    )


def _metadata_check_signatures(
    table: sa.Table,
) -> set[tuple[str | None, str]]:
    return {
        (constraint.name, _normalize_check_expression(constraint.sqltext))
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint)
    }


def _actual_check_signatures(
    inspector: sa.Inspector,
    table_name: str,
) -> set[tuple[str | None, str]]:
    signatures: set[tuple[str | None, str]] = set()
    for constraint in inspector.get_check_constraints(table_name):
        expression = _normalize_check_expression(constraint.get("sqltext") or "")
        options = constraint.get("dialect_options") or {}
        enabled_options = (
            sorted(key for key, value in options.items() if value)
            if isinstance(options, dict)
            else []
        )
        if enabled_options:
            expression = f"{expression} [{', '.join(enabled_options)}]"
        name = constraint.get("name")
        signatures.add((str(name) if name is not None else None, expression))
    return signatures


def _normalize_check_expression(expression: object) -> str:
    normalized = " ".join(
        _POSTGRESQL_IMPLICIT_CHECK_CAST_RE.sub("", str(expression))
        .lower()
        .replace('"', "")
        .replace("(", " ")
        .replace(")", " ")
        .split()
    )
    normalized = _BETWEEN_RE.sub(
        lambda match: (
            f"{match.group('expression')} >= {match.group('lower')} and "
            f"{match.group('expression')} <= {match.group('upper')}"
        ),
        normalized,
    )
    return _IN_RE.sub(
        lambda match: (
            f"{match.group('expression')} = any array[{match.group('values')}]"
        ),
        normalized,
    )


def _format_check_signature(signature: tuple[str | None, str]) -> str:
    name, expression = signature
    return f"{name or '<unnamed>'} ({expression})"


def _check_signature_sort_key(
    signature: tuple[str | None, str],
) -> tuple[str, str]:
    name, expression = signature
    return name or "", expression
