"""PostgreSQL transaction-level advisory fence acquisition."""

from __future__ import annotations

from aichiver.execution_gates.gates.models import (
    DataTransactionFence,
    GateKey,
    GateKind,
    GateMode,
)


_MAX_LOCK_ID = (1 << 63) - 1
_DATA_GLOBAL_LOCK_ID = -(1 << 63)


def data_transaction_fence_statements(
    fence: DataTransactionFence,
) -> tuple[tuple[str, tuple[int]], ...]:
    """Return globally ordered xact-lock SQL in the bigint key namespace."""

    if not isinstance(fence, DataTransactionFence):
        raise TypeError("data transaction fence must be a DataTransactionFence")
    statements: list[tuple[str, tuple[int]]] = []
    for key, mode in fence.locks:
        function = (
            "pg_advisory_xact_lock_shared"
            if mode is GateMode.SHARED
            else "pg_advisory_xact_lock"
        )
        statements.append((f"SELECT {function}(%s)", (_lock_id(key),)))
    return tuple(statements)


def acquire_dbapi_data_transaction_fence(
    connection: object,
    fence: DataTransactionFence,
) -> None:
    """Acquire every data fence on an already-open DB-API root transaction."""

    cursor_factory = getattr(connection, "cursor", None)
    if not callable(cursor_factory):
        raise TypeError("data transaction connection must provide cursor()")
    cursor = cursor_factory()
    try:
        for statement, parameters in data_transaction_fence_statements(fence):
            cursor.execute(statement, parameters)
    finally:
        close = getattr(cursor, "close", None)
        if callable(close):
            close()


def acquire_sqlalchemy_data_transaction_fence(
    connection: object,
    fence: DataTransactionFence,
) -> None:
    """Acquire every data fence through an active SQLAlchemy Connection."""

    execute = getattr(connection, "exec_driver_sql", None)
    if not callable(execute):
        raise TypeError("SQLAlchemy data connection must provide exec_driver_sql()")
    for statement, parameters in data_transaction_fence_statements(fence):
        execute(statement, parameters)


def _lock_id(key: GateKey) -> int:
    if not isinstance(key, GateKey):
        raise TypeError("gate key must be a GateKey")
    if key.kind is GateKind.GLOBAL_EXECUTION:
        return _DATA_GLOBAL_LOCK_ID
    package_id = key.package_id
    if package_id is None or package_id > _MAX_LOCK_ID:
        raise ValueError("package id does not fit a PostgreSQL transaction lock key")
    return package_id


__all__ = [
    "acquire_dbapi_data_transaction_fence",
    "acquire_sqlalchemy_data_transaction_fence",
    "data_transaction_fence_statements",
]
