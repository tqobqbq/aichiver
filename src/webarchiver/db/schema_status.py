from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from pathlib import Path
from typing import TypeAlias

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection, Engine

from webarchiver.db.models import Base
from webarchiver.db.sequence_policy import SEQUENCE_CACHE_BY_COLUMN
from webarchiver.db.session import commit_outcome_may_be_unknown
from webarchiver.route_packages.execution_context import (
    ExecutionFence,
    ExecutionScopeRequired,
)
from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.route_packages.postgres_gates import (
    acquire_sqlalchemy_data_transaction_fence,
)

ALEMBIC_VERSION_TABLE = "alembic_version"
FINAL_SCHEMA_REVISION = "0001_fresh_schema"
MINIMUM_POSTGRESQL_VERSION_NUM = 180000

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

_PROJECT_SECOND_FUNCTION_NAME = "webarchiver_project_second"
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
AS $webarchiver_project_second$
{_PROJECT_SECOND_FUNCTION_BODY.strip()}
$webarchiver_project_second$
"""


def build_schema_status(
    bind: Engine | Connection,
    *,
    execution_scope: ExecutionFence | None = None,
) -> dict[str, object]:
    connection, close = _connection(bind, execution_scope=execution_scope)
    try:
        server_version_num = _require_postgresql_connection(connection)
        server_version = str(
            connection.scalar(sa.text("SELECT current_setting('server_version')"))
        )
        current_schema = str(connection.scalar(sa.text("SELECT current_schema()")))
        database_owner = _database_owner(connection)
        inspector = sa.inspect(connection)
        actual_tables = set(inspector.get_table_names())
        expected_tables = set(Base.metadata.tables)
        index_catalog_states = _index_catalog_states(connection)
        foreign_key_catalog_states = _foreign_key_catalog_states(connection)

        missing_tables = sorted(expected_tables - actual_tables)
        extra_tables = sorted(actual_tables - expected_tables - {ALEMBIC_VERSION_TABLE})
        missing_columns: dict[str, list[str]] = {}
        extra_columns: dict[str, list[str]] = {}
        missing_indexes: dict[str, list[str]] = {}
        extra_indexes: dict[str, list[str]] = {}
        extra_unique_indexes: dict[str, list[str]] = {}
        index_catalog_drift: dict[str, list[str]] = {}
        missing_unique_constraints: dict[str, list[str]] = {}
        extra_unique_constraints: dict[str, list[str]] = {}
        missing_foreign_keys: dict[str, list[str]] = {}
        extra_foreign_keys: dict[str, list[str]] = {}
        missing_check_constraints: dict[str, list[str]] = {}
        extra_check_constraints: dict[str, list[str]] = {}
        primary_key_drift: dict[str, list[str]] = {}
        column_layout_drift: dict[str, list[str]] = {}
        compared_tables = sorted(expected_tables & actual_tables)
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
            expected_indexes = _metadata_index_signatures(
                table.indexes,
                dialect=connection.dialect,
                table_name=table_name,
            )
            actual_indexes = _actual_index_signatures(
                inspector,
                table_name,
                dialect=connection.dialect.name,
            )
            missing_table_indexes = sorted(
                expected_indexes - actual_indexes,
                key=_index_signature_sort_key,
            )
            extra_table_indexes = sorted(
                actual_indexes - expected_indexes,
                key=_index_signature_sort_key,
            )
            if missing_table_indexes:
                missing_indexes[table_name] = [
                    _format_index_signature(signature)
                    for signature in missing_table_indexes
                ]
            if extra_table_indexes:
                extra_indexes[table_name] = [
                    _format_index_signature(signature)
                    for signature in extra_table_indexes
                ]
                semantic_indexes = [
                    signature for signature in extra_table_indexes if signature[2]
                ]
                if semantic_indexes:
                    extra_unique_indexes[table_name] = [
                        _format_index_signature(signature)
                        for signature in semantic_indexes
                    ]
            table_index_catalog_drift = _required_index_catalog_drift(
                table,
                index_catalog_states,
            )
            if table_index_catalog_drift:
                index_catalog_drift[table_name] = table_index_catalog_drift
            expected_uniques = _metadata_unique_signatures(table)
            actual_uniques = _actual_unique_signatures(inspector, table_name)
            missing_table_uniques = sorted(expected_uniques - actual_uniques)
            extra_table_uniques = sorted(actual_uniques - expected_uniques)
            if missing_table_uniques:
                missing_unique_constraints[table_name] = [
                    _format_unique_signature(signature)
                    for signature in missing_table_uniques
                ]
            if extra_table_uniques:
                extra_unique_constraints[table_name] = [
                    _format_unique_signature(signature)
                    for signature in extra_table_uniques
                ]
            expected_foreign_keys = _metadata_foreign_key_signatures(table)
            actual_foreign_keys = _actual_foreign_key_signatures(
                inspector,
                table_name,
                current_schema=current_schema,
                catalog_states=foreign_key_catalog_states,
            )
            missing_table_foreign_keys = sorted(
                expected_foreign_keys - actual_foreign_keys
            )
            extra_table_foreign_keys = sorted(
                actual_foreign_keys - expected_foreign_keys
            )
            if missing_table_foreign_keys:
                missing_foreign_keys[table_name] = [
                    _format_foreign_key_signature(signature)
                    for signature in missing_table_foreign_keys
                ]
            if extra_table_foreign_keys:
                extra_foreign_keys[table_name] = [
                    _format_foreign_key_signature(signature)
                    for signature in extra_table_foreign_keys
                ]
            expected_checks = _metadata_check_signatures(table)
            actual_checks = _actual_check_signatures(inspector, table_name)
            missing_table_checks = sorted(
                expected_checks - actual_checks,
                key=_check_signature_sort_key,
            )
            extra_table_checks = sorted(
                actual_checks - expected_checks,
                key=_check_signature_sort_key,
            )
            if missing_table_checks:
                missing_check_constraints[table_name] = [
                    _format_check_signature(signature)
                    for signature in missing_table_checks
                ]
            if extra_table_checks:
                extra_check_constraints[table_name] = [
                    _format_check_signature(signature)
                    for signature in extra_table_checks
                ]

        revisions = _read_alembic_revisions(connection, inspector)
        project_second_function_drift = _project_second_function_drift(connection)
        owner_drift = _owner_drift(
            connection,
            actual_tables,
            expected_owner=database_owner,
        )
        capture_storage_drift = _capture_storage_drift(connection, actual_tables)
        table_persistence_drift = _table_persistence_drift(
            connection,
            actual_tables,
        )
        sequence_policy_drift = _sequence_policy_drift(
            connection,
            actual_tables,
            expected_owner=database_owner,
        )
        owner_drift = sorted(
            owner_drift
            + [
                item
                for item in sequence_policy_drift
                if " sequence owner is " in item
            ]
        )
        project_second_function_ready = not project_second_function_drift
        capture_storage_ready = not capture_storage_drift
        table_persistence_ready = not table_persistence_drift
        owner_ready = not owner_drift
        sequence_policy_ready = not sequence_policy_drift
        current_revision = revisions[0] if len(revisions) == 1 else None
        revision_ready = revisions == [FINAL_SCHEMA_REVISION]
        structure_ready = not any(
            (
                missing_tables,
                missing_columns,
                extra_columns,
                missing_indexes,
                extra_unique_indexes,
                index_catalog_drift,
                missing_unique_constraints,
                extra_unique_constraints,
                missing_foreign_keys,
                extra_foreign_keys,
                missing_check_constraints,
                extra_check_constraints,
                primary_key_drift,
                column_layout_drift,
                project_second_function_drift,
                capture_storage_drift,
                table_persistence_drift,
                owner_drift,
                sequence_policy_drift,
            )
        )
        ready = revision_ready and structure_ready
        reasons = _schema_reasons(
            revision_ready=revision_ready,
            revisions=revisions,
            missing_tables=missing_tables,
            missing_columns=missing_columns,
            extra_columns=extra_columns,
            missing_indexes=missing_indexes,
            extra_unique_indexes=extra_unique_indexes,
            index_catalog_drift=index_catalog_drift,
            missing_unique_constraints=missing_unique_constraints,
            extra_unique_constraints=extra_unique_constraints,
            missing_foreign_keys=missing_foreign_keys,
            extra_foreign_keys=extra_foreign_keys,
            missing_check_constraints=missing_check_constraints,
            extra_check_constraints=extra_check_constraints,
            primary_key_drift=primary_key_drift,
            column_layout_drift=column_layout_drift,
            project_second_function_drift=project_second_function_drift,
            capture_storage_drift=capture_storage_drift,
            table_persistence_drift=table_persistence_drift,
            owner_drift=owner_drift,
            sequence_policy_drift=sequence_policy_drift,
        )
        return {
            "status": "ready" if ready else "not_ready",
            "expected_revision": FINAL_SCHEMA_REVISION,
            "current_revision": current_revision,
            "revisions": revisions,
            "revision_ready": revision_ready,
            "structure_ready": structure_ready,
            "postgresql_version": server_version,
            "postgresql_version_num": server_version_num,
            "database_owner": database_owner,
            "project_second_function_ready": project_second_function_ready,
            "project_second_function_drift": project_second_function_drift,
            "capture_storage_ready": capture_storage_ready,
            "capture_storage_drift": capture_storage_drift,
            "table_persistence_ready": table_persistence_ready,
            "table_persistence_drift": table_persistence_drift,
            "owner_ready": owner_ready,
            "owner_drift": owner_drift,
            "sequence_policy_ready": sequence_policy_ready,
            "sequence_policy_drift": sequence_policy_drift,
            "fingerprint": _metadata_fingerprint(),
            "missing_tables": missing_tables,
            "extra_tables": extra_tables,
            "missing_columns": missing_columns,
            "extra_columns": extra_columns,
            "missing_indexes": missing_indexes,
            "extra_indexes": extra_indexes,
            "extra_unique_indexes": extra_unique_indexes,
            "index_catalog_drift": index_catalog_drift,
            "missing_unique_constraints": missing_unique_constraints,
            "extra_unique_constraints": extra_unique_constraints,
            "missing_foreign_keys": missing_foreign_keys,
            "extra_foreign_keys": extra_foreign_keys,
            "missing_check_constraints": missing_check_constraints,
            "extra_check_constraints": extra_check_constraints,
            "primary_key_drift": primary_key_drift,
            "column_layout_drift": column_layout_drift,
            "reasons": reasons or ["database schema matches ORM metadata"],
        }
    finally:
        if close:
            _close_connection(connection, execution_scope)


def reset_schema(
    connection: Connection,
    *,
    execution_scope: ExecutionFence,
) -> dict[str, object]:
    if not isinstance(connection, Connection):
        raise TypeError("schema reset requires an explicit SQLAlchemy Connection")
    _require_postgresql_connection(connection)
    transaction = None
    commit_started = False
    try:
        _assert_active(execution_scope)
        transaction = connection.begin()
        _acquire_schema_reset_fence(connection)
        _drop_existing_tables(connection)
        _upgrade_to_head(connection)
        _assert_active(execution_scope)
        commit_started = True
        transaction.commit()
    except BaseException as failure:
        if commit_started and commit_outcome_may_be_unknown(failure):
            execution_scope.quarantine(failure)
            raise
        if transaction is None:
            raise
        try:
            transaction.rollback()
        except BaseException as rollback_failure:
            execution_scope.quarantine(rollback_failure)
            raise BaseExceptionGroup(
                "schema reset and rollback both failed",
                [failure, rollback_failure],
            ) from None
        raise
    _assert_active(execution_scope)
    verification = connection.begin()
    try:
        _acquire_schema_reset_fence(connection)
        status = build_schema_status(
            connection,
            execution_scope=execution_scope,
        )
        _assert_active(execution_scope)
        return status
    finally:
        verification.rollback()


def _acquire_schema_reset_fence(connection: Connection) -> None:
    acquire_sqlalchemy_data_transaction_fence(
        connection,
        DataTransactionFence.validation(),
    )


def _upgrade_to_head(connection: Connection) -> None:
    project_root = Path(__file__).resolve().parents[3]
    config = Config(str(project_root / "alembic.ini"))
    config.set_main_option("script_location", str(project_root / "migrations"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


def _drop_existing_tables(connection: Connection) -> None:
    inspector = sa.inspect(connection)
    table_names = sorted(inspector.get_table_names())
    preparer = connection.dialect.identifier_preparer
    schema_name = connection.execute(sa.text("SELECT current_schema()")).scalar()
    for table_name in table_names:
        qualified = _qualified_table(preparer, table_name, schema_name=schema_name)
        connection.execute(sa.text(f"DROP TABLE IF EXISTS {qualified} CASCADE"))
    # Table defaults are the only core dependants, so the exact frozen
    # signature can now be recreated with canonical owner and default ACL.
    connection.execute(
        sa.text(
            "DROP FUNCTION IF EXISTS "
            "public.webarchiver_project_second(timestamptz)"
        )
    )


def _require_postgresql_connection(connection: Connection) -> int:
    if connection.dialect.name != "postgresql":
        raise RuntimeError("schema inspection and reset require PostgreSQL")
    version = connection.dialect.server_version_info
    major = version[0] if version else 0
    minor = version[1] if version and len(version) > 1 else 0
    version_num = major * 10_000 + minor
    if version_num < MINIMUM_POSTGRESQL_VERSION_NUM:
        raise RuntimeError(
            "WebArchiver requires PostgreSQL 18 or newer "
            f"(server_version={version!r})"
        )
    return version_num


def _qualified_table(preparer: sa.sql.compiler.IdentifierPreparer, table_name: str, *, schema_name: str | None) -> str:
    table = preparer.quote(table_name)
    return f"{preparer.quote_schema(schema_name)}.{table}" if schema_name else table


def _connection(
    bind: Engine | Connection,
    *,
    execution_scope: ExecutionFence | None,
) -> tuple[Connection, bool]:
    if isinstance(bind, Engine):
        if execution_scope is None:
            raise ExecutionScopeRequired(
                "opening a schema connection requires an execution fence"
            )
        _assert_active(execution_scope)
        return bind.connect(), True
    return bind, False


def _assert_active(execution_scope: ExecutionFence) -> None:
    try:
        execution_scope.assert_active()
    except BaseException as failure:
        execution_scope.quarantine(failure)
        raise


def _close_connection(
    connection: Connection,
    execution_scope: ExecutionFence | None,
) -> None:
    try:
        connection.close()
    except BaseException as failure:
        if execution_scope is not None:
            execution_scope.quarantine(failure)
        raise


def _read_alembic_revisions(connection: Connection, inspector: sa.Inspector) -> list[str]:
    if not inspector.has_table(ALEMBIC_VERSION_TABLE):
        return []
    rows = connection.execute(
        sa.text(f"SELECT version_num FROM {ALEMBIC_VERSION_TABLE} ORDER BY version_num")
    ).scalars()
    return [str(row) for row in rows]


def _project_second_function_drift(connection: Connection) -> list[str]:
    rows = connection.execute(
        sa.text(
            """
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
            """
        ),
        {"function_name": _PROJECT_SECOND_FUNCTION_NAME},
    ).mappings().all()
    if not rows:
        return ["public.webarchiver_project_second(timestamptz) is missing"]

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
        row
        for row in rows
        if row["argument_types"] == expected["argument_types"]
    ]
    if len(matching) != 1:
        drift.append("the canonical timestamptz signature is missing or duplicated")
        return drift
    row = matching[0]
    for field, expected_value in expected.items():
        actual_value = row[field]
        if actual_value != expected_value:
            drift.append(
                f"{field} is {actual_value!r}; expected {expected_value!r}"
            )
    if _normalize_function_body(row["body"]) != _normalize_function_body(
        _PROJECT_SECOND_FUNCTION_BODY
    ):
        drift.append("function body differs from the frozen ProjectSecond codec")
    return drift


def _normalize_function_body(body: object) -> str:
    return " ".join(str(body).split())


def _database_owner(connection: Connection) -> str:
    owner = connection.scalar(
        sa.text(
            """
            SELECT pg_catalog.pg_get_userbyid(current_database_row.datdba)
            FROM pg_catalog.pg_database AS current_database_row
            WHERE current_database_row.datname = current_database()
            """
        )
    )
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
    schema_row = connection.execute(
        sa.text(
            """
            SELECT schema_namespace.nspname AS schema_name,
                   schema_owner_role.rolname AS object_owner
            FROM pg_catalog.pg_namespace AS schema_namespace
            JOIN pg_catalog.pg_roles AS schema_owner_role
              ON schema_owner_role.oid = schema_namespace.nspowner
            WHERE schema_namespace.nspname = current_schema()
            """
        )
    ).mappings().one_or_none()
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
            sa.text(
                """
                SELECT relation_class.relname AS table_name,
                       pg_catalog.pg_get_userbyid(
                           relation_class.relowner
                       ) AS object_owner
                FROM pg_catalog.pg_class AS relation_class
                JOIN pg_catalog.pg_namespace AS relation_namespace
                  ON relation_namespace.oid = relation_class.relnamespace
                WHERE relation_namespace.nspname = current_schema()
                  AND relation_class.relname = ANY(:table_names)
                """
            ),
            {"table_names": sorted(table_names)},
        ).mappings()
        for row in table_rows:
            observed[f"table {row['table_name']}"] = str(row["object_owner"])

    function_rows = connection.execute(
        sa.text(
            """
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
            """
        ),
        {"function_name": _PROJECT_SECOND_FUNCTION_NAME},
    ).mappings().all()
    if len(function_rows) == 1:
        observed[
            "function public.webarchiver_project_second(timestamptz)"
        ] = str(function_rows[0]["object_owner"])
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


def _capture_storage_drift(
    connection: Connection,
    actual_tables: set[str],
) -> list[str]:
    capture_tables = {"get_captures", "post_captures"} & actual_tables
    if not capture_tables:
        return []
    rows = connection.execute(
        sa.text(
            """
            SELECT c.relname, c.relkind, c.relispartition
            FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema()
              AND c.relname IN ('get_captures', 'post_captures')
            """
        )
    ).mappings()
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
        sa.text(
            """
            SELECT c.relname, c.relpersistence
            FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema()
              AND c.relname = ANY(:table_names)
            """
        ),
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
            drift.append(
                f"{table_name} persistence is {kind!r}; expected 'permanent'"
            )
    return drift


def _sequence_policy_drift(
    connection: Connection,
    actual_tables: set[str],
    *,
    expected_owner: str,
) -> list[str]:
    """Verify every table-owned ID sequence and its reviewed cache policy."""

    rows = connection.execute(
        sa.text(
            """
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
            """
        )
    ).mappings()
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
        drift.append(
            f"{identity} has unexpected owned sequence {row['sequence_name']}"
        )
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


def _schema_reasons(
    *,
    revision_ready: bool,
    revisions: Sequence[str],
    missing_tables: Sequence[str],
    missing_columns: dict[str, list[str]],
    extra_columns: dict[str, list[str]],
    missing_indexes: dict[str, list[str]],
    extra_unique_indexes: dict[str, list[str]],
    index_catalog_drift: dict[str, list[str]],
    missing_unique_constraints: dict[str, list[str]],
    extra_unique_constraints: dict[str, list[str]],
    missing_foreign_keys: dict[str, list[str]],
    extra_foreign_keys: dict[str, list[str]],
    missing_check_constraints: dict[str, list[str]],
    extra_check_constraints: dict[str, list[str]],
    primary_key_drift: dict[str, list[str]],
    column_layout_drift: dict[str, list[str]],
    project_second_function_drift: Sequence[str],
    capture_storage_drift: Sequence[str],
    table_persistence_drift: Sequence[str],
    owner_drift: Sequence[str],
    sequence_policy_drift: Sequence[str],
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
    if extra_columns:
        fragments = [
            f"{table}.{column}"
            for table, columns in sorted(extra_columns.items())
            for column in columns
        ]
        reasons.append(f"Unexpected columns: {', '.join(fragments[:12])}")
    if missing_indexes:
        fragments = [
            f"{table}.{index}"
            for table, indexes in sorted(missing_indexes.items())
            for index in indexes
        ]
        reasons.append(f"Missing indexes: {', '.join(fragments[:8])}")
    if extra_unique_indexes:
        fragments = [
            f"{table}.{index}"
            for table, indexes in sorted(extra_unique_indexes.items())
            for index in indexes
        ]
        reasons.append(f"Unexpected unique indexes: {', '.join(fragments[:8])}")
    if index_catalog_drift:
        fragments = [
            f"{table}.{item}"
            for table, items in sorted(index_catalog_drift.items())
            for item in items
        ]
        reasons.append(f"Index catalog drift: {'; '.join(fragments[:8])}")
    if missing_unique_constraints:
        fragments = [
            f"{table}.{constraint}"
            for table, constraints in sorted(missing_unique_constraints.items())
            for constraint in constraints
        ]
        reasons.append(
            f"Missing or mismatched unique constraints: {', '.join(fragments[:8])}"
        )
    if extra_unique_constraints:
        fragments = [
            f"{table}.{constraint}"
            for table, constraints in sorted(extra_unique_constraints.items())
            for constraint in constraints
        ]
        reasons.append(
            f"Unexpected unique constraints: {', '.join(fragments[:8])}"
        )
    if missing_foreign_keys:
        fragments = [
            f"{table}.{foreign_key}"
            for table, foreign_keys in sorted(missing_foreign_keys.items())
            for foreign_key in foreign_keys
        ]
        reasons.append(
            f"Missing or mismatched foreign keys: {', '.join(fragments[:8])}"
        )
    if extra_foreign_keys:
        fragments = [
            f"{table}.{foreign_key}"
            for table, foreign_keys in sorted(extra_foreign_keys.items())
            for foreign_key in foreign_keys
        ]
        reasons.append(f"Unexpected foreign keys: {', '.join(fragments[:8])}")
    if missing_check_constraints:
        fragments = [
            f"{table}.{constraint}"
            for table, constraints in sorted(missing_check_constraints.items())
            for constraint in constraints
        ]
        reasons.append(
            f"Missing or mismatched check constraints: {', '.join(fragments[:8])}"
        )
    if extra_check_constraints:
        fragments = [
            f"{table}.{constraint}"
            for table, constraints in sorted(extra_check_constraints.items())
            for constraint in constraints
        ]
        reasons.append(
            f"Unexpected check constraints: {', '.join(fragments[:8])}"
        )
    if primary_key_drift:
        fragments = [
            f"{table}: {item}"
            for table, items in sorted(primary_key_drift.items())
            for item in items
        ]
        reasons.append(f"Primary-key drift: {'; '.join(fragments[:12])}")
    if column_layout_drift:
        fragments = [
            f"{table}: {item}"
            for table, items in sorted(column_layout_drift.items())
            for item in items
        ]
        reasons.append(f"Column layout drift: {'; '.join(fragments[:12])}")
    if project_second_function_drift:
        reasons.append(
            "ProjectSecond function drift: "
            + "; ".join(project_second_function_drift[:8])
        )
    if capture_storage_drift:
        reasons.append(
            "Capture storage drift: " + "; ".join(capture_storage_drift[:8])
        )
    if table_persistence_drift:
        reasons.append(
            "Table persistence drift: "
            + "; ".join(table_persistence_drift[:8])
        )
    if owner_drift:
        reasons.append("Owner drift: " + "; ".join(owner_drift[:8]))
    if sequence_policy_drift:
        reasons.append(
            "Sequence policy drift: " + "; ".join(sequence_policy_drift[:8])
        )
    return reasons


def _primary_key_drift(
    table: sa.Table,
    actual_constraint: dict[str, object],
) -> list[str]:
    expected_columns = tuple(column.name for column in table.primary_key.columns)
    actual_columns = tuple(
        str(column)
        for column in (actual_constraint.get("constrained_columns") or ())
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
        drift.append(
            f"column order is {actual_names!r}; expected {expected_names!r}"
        )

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


def _index_catalog_states(
    connection: Connection,
) -> dict[tuple[str, str], tuple[bool, bool, bool]]:
    rows = connection.execute(
        sa.text(
            """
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
            """
        )
    ).mappings()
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
                    options.get("nulls_not_distinct")
                    if options is not None
                    else False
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


def _index_mapping_value(mapping: object, candidates: Sequence[object | None]) -> object | None:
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
        f"{expression} {direction.upper()} NULLS {nulls.upper()} "
        f"OPCLASS {opclass}"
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


def _metadata_unique_signatures(
    table: sa.Table,
) -> set[tuple[str, tuple[str, ...], bool]]:
    return {
        (
            str(constraint.name or "<unnamed>"),
            tuple(column.name for column in constraint.columns),
            bool(
                constraint.dialect_options["postgresql"].get(
                    "nulls_not_distinct"
                )
            ),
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
    rows = connection.execute(
        sa.text(
            """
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
            """
        )
    ).mappings()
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
                tuple(str(column) for column in constraint.get("constrained_columns") or ()),
                _normalize_referred_schema(
                    constraint.get("referred_schema"),
                    current_schema=current_schema,
                ),
                str(constraint.get("referred_table") or "<missing>"),
                tuple(str(column) for column in constraint.get("referred_columns") or ()),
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
        str(expression)
        .lower()
        .replace('"', "")
        .replace("(", " ")
        .replace(")", " ")
        .split()
    )
    parts = normalized.split()
    if len(parts) == 5 and parts[1] == "between" and parts[3] == "and":
        return normalized
    if (
        len(parts) == 7
        and parts[1] == ">="
        and parts[3] == "and"
        and parts[4] == parts[0]
        and parts[5] == "<="
    ):
        return f"{parts[0]} between {parts[2]} and {parts[6]}"
    return normalized


def _format_check_signature(signature: tuple[str | None, str]) -> str:
    name, expression = signature
    return f"{name or '<unnamed>'} ({expression})"


def _check_signature_sort_key(
    signature: tuple[str | None, str],
) -> tuple[str, str]:
    name, expression = signature
    return name or "", expression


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
        None
        if identity is None
        else f"always={identity.always}:cache={identity.cache}"
    )
    return (
        f"{column.name}:{_normalize_type_name(column.type.compile(dialect=dialect))}:"
        f"nullable={column.nullable}:primary_key={column.primary_key}:"
        f"autoincrement={column.autoincrement}:default={default!r}:"
        f"identity={identity_signature!r}"
    )
