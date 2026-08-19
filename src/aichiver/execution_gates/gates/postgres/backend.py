"""Crash-released PostgreSQL execution-gate backend."""

from __future__ import annotations

import math
import time
from typing import Callable

from aichiver.execution_gates.gates.contracts import GateBackendError
from aichiver.execution_gates.gates.models import GateKey, GateKind, GateMode
from aichiver.execution_gates.gates.postgres.connection import (
    backend_pid,
    close_proved,
    discard,
    enable_control_autocommit,
    execute,
    has_sqlstate,
    one,
    release_gate_lock,
    scalar,
)
from aichiver.execution_gates.gates.postgres.latch import (
    LATCH_RELATION,
    initialize_latch,
    positive_epoch,
    read_latch,
)
from aichiver.execution_gates.gates.postgres.lease import PostgresAdvisoryLease
from aichiver.execution_gates.gates.postgres.models import (
    ControlPlaneRolePolicy,
    ExecutionLatchSnapshot,
)


_MAX_LOCK_ID = (1 << 63) - 1
_LOCK_TIMEOUT_SQLSTATE = "55P03"
_MAX_POSTGRES_TIMEOUT_MS = 2_147_483_647


class PostgresAdvisoryGateBackend:
    """Cross-process shared/exclusive gates on dedicated control connections."""

    def __init__(
        self,
        connect: Callable[[], object],
        *,
        role_policy: ControlPlaneRolePolicy | None = None,
    ) -> None:
        if not callable(connect):
            raise TypeError("PostgreSQL gate connect factory must be callable")
        if role_policy is not None and not isinstance(
            role_policy,
            ControlPlaneRolePolicy,
        ):
            raise TypeError("role_policy must be a ControlPlaneRolePolicy")
        self._connect = connect
        self._role_policy = role_policy

    @classmethod
    def from_engine(
        cls,
        engine: object,
        *,
        role_policy: ControlPlaneRolePolicy | None = None,
    ) -> PostgresAdvisoryGateBackend:
        raw_connection = getattr(engine, "raw_connection", None)
        if not callable(raw_connection):
            raise TypeError("gate engine must provide raw_connection()")
        return cls(raw_connection, role_policy=role_policy)

    def try_acquire_shared(self, key: GateKey) -> PostgresAdvisoryLease | None:
        lock_id = _lock_id(key)
        connection = self._open_control_connection()
        try:
            pid = backend_pid(connection)
            acquired = scalar(
                connection,
                "SELECT pg_try_advisory_lock_shared(%s, %s)",
                lock_id,
            )
            if acquired is not True:
                close_proved(
                    connection,
                    "unacquired gate control connection did not close",
                )
                return None
            latch = read_latch(connection, role_policy=self._role_policy)
            if latch.poisoned:
                release_gate_lock(
                    connection,
                    lock_id=lock_id,
                    mode=GateMode.SHARED,
                )
                return None
            return PostgresAdvisoryLease(
                connection=connection,
                key=key,
                lock_id=lock_id,
                mode=GateMode.SHARED,
                fencing_token=None,
                backend_pid=pid,
                latch_epoch=latch.epoch,
                role_policy=self._role_policy,
            )
        except BaseException as exc:
            discard_error = discard(connection)
            if isinstance(exc, GateBackendError):
                if discard_error is not None:
                    exc.add_note(
                        f"control connection discard also failed: {discard_error!r}"
                    )
                raise
            error = GateBackendError("shared execution-gate acquisition failed")
            if discard_error is not None:
                error.add_note(
                    f"control connection discard also failed: {discard_error!r}"
                )
            raise error from exc

    def acquire_exclusive(
        self,
        key: GateKey,
        *,
        timeout: float | None = None,
    ) -> PostgresAdvisoryLease | None:
        return self._acquire_exclusive(key, timeout=timeout, bootstrap=False)

    def acquire_bootstrap_exclusive(
        self,
        *,
        timeout: float | None = None,
    ) -> PostgresAdvisoryLease | None:
        """Acquire the sole schema-reset lease and initialize control metadata."""

        return self._acquire_exclusive(
            GateKey.global_execution(),
            timeout=timeout,
            bootstrap=True,
        )

    def _acquire_exclusive(
        self,
        key: GateKey,
        *,
        timeout: float | None,
        bootstrap: bool,
    ) -> PostgresAdvisoryLease | None:
        timeout_value = _timeout(timeout)
        lock_id = _lock_id(key)
        connection = self._open_control_connection()
        try:
            pid = backend_pid(connection)
            if timeout_value == 0:
                acquired = (
                    scalar(
                        connection,
                        "SELECT pg_try_advisory_lock(%s, %s)",
                        lock_id,
                    )
                    is True
                )
            elif timeout_value is None:
                execute(connection, "SELECT pg_advisory_lock(%s, %s)", lock_id)
                acquired = True
            else:
                acquired = self._acquire_until(
                    connection,
                    lock_id=lock_id,
                    deadline=time.monotonic() + timeout_value,
                )

            if not acquired:
                close_proved(
                    connection,
                    "timed-out gate control connection did not close",
                )
                return None

            if bootstrap:
                initialize_latch(connection, role_policy=self._role_policy)
            latch = read_latch(connection, role_policy=self._role_policy)
            if latch.poisoned and not bootstrap:
                release_gate_lock(
                    connection,
                    lock_id=lock_id,
                    mode=GateMode.EXCLUSIVE,
                )
                return None

            raw_token = scalar(
                connection,
                "SELECT pg_current_xact_id()::text",
                (),
            )
            try:
                fencing_token = int(raw_token)
            except (TypeError, ValueError) as exc:
                raise GateBackendError(
                    "PostgreSQL did not return a valid fencing token"
                ) from exc
            if fencing_token <= 0:
                raise GateBackendError("PostgreSQL fencing token must be positive")
            return PostgresAdvisoryLease(
                connection=connection,
                key=key,
                lock_id=lock_id,
                mode=GateMode.EXCLUSIVE,
                fencing_token=fencing_token,
                backend_pid=pid,
                latch_epoch=latch.epoch,
                role_policy=self._role_policy,
                bootstrap=bootstrap,
            )
        except BaseException as exc:
            discard_error = discard(connection)
            if isinstance(exc, GateBackendError):
                if discard_error is not None:
                    exc.add_note(
                        f"control connection discard also failed: {discard_error!r}"
                    )
                raise
            error = GateBackendError("exclusive execution-gate acquisition failed")
            if discard_error is not None:
                error.add_note(
                    f"control connection discard also failed: {discard_error!r}"
                )
            raise error from exc

    def poison(self, _cause: BaseException | None = None) -> None:
        """Durably close future admission, retrying an unknown write by readback."""

        failures: list[BaseException] = []
        for _attempt in range(2):
            connection: object | None = None
            try:
                connection = self._open_control_connection()
                row = one(
                    connection,
                    f"UPDATE {LATCH_RELATION} "
                    "SET poisoned = true, epoch = epoch + 1 "
                    "WHERE id = 1 AND NOT poisoned RETURNING epoch",
                    (),
                )
                if row is not None:
                    positive_epoch(row[0])
                latch = read_latch(connection, role_policy=self._role_policy)
                if not latch.poisoned:
                    raise GateBackendError("durable execution latch remained open")
                close_proved(
                    connection,
                    "execution latch control connection did not close",
                )
                connection = None
                return
            except BaseException as exc:
                failures.append(exc)
                if connection is not None:
                    discard(connection)
        error = GateBackendError("durable execution latch could not be confirmed")
        if len(failures) > 1:
            error.add_note(f"second latch attempt failed: {failures[-1]!r}")
        raise error from failures[0]

    def latch_snapshot(self) -> ExecutionLatchSnapshot:
        """Read durable admission state without opening an execution lease."""

        connection: object | None = None
        try:
            connection = self._open_control_connection()
            snapshot = read_latch(connection, role_policy=self._role_policy)
            close_proved(
                connection,
                "execution latch control connection did not close",
            )
            connection = None
            return snapshot
        except BaseException as exc:
            if connection is not None:
                discard(connection)
            if isinstance(exc, GateBackendError):
                raise
            raise GateBackendError("durable execution latch is unreadable") from exc

    def _open_control_connection(self) -> object:
        connection: object | None = None
        try:
            connection = self._connect()
            if connection is None:
                raise TypeError("gate connection factory returned None")
            enable_control_autocommit(connection)
            return connection
        except BaseException as exc:
            discard_error = discard(connection) if connection is not None else None
            error = GateBackendError(
                "PostgreSQL execution-gate control lane is unavailable"
            )
            if discard_error is not None:
                error.add_note(
                    f"control connection discard also failed: {discard_error!r}"
                )
            raise error from exc

    @staticmethod
    def _acquire_until(
        connection: object,
        *,
        lock_id: tuple[int, int],
        deadline: float,
    ) -> bool:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            milliseconds = min(
                _MAX_POSTGRES_TIMEOUT_MS,
                max(1, math.ceil(remaining * 1000)),
            )
            execute(
                connection,
                "SELECT set_config('lock_timeout', %s, false)",
                (f"{milliseconds}ms",),
            )
            try:
                execute(connection, "SELECT pg_advisory_lock(%s, %s)", lock_id)
            except BaseException as exc:
                if not has_sqlstate(exc, _LOCK_TIMEOUT_SQLSTATE):
                    raise
                if time.monotonic() >= deadline:
                    execute(
                        connection,
                        "SELECT set_config('lock_timeout', '0', false)",
                        (),
                    )
                    return False
                continue
            execute(
                connection,
                "SELECT set_config('lock_timeout', '0', false)",
                (),
            )
            return True


def _lock_id(key: GateKey) -> tuple[int, int]:
    if not isinstance(key, GateKey):
        raise TypeError("gate key must be a GateKey")
    if key.kind is GateKind.GLOBAL_EXECUTION:
        code = 1 << 63
    else:
        package_id = key.package_id
        if package_id is None or package_id > _MAX_LOCK_ID:
            raise ValueError("package id does not fit a PostgreSQL advisory lock key")
        code = package_id
    return _signed_int32(code >> 32), _signed_int32(code & 0xFFFF_FFFF)


def _signed_int32(value: int) -> int:
    return value - (1 << 32) if value >= (1 << 31) else value


def _timeout(value: float | None) -> float | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError("timeout must be finite, non-negative, or None")
    return float(value)


__all__ = ["PostgresAdvisoryGateBackend"]
