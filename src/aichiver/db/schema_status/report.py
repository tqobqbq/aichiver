from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from aichiver.db.schema_status.constraints import inspect_constraints
from aichiver.db.schema_status.fingerprint import _metadata_fingerprint
from aichiver.db.schema_status.indexes import inspect_indexes
from aichiver.db.schema_status.ownership import inspect_ownership
from aichiver.db.schema_status.sequences import inspect_sequences
from aichiver.db.schema_status.tables import inspect_tables
from aichiver.execution_gates.context import (
    ExecutionFence,
    ExecutionScopeRequired,
)

FINAL_SCHEMA_REVISION = "0001_fresh_schema"
MINIMUM_POSTGRESQL_VERSION_NUM = 180000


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
        inspector = sa.inspect(connection)

        tables = inspect_tables(connection, inspector)
        indexes = inspect_indexes(
            connection,
            inspector,
            tables.compared_tables,
        )
        constraints = inspect_constraints(
            connection,
            inspector,
            tables.compared_tables,
            current_schema=current_schema,
        )
        ownership = inspect_ownership(connection, tables.actual_tables)
        sequences = inspect_sequences(
            connection,
            tables.actual_tables,
            expected_owner=ownership.database_owner,
        )
        owner_drift = sorted(
            ownership.drift
            + [item for item in sequences.drift if " sequence owner is " in item]
        )

        project_second_function_ready = not tables.project_second_function_drift
        capture_storage_ready = not tables.capture_storage_drift
        table_persistence_ready = not tables.table_persistence_drift
        owner_ready = not owner_drift
        sequence_policy_ready = not sequences.drift
        current_revision = tables.revisions[0] if len(tables.revisions) == 1 else None
        revision_ready = tables.revisions == [FINAL_SCHEMA_REVISION]
        structure_ready = not any(
            (
                tables.missing_tables,
                tables.missing_columns,
                tables.extra_columns,
                indexes.missing_indexes,
                indexes.extra_unique_indexes,
                indexes.catalog_drift,
                constraints.missing_unique_constraints,
                constraints.extra_unique_constraints,
                constraints.missing_foreign_keys,
                constraints.extra_foreign_keys,
                constraints.missing_check_constraints,
                constraints.extra_check_constraints,
                tables.primary_key_drift,
                tables.column_layout_drift,
                tables.project_second_function_drift,
                tables.capture_storage_drift,
                tables.table_persistence_drift,
                owner_drift,
                sequences.drift,
            )
        )
        ready = revision_ready and structure_ready
        reasons = _schema_reasons(
            revision_ready=revision_ready,
            revisions=tables.revisions,
            missing_tables=tables.missing_tables,
            missing_columns=tables.missing_columns,
            extra_columns=tables.extra_columns,
            missing_indexes=indexes.missing_indexes,
            extra_unique_indexes=indexes.extra_unique_indexes,
            index_catalog_drift=indexes.catalog_drift,
            missing_unique_constraints=constraints.missing_unique_constraints,
            extra_unique_constraints=constraints.extra_unique_constraints,
            missing_foreign_keys=constraints.missing_foreign_keys,
            extra_foreign_keys=constraints.extra_foreign_keys,
            missing_check_constraints=constraints.missing_check_constraints,
            extra_check_constraints=constraints.extra_check_constraints,
            primary_key_drift=tables.primary_key_drift,
            column_layout_drift=tables.column_layout_drift,
            project_second_function_drift=tables.project_second_function_drift,
            capture_storage_drift=tables.capture_storage_drift,
            table_persistence_drift=tables.table_persistence_drift,
            owner_drift=owner_drift,
            sequence_policy_drift=sequences.drift,
        )
        return {
            "status": "ready" if ready else "not_ready",
            "expected_revision": FINAL_SCHEMA_REVISION,
            "current_revision": current_revision,
            "revisions": tables.revisions,
            "revision_ready": revision_ready,
            "structure_ready": structure_ready,
            "postgresql_version": server_version,
            "postgresql_version_num": server_version_num,
            "database_owner": ownership.database_owner,
            "project_second_function_ready": project_second_function_ready,
            "project_second_function_drift": tables.project_second_function_drift,
            "capture_storage_ready": capture_storage_ready,
            "capture_storage_drift": tables.capture_storage_drift,
            "table_persistence_ready": table_persistence_ready,
            "table_persistence_drift": tables.table_persistence_drift,
            "owner_ready": owner_ready,
            "owner_drift": owner_drift,
            "sequence_policy_ready": sequence_policy_ready,
            "sequence_policy_drift": sequences.drift,
            "fingerprint": _metadata_fingerprint(),
            "missing_tables": tables.missing_tables,
            "extra_tables": tables.extra_tables,
            "missing_columns": tables.missing_columns,
            "extra_columns": tables.extra_columns,
            "missing_indexes": indexes.missing_indexes,
            "extra_indexes": indexes.extra_indexes,
            "extra_unique_indexes": indexes.extra_unique_indexes,
            "index_catalog_drift": indexes.catalog_drift,
            "missing_unique_constraints": constraints.missing_unique_constraints,
            "extra_unique_constraints": constraints.extra_unique_constraints,
            "missing_foreign_keys": constraints.missing_foreign_keys,
            "extra_foreign_keys": constraints.extra_foreign_keys,
            "missing_check_constraints": constraints.missing_check_constraints,
            "extra_check_constraints": constraints.extra_check_constraints,
            "primary_key_drift": tables.primary_key_drift,
            "column_layout_drift": tables.column_layout_drift,
            "reasons": reasons or ["database schema matches ORM metadata"],
        }
    finally:
        if close:
            _close_connection(connection, execution_scope)


def _require_postgresql_connection(connection: Connection) -> int:
    if connection.dialect.name != "postgresql":
        raise RuntimeError("schema inspection and reset require PostgreSQL")
    version = connection.dialect.server_version_info
    major = version[0] if version else 0
    minor = version[1] if version and len(version) > 1 else 0
    version_num = major * 10_000 + minor
    if version_num < MINIMUM_POSTGRESQL_VERSION_NUM:
        raise RuntimeError(
            "Aichiver requires PostgreSQL 18 or newer " f"(server_version={version!r})"
        )
    return version_num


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
        reasons.append(
            f"Alembic revision is {observed}; expected {FINAL_SCHEMA_REVISION}"
        )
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
        reasons.append(f"Unexpected unique constraints: {', '.join(fragments[:8])}")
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
        reasons.append(f"Unexpected check constraints: {', '.join(fragments[:8])}")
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
        reasons.append("Capture storage drift: " + "; ".join(capture_storage_drift[:8]))
    if table_persistence_drift:
        reasons.append(
            "Table persistence drift: " + "; ".join(table_persistence_drift[:8])
        )
    if owner_drift:
        reasons.append("Owner drift: " + "; ".join(owner_drift[:8]))
    if sequence_policy_drift:
        reasons.append("Sequence policy drift: " + "; ".join(sequence_policy_drift[:8]))
    return reasons
