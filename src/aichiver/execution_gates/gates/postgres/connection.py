"""Physical PostgreSQL control-connection operations."""

from __future__ import annotations

from aichiver.execution_gates.gates.contracts import GateBackendError
from aichiver.execution_gates.gates.models import GateMode
from aichiver.execution_gates.gates.postgres.models import GateReleaseError


_MISSING_DRIVER_CONNECTION = object()


def enable_control_autocommit(connection: object) -> None:
    """Enable durable control writes on the physical DB-API connection."""

    driver_connection = getattr(
        connection,
        "driver_connection",
        _MISSING_DRIVER_CONNECTION,
    )
    if driver_connection is None:
        raise RuntimeError("control connection has no physical driver handle")
    target = (
        connection
        if driver_connection is _MISSING_DRIVER_CONNECTION
        else driver_connection
    )
    setattr(target, "autocommit", True)
    if getattr(target, "autocommit", None) is not True:
        raise RuntimeError("control connection did not enable autocommit")


def backend_pid(connection: object) -> int:
    raw = scalar(connection, "SELECT pg_backend_pid()", ())
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise GateBackendError("PostgreSQL control backend pid is invalid")
    return raw


def execute(
    connection: object,
    statement: str,
    parameters: tuple[object, ...],
) -> None:
    cursor = getattr(connection, "cursor", None)
    if not callable(cursor):
        raise TypeError("control connection must provide cursor()")
    handle = cursor()
    try:
        handle.execute(statement, parameters)
    finally:
        close = getattr(handle, "close", None)
        if callable(close):
            close()


def scalar(
    connection: object,
    statement: str,
    parameters: tuple[object, ...],
) -> object:
    cursor = getattr(connection, "cursor", None)
    if not callable(cursor):
        raise TypeError("control connection must provide cursor()")
    handle = cursor()
    try:
        handle.execute(statement, parameters)
        row = handle.fetchone()
        return None if row is None else row[0]
    finally:
        close = getattr(handle, "close", None)
        if callable(close):
            close()


def one(
    connection: object,
    statement: str,
    parameters: tuple[object, ...],
) -> tuple[object, ...] | None:
    cursor = getattr(connection, "cursor", None)
    if not callable(cursor):
        raise TypeError("control connection must provide cursor()")
    handle = cursor()
    try:
        handle.execute(statement, parameters)
        row = handle.fetchone()
        if row is None:
            return None
        duplicate = handle.fetchone()
        if duplicate is not None:
            raise GateBackendError("control-plane query returned multiple rows")
        if not isinstance(row, tuple):
            try:
                row = tuple(row)
            except TypeError as exc:
                raise GateBackendError("control-plane row is malformed") from exc
        return row
    finally:
        close = getattr(handle, "close", None)
        if callable(close):
            close()


def has_sqlstate(error: BaseException, expected: str) -> bool:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if getattr(current, "sqlstate", None) == expected:
            return True
        next_error = current.__cause__ or current.__context__
        current = next_error if isinstance(next_error, BaseException) else None
    return False


def close(connection: object) -> BaseException | None:
    try:
        close_method = getattr(connection, "close", None)
        if callable(close_method):
            close_method()
        return None
    except BaseException as exc:  # pragma: no cover - driver-specific
        return exc


def close_proved(connection: object, message: str) -> None:
    close_error = close(connection)
    if close_error is None and connection_is_closed(connection):
        return
    discard_error = discard(connection)
    error = GateBackendError(message)
    if discard_error is not None:
        error.add_note(f"connection discard also failed: {discard_error!r}")
    if close_error is not None:
        raise error from close_error
    raise error


def release_gate_lock(
    connection: object,
    *,
    lock_id: tuple[int, int],
    mode: GateMode,
) -> None:
    unlock = (
        "SELECT pg_advisory_unlock_shared(%s, %s)"
        if mode is GateMode.SHARED
        else "SELECT pg_advisory_unlock(%s, %s)"
    )
    try:
        unlocked = scalar(connection, unlock, lock_id)
        if unlocked is not True:
            raise GateReleaseError("PostgreSQL did not confirm advisory unlock")
    except BaseException as exc:
        discard_error = discard(connection)
        error = GateReleaseError("acquired execution gate could not be released")
        if discard_error is not None:
            error.add_note(f"connection discard also failed: {discard_error!r}")
        raise error from exc
    close_proved(connection, "released gate control connection did not close")


def connection_is_closed(connection: object) -> bool:
    """Accept only driver-visible proof that the physical handle was discarded."""

    try:
        closed = getattr(connection, "closed", None)
        if isinstance(closed, bool):
            return closed
        if isinstance(closed, int) and not isinstance(closed, bool):
            return closed != 0
        if hasattr(connection, "driver_connection"):
            return getattr(connection, "driver_connection") is None
        return False
    except BaseException:
        return False


def discard(connection: object) -> BaseException | None:
    invalidate_error: BaseException | None = None
    try:
        invalidate = getattr(connection, "invalidate", None)
        if callable(invalidate):
            invalidate()
    except BaseException as exc:  # pragma: no cover - driver-specific
        invalidate_error = exc
    close_error = close(connection)
    failure = close_error or invalidate_error
    if failure is not None:
        return failure
    if not connection_is_closed(connection):
        return GateReleaseError("control connection discard lacks physical-close proof")
    return None


__all__ = [
    "backend_pid",
    "close",
    "close_proved",
    "connection_is_closed",
    "discard",
    "enable_control_autocommit",
    "execute",
    "has_sqlstate",
    "one",
    "release_gate_lock",
    "scalar",
]
