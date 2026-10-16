from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aichiver.db.models import Base
from aichiver.db.schema import PROJECT_SECOND_FUNCTION_BODY, PROJECT_SECOND_FUNCTION_NAME

ALEMBIC_VERSION_TABLE = "alembic_version"

_POSTGRESQL_QUOTED_TOKEN_RE = re.compile(r"""('(?:[^']|'')*'|"(?:[^"]|"")*")""")
_POSTGRESQL_LITERAL_CAST_RE = re.compile(
    r"(.+)::\s*(?:pg_catalog\.)?"
    r"(smallint|integer|bigint|int2|int4|int8|int|boolean|bool)$"
)


@dataclass(frozen=True, slots=True)
class TableStatus:
    actual_tables: frozenset[str]
    compared_tables: tuple[str, ...]
    revisions: list[str]
    missing_tables: list[str]
    extra_tables: list[str]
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
    primary_key_drift: dict[str, list[str]] = {}
    column_layout_drift: dict[str, list[str]] = {}
    compared_tables = tuple(sorted(expected_tables & actual_tables))

    for table_name in compared_tables:
        table = Base.metadata.tables[table_name]
        actual_column_rows = inspector.get_columns(table_name)

        table_primary_key_drift = _primary_key_drift(
            table,
            inspector.get_pk_constraint(table_name),
        )
        if table_primary_key_drift:
            primary_key_drift[table_name] = table_primary_key_drift

        layout_drift = _column_layout_drift(
            table,
            actual_column_rows,
        )
        if layout_drift:
            column_layout_drift[table_name] = layout_drift

    return TableStatus(
        actual_tables=frozenset(actual_tables),
        compared_tables=compared_tables,
        revisions=_read_alembic_revisions(connection, inspector),
        missing_tables=sorted(expected_tables - actual_tables),
        extra_tables=sorted(actual_tables - expected_tables - {ALEMBIC_VERSION_TABLE}),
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
            {"function_name": PROJECT_SECOND_FUNCTION_NAME},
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
        PROJECT_SECOND_FUNCTION_BODY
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
) -> list[str]:
    drift: list[str] = []
    expected_names = [column.name for column in table.columns]
    actual_names = [str(column["name"]) for column in actual_columns]
    if set(expected_names) == set(actual_names) and expected_names != actual_names:
        drift.append(f"column order is {actual_names!r}; expected {expected_names!r}")

    actual_by_name = {column["name"]: column for column in actual_columns}
    for column in table.columns:
        actual = actual_by_name.get(column.name)
        if actual is None or column.identity is not None:
            continue
        default = column.server_default
        expected = _normalize_default(default.arg) if default is not None else None
        observed = _normalize_default(actual.get("default"))
        if expected != observed:
            drift.append(f"{column.name} default is {observed!r}; expected {expected!r}")
    return drift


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


def _normalize_default(value: object | None) -> str | None:
    if value is None:
        return None
    # PostgreSQL folds unquoted SQL, but literals and quoted identifiers retain
    # their spelling and whitespace. Never evaluate a default to compare it.
    fragments = _POSTGRESQL_QUOTED_TOKEN_RE.split(str(value))
    normalized = "".join(
        fragment if index % 2 else re.sub(r"\s+", " ", fragment.casefold())
        for index, fragment in enumerate(fragments)
    ).strip()
    normalized = _strip_default_outer_parentheses(normalized)
    normalized = re.sub(
        r'^(?:"public"|public)\.(?=aichiver_project_second\()',
        "",
        normalized,
    )
    cast = _POSTGRESQL_LITERAL_CAST_RE.fullmatch(normalized)
    if cast is not None:
        literal = _strip_default_outer_parentheses(cast[1].strip())
        cast_type = cast[2]
        if cast_type in {"boolean", "bool"}:
            if literal in {"true", "false"}:
                return literal
        elif re.fullmatch(r"[+-]?[0-9]+", literal):
            return literal
    # Cast chains and cross-type casts can change values (100::boolean::integer
    # is 1). Only the direct, same-kind literal casts above are equivalent.
    return normalized
