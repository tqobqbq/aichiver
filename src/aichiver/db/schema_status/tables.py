from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aichiver.db.models import Base
from aichiver.db.sequence_policy import SEQUENCE_CACHE_BY_COLUMN

ALEMBIC_VERSION_TABLE = "alembic_version"

_POSTGRESQL_TRAILING_CAST_RE = re.compile(
    r"""
    ::
    (?:(?:"[^"]+"|[a-z_][a-z0-9_$]*)\.)?
    (?:"[^"]+"|[a-z_][a-z0-9_$]*)
    (?:\s+(?:"[^"]+"|[a-z_][a-z0-9_$]*))*
    (?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?
    (?:\s*\[\s*\])*
    \s*$
    """,
    re.IGNORECASE | re.VERBOSE,
)

_PROJECT_SECOND_FUNCTION_NAME = "aichiver_project_second"
_PROJECT_SECOND_FUNCTION_BODY = """
DECLARE
    encoded numeric;
BEGIN
    encoded := floor(
        EXTRACT(
            EPOCH FROM (
                value - TIMESTAMPTZ '2026-08-01 00:00:00+00'
            )
        )
    );
    IF encoded < 0 OR encoded > 2147483647 THEN
        RAISE EXCEPTION 'timestamp is outside the ProjectSecond horizon: %', value
            USING ERRCODE = '22003';
    END IF;
    RETURN encoded::integer;
END;
"""
PROJECT_SECOND_FUNCTION_SQL = f"""
CREATE OR REPLACE FUNCTION public.{_PROJECT_SECOND_FUNCTION_NAME}(value timestamptz)
RETURNS integer
LANGUAGE plpgsql
IMMUTABLE
STRICT
PARALLEL SAFE
SET search_path = ''
AS $aichiver_project_second$
{_PROJECT_SECOND_FUNCTION_BODY.strip()}
$aichiver_project_second$
"""


@dataclass(frozen=True, slots=True)
class TableStatus:
    actual_tables: frozenset[str]
    compared_tables: tuple[str, ...]
    revisions: list[str]
    missing_tables: list[str]
    extra_tables: list[str]
    missing_columns: dict[str, list[str]]
    extra_columns: dict[str, list[str]]
    primary_key_drift: dict[str, list[str]]
    column_layout_drift: dict[str, list[str]]
    project_second_function_drift: list[str]
    capture_storage_drift: list[str]
    table_persistence_drift: list[str]


def inspect_tables(
    connection: Connection,
    inspector: sa.Inspector,
) -> TableStatus:
    actual_tables = set(inspector.get_table_names())
    expected_tables = set(Base.metadata.tables)
    missing_columns: dict[str, list[str]] = {}
    extra_columns: dict[str, list[str]] = {}
    primary_key_drift: dict[str, list[str]] = {}
    column_layout_drift: dict[str, list[str]] = {}
    compared_tables = tuple(sorted(expected_tables & actual_tables))

    for table_name in compared_tables:
        table = Base.metadata.tables[table_name]
        expected_columns = set(table.columns.keys())
        actual_column_rows = inspector.get_columns(table_name)
        actual_columns = {column["name"] for column in actual_column_rows}
        missing = sorted(expected_columns - actual_columns)
        extra = sorted(actual_columns - expected_columns)
        if missing:
            missing_columns[table_name] = missing
        if extra:
            extra_columns[table_name] = extra

        table_primary_key_drift = _primary_key_drift(
            table,
            inspector.get_pk_constraint(table_name),
        )
        if table_primary_key_drift:
            primary_key_drift[table_name] = table_primary_key_drift

        layout_drift = _column_layout_drift(
            table,
            actual_column_rows,
            dialect=connection.dialect,
        )
        if layout_drift:
            column_layout_drift[table_name] = layout_drift

    return TableStatus(
        actual_tables=frozenset(actual_tables),
        compared_tables=compared_tables,
        revisions=_read_alembic_revisions(connection, inspector),
        missing_tables=sorted(expected_tables - actual_tables),
        extra_tables=sorted(actual_tables - expected_tables - {ALEMBIC_VERSION_TABLE}),
        missing_columns=missing_columns,
        extra_columns=extra_columns,
        primary_key_drift=primary_key_drift,
        column_layout_drift=column_layout_drift,
        project_second_function_drift=_project_second_function_drift(connection),
        capture_storage_drift=_capture_storage_drift(connection, actual_tables),
        table_persistence_drift=_table_persistence_drift(
            connection,
            actual_tables,
        ),
    )


