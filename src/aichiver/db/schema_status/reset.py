from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection

from aichiver.db.schema_status.report import (
    _assert_active,
    _require_postgresql_connection,
    build_schema_status,
)
from aichiver.db.session import commit_outcome_may_be_unknown
from aichiver.execution_gates.context import ExecutionFence
from aichiver.execution_gates.gates import DataTransactionFence
from aichiver.execution_gates.gates.postgres import (
    acquire_sqlalchemy_data_transaction_fence,
)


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
    project_root = Path(__file__).resolve().parents[4]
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
        sa.text("DROP FUNCTION IF EXISTS public.aichiver_project_second(timestamptz)")
    )


def _qualified_table(
    preparer: sa.sql.compiler.IdentifierPreparer,
    table_name: str,
    *,
    schema_name: str | None,
) -> str:
    table = preparer.quote(table_name)
    return f"{preparer.quote_schema(schema_name)}.{table}" if schema_name else table
