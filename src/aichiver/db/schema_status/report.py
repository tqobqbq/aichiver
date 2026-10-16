from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from aichiver.db.schema_status.constraints import inspect_constraints
from aichiver.db.schema_status.indexes import inspect_indexes
from aichiver.db.schema_status.metadata import inspect_metadata
from aichiver.db.schema_status.ownership import inspect_ownership
from aichiver.db.schema_status.sequences import inspect_sequences
from aichiver.db.schema_status.tables import inspect_tables

FINAL_SCHEMA_REVISION = "0001_fresh_schema"
MINIMUM_POSTGRESQL_VERSION_NUM = 180000


def build_schema_status(bind: Engine | Connection) -> dict[str, object]:
    close = isinstance(bind, Engine)
    connection = bind.connect() if close else bind
    try:
        server_version_num = _postgresql_version_num(connection)
        inspector = sa.inspect(connection)
        tables = inspect_tables(connection, inspector)
        ownership = inspect_ownership(connection, tables.actual_tables)
        sequences = inspect_sequences(
            connection, tables.actual_tables, expected_owner=ownership.database_owner
        )
        diagnostics = {
            "metadata_drift": inspect_metadata(connection),
            "primary_key_drift": tables.primary_key_drift,
            "column_layout_drift": tables.column_layout_drift,
            "index_catalog_drift": inspect_indexes(connection, inspector, tables.compared_tables),
            "constraint_catalog_drift": inspect_constraints(connection, tables.compared_tables),
            "project_second_function_drift": tables.project_second_function_drift,
            "capture_storage_drift": tables.capture_storage_drift,
            "table_persistence_drift": tables.table_persistence_drift,
            "owner_drift": sorted(ownership.drift + [
                item for item in sequences.drift if " sequence owner is " in item
            ]),
            "sequence_policy_drift": sequences.drift,
        }
        structure_ready = not any(diagnostics.values())
        revision_ready = tables.revisions == [FINAL_SCHEMA_REVISION]
        reasons = []
        if not revision_ready:
            observed = ", ".join(tables.revisions) or "<none>"
            reasons.append(f"Alembic revision is {observed}; expected {FINAL_SCHEMA_REVISION}")
        for category, items in diagnostics.items():
            if isinstance(items, dict):
                items = [f"{table}: {item}" for table, values in items.items() for item in values]
            reasons.extend(f"{category}: {item}" for item in items)
        return {
            "status": "ready" if revision_ready and structure_ready else "not_ready",
            "expected_revision": FINAL_SCHEMA_REVISION,
            "current_revision": tables.revisions[0] if len(tables.revisions) == 1 else None,
            "revisions": tables.revisions,
            "revision_ready": revision_ready,
            "structure_ready": structure_ready,
            "postgresql_version": str(connection.scalar(sa.text("SELECT current_setting('server_version')"))),
            "postgresql_version_num": server_version_num,
            "database_owner": ownership.database_owner,
            "missing_tables": tables.missing_tables,
            "extra_tables": tables.extra_tables,
            **diagnostics,
            "reasons": reasons or ["database schema matches ORM metadata"],
        }
    finally:
        if close:
            connection.close()


def _postgresql_version_num(connection: Connection) -> int:
    version = connection.dialect.server_version_info
    major = version[0] if version else 0
    minor = version[1] if version and len(version) > 1 else 0
    version_num = major * 10_000 + minor
    if version_num < MINIMUM_POSTGRESQL_VERSION_NUM:
        raise RuntimeError(
            "Aichiver requires PostgreSQL 18 or newer " f"(server_version={version!r})"
        )
    return version_num