def _read_alembic_revisions(
    connection: Connection, inspector: sa.Inspector
) -> list[str]:
    if not inspector.has_table(ALEMBIC_VERSION_TABLE):
        return []
    rows = connection.execute(
        sa.text(f"SELECT version_num FROM {ALEMBIC_VERSION_TABLE} ORDER BY version_num")
    ).scalars()
    return [str(row) for row in rows]


def _project_second_function_drift(connection: Connection) -> list[str]:
    rows = (
        connection.execute(
            sa.text("""
            SELECT
                pg_catalog.oidvectortypes(p.proargtypes) AS argument_types,
                pg_catalog.format_type(p.prorettype, NULL) AS result_type,
                l.lanname AS language,
                p.provolatile AS volatility,
                p.proisstrict AS is_strict,
                p.proparallel AS parallel_safety,
                p.prosecdef AS security_definer,
                p.proleakproof AS leakproof,
                p.proconfig AS configuration,
                p.proacl::text AS acl,
                p.prosrc AS body
            FROM pg_catalog.pg_proc AS p
            JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
            JOIN pg_catalog.pg_language AS l ON l.oid = p.prolang
            WHERE n.nspname = 'public'
              AND p.proname = :function_name
            ORDER BY pg_catalog.oidvectortypes(p.proargtypes)
            """),
            {"function_name": _PROJECT_SECOND_FUNCTION_NAME},
        )
        .mappings()
        .all()
    )
    if not rows:
        return ["public.aichiver_project_second(timestamptz) is missing"]

    drift: list[str] = []
    if len(rows) != 1:
        drift.append(f"expected exactly one overload, found {len(rows)}")
    expected = {
        "argument_types": "timestamp with time zone",
        "result_type": "integer",
        "language": "plpgsql",
        "volatility": "i",
        "is_strict": True,
        "parallel_safety": "s",
        "security_definer": False,
        "leakproof": False,
        "configuration": ['search_path=""'],
        # NULL is PostgreSQL's canonical default ACL: PUBLIC may execute and
        # the owner retains implicit control. Schema USAGE remains a separate
        # deployment-role grant.
        "acl": None,
    }
    matching = [
        row for row in rows if row["argument_types"] == expected["argument_types"]
    ]
    if len(matching) != 1:
        drift.append("the canonical timestamptz signature is missing or duplicated")
        return drift
    row = matching[0]
    for field, expected_value in expected.items():
        actual_value = row[field]
        if actual_value != expected_value:
            drift.append(f"{field} is {actual_value!r}; expected {expected_value!r}")
    if _normalize_function_body(row["body"]) != _normalize_function_body(
        _PROJECT_SECOND_FUNCTION_BODY
    ):
        drift.append("function body differs from the frozen ProjectSecond codec")
    return drift


def _normalize_function_body(body: object) -> str:
    return " ".join(str(body).split())


def _capture_storage_drift(
    connection: Connection,
    actual_tables: set[str],
) -> list[str]:
    capture_tables = {"get_captures", "post_captures"} & actual_tables
    if not capture_tables:
        return []
    rows = connection.execute(sa.text("""
            SELECT c.relname, c.relkind, c.relispartition
            FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema()
              AND c.relname IN ('get_captures', 'post_captures')
            """)).mappings()
    by_name = {str(row["relname"]): row for row in rows}
    drift: list[str] = []
    for table_name in sorted(capture_tables):
        row = by_name.get(table_name)
        if row is None:
            drift.append(f"{table_name} catalog row is missing")
        elif row["relkind"] != "r" or row["relispartition"] is not False:
            drift.append(
                f"{table_name} must be an ordinary non-partition table "
                f"(relkind={row['relkind']!r}, "
                f"relispartition={row['relispartition']!r})"
            )
    return drift


def _table_persistence_drift(
    connection: Connection,
    actual_tables: set[str],
) -> list[str]:
    expected_tables = (
        set(Base.metadata.tables) | {ALEMBIC_VERSION_TABLE}
    ) & actual_tables
    if not expected_tables:
        return []
    rows = connection.execute(
        sa.text("""
            SELECT c.relname, c.relpersistence
            FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema()
              AND c.relname = ANY(:table_names)
            """),
        {"table_names": sorted(expected_tables)},
    ).mappings()
    by_name = {str(row["relname"]): str(row["relpersistence"]) for row in rows}
    drift: list[str] = []
    for table_name in sorted(expected_tables):
        persistence = by_name.get(table_name)
        if persistence is None:
            drift.append(f"{table_name} catalog row is missing")
        elif persistence != "p":
            kind = {"u": "unlogged", "t": "temporary"}.get(
                persistence,
                persistence,
            )
            drift.append(f"{table_name} persistence is {kind!r}; expected 'permanent'")
    return drift


def _primary_key_drift(
    table: sa.Table,
    actual_constraint: dict[str, object],
) -> list[str]:
    expected_columns = tuple(column.name for column in table.primary_key.columns)
    actual_columns = tuple(
        str(column) for column in (actual_constraint.get("constrained_columns") or ())
    )
    if actual_columns == expected_columns:
        return []
    if not actual_columns:
        return [
            "primary key is missing; expected "
            f"({_format_column_names(expected_columns)})"
        ]
    return [
        f"primary key columns are ({_format_column_names(actual_columns)}); "
        f"expected ({_format_column_names(expected_columns)})"
    ]


def _format_column_names(columns: Sequence[str]) -> str:
    return ", ".join(columns) or "<none>"


def _column_layout_drift(
    table: sa.Table,
    actual_columns: Sequence[dict[str, object]],
    *,
    dialect: sa.Dialect,
) -> list[str]:
    drift: list[str] = []
    expected_names = [column.name for column in table.columns]
    actual_names = [str(column["name"]) for column in actual_columns]
    if set(expected_names) == set(actual_names) and expected_names != actual_names:
        drift.append(f"column order is {actual_names!r}; expected {expected_names!r}")

    actual_by_name = {str(column["name"]): column for column in actual_columns}
    for column in table.columns:
        actual = actual_by_name.get(column.name)
        if actual is None:
            continue
        expected_type = _normalize_type_name(column.type.compile(dialect=dialect))
        actual_type = _normalize_type_name(
            actual["type"].compile(dialect=dialect)  # type: ignore[union-attr]
        )
        if actual_type != expected_type:
            drift.append(
                f"{column.name} type is {actual_type}; expected {expected_type}"
            )
        actual_nullable = bool(actual["nullable"])
        if actual_nullable is not column.nullable:
            drift.append(
                f"{column.name} nullable is {actual_nullable}; "
                f"expected {column.nullable}"
            )
        if not _is_sequence_managed_column(table, column):
            expected_default = _metadata_server_default(column)
            actual_default = _normalize_default(actual.get("default"))
            if actual_default != expected_default:
                if (
                    table.name in {"artifacts", "get_captures", "post_captures"}
                    and column.name == "id"
                    and expected_default is None
                ):
                    drift.append(
                        "id must not have a sequence/default, found "
                        f"{actual_default!r}"
                    )
                else:
                    drift.append(
                        f"{column.name} default is {actual_default!r}; "
                        f"expected {expected_default!r}"
                    )
    return drift


def _is_sequence_managed_column(
    table: sa.Table,
    column: sa.Column[object],
) -> bool:
    identity = f"{table.name}.{column.name}"
    return identity in SEQUENCE_CACHE_BY_COLUMN or column.identity is not None


def _metadata_server_default(column: sa.Column[object]) -> str | None:
    default = column.server_default
    if default is None or isinstance(default, sa.Identity):
        return None
    return _normalize_default(default.arg)


def _strip_default_outer_parentheses(value: str) -> str:
    while _has_single_outer_parentheses(value):
        value = value[1:-1].strip()
    return value


def _has_single_outer_parentheses(value: str) -> bool:
    if len(value) < 2 or value[0] != "(" or value[-1] != ")":
        return False
    depth = 0
    quote: str | None = None
    index = 0
    while index < len(value):
        character = value[index]
        if quote is not None:
            if character == quote:
                if index + 1 < len(value) and value[index + 1] == quote:
                    index += 2
                    continue
                quote = None
        elif character in {"'", '"'}:
            quote = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth == 0 and index != len(value) - 1:
                return False
            if depth < 0:
                return False
        index += 1
    return depth == 0 and quote is None


def _normalize_type_name(value: object) -> str:
    return " ".join(str(value).upper().split())


def _normalize_default(value: object | None) -> str | None:
    if value is None:
        return None
    normalized = " ".join(str(value).casefold().split())
    normalized = re.sub(r'(?:(?:"public")|public)\s*\.', "", normalized)
    while True:
        previous = normalized
        normalized = _strip_default_outer_parentheses(normalized)
        normalized = _POSTGRESQL_TRAILING_CAST_RE.sub("", normalized).strip()
        if normalized == previous:
            break
    return normalized
