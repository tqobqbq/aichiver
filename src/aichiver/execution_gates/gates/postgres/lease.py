"""PostgreSQL advisory lease lifecycle."""

from __future__ import annotations

from threading import RLock
from typing import Self

from aichiver.execution_gates.gates.contracts import GateBackendError
from aichiver.execution_gates.gates.models import GateFence, GateKey, GateMode
from aichiver.execution_gates.gates.postgres.connection import (
    close,
    connection_is_closed,
    discard,
    scalar,
)
from aichiver.execution_gates.gates.postgres.latch import LATCH_RELATION, recover_latch
from aichiver.execution_gates.gates.postgres.models import (
    ControlPlaneRolePolicy,
    GateReleaseError,
)


_LEASE_ACTIVE = "active"
_LEASE_RELEASING = "releasing"
_LEASE_RELEASED = "released"
_LEASE_UNCERTAIN = "uncertain"


class PostgresAdvisoryLease:
    """One session advisory lock and its dedicated physical connection."""

    def __init__(
        self,
        *,
        connection: object,
        key: GateKey,
        lock_id: tuple[int, int],
        mode: GateMode,
        fencing_token: int | None,
        backend_pid: int,
        latch_epoch: int,
        role_policy: ControlPlaneRolePolicy | None,
        bootstrap: bool = False,
    ) -> None:
        self._connection = connection
        self._key = key
        self._lock_id = lock_id
        self._mode = mode
        self._fencing_token = fencing_token
        self._backend_pid = backend_pid
        self._latch_epoch = latch_epoch
        self._role_policy = role_policy
        self._bootstrap = bootstrap
        self._state_lock = RLock()
        self._state = _LEASE_ACTIVE
        self._release_failure: GateReleaseError | None = None

    @property
    def key(self) -> GateKey:
        return self._key

    @property
    def mode(self) -> GateMode:
        return self._mode

    @property
    def fencing_token(self) -> int | None:
        return self._fencing_token

    @property
    def fence(self) -> GateFence | None:
        if self._fencing_token is None:
            return None
        return GateFence(self._fencing_token, self._backend_pid)

    @property
    def released(self) -> bool:
        with self._state_lock:
            return self._state in {_LEASE_RELEASED, _LEASE_UNCERTAIN}

    @property
    def backend_pid(self) -> int:
        return self._backend_pid

    @property
    def latch_epoch(self) -> int:
        return self._latch_epoch

    def assert_held(self) -> None:
        with self._state_lock:
            if self._state != _LEASE_ACTIVE or self._connection is None:
                raise GateBackendError("execution gate lease is not held")
            connection = self._connection
            expected_mode = (
                "ShareLock" if self._mode is GateMode.SHARED else "ExclusiveLock"
            )
            latch_clause = (
                ""
                if self._bootstrap
                else f" AND EXISTS (SELECT 1 FROM {LATCH_RELATION} "
                "WHERE id = 1 AND NOT poisoned AND epoch = %s)"
            )
            parameters: tuple[object, ...] = (
                self._backend_pid,
                self._lock_id[0] & 0xFFFF_FFFF,
                self._lock_id[1] & 0xFFFF_FFFF,
                expected_mode,
            )
            if not self._bootstrap:
                parameters += (self._latch_epoch,)
            try:
                held = scalar(
                    connection,
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_locks "
                    "WHERE locktype = 'advisory' "
                    "AND pid = %s AND pid = pg_backend_pid() "
                    "AND classid::bigint = %s AND objid::bigint = %s "
                    "AND objsubid = 2 AND granted AND mode = %s"
                    ")" + latch_clause,
                    parameters,
                )
            except BaseException as exc:
                raise GateBackendError(
                    "PostgreSQL advisory lease proof is unavailable"
                ) from exc
            if held is not True:
                raise GateBackendError("PostgreSQL advisory lease was lost")

    def recover_latch(self) -> int:
        """Finish the sole explicit bootstrap/reset handoff."""

        with self._state_lock:
            if self._state != _LEASE_ACTIVE or self._connection is None:
                raise GateBackendError("execution gate lease is not held")
            if not self._bootstrap:
                raise GateBackendError("execution gate lease is not a bootstrap lease")
            connection = self._connection
            self.assert_held()
            epoch = recover_latch(
                connection,
                expected_epoch=self._latch_epoch,
                role_policy=self._role_policy,
            )
            if self._state != _LEASE_ACTIVE or self._connection is not connection:
                raise GateBackendError("execution gate lease changed during recovery")
            self._latch_epoch = epoch
            self._bootstrap = False
            self.assert_held()
            return epoch

    def release(self) -> None:
        with self._state_lock:
            if self._state == _LEASE_RELEASED:
                if self._release_failure is not None:
                    raise self._release_failure
                return
            if self._state == _LEASE_UNCERTAIN:
                assert self._release_failure is not None
                raise self._release_failure
            if self._state != _LEASE_ACTIVE or self._connection is None:
                raise GateReleaseError("execution gate lease release state is invalid")
            self._state = _LEASE_RELEASING
            connection = self._connection

            unlock = (
                "SELECT pg_advisory_unlock_shared(%s, %s)"
                if self._mode is GateMode.SHARED
                else "SELECT pg_advisory_unlock(%s, %s)"
            )
            try:
                unlocked = scalar(connection, unlock, self._lock_id)
                if unlocked is not True:
                    raise GateReleaseError("PostgreSQL did not confirm advisory unlock")
            except BaseException as exc:
                close_error = discard(connection)
                discarded = close_error is None and connection_is_closed(connection)
                error = GateReleaseError(
                    "execution-gate control connection failed during release"
                )
                if close_error is not None:
                    error.add_note(f"connection discard also failed: {close_error!r}")
                self._state = _LEASE_RELEASED if discarded else _LEASE_UNCERTAIN
                self._connection = None if discarded else connection
                self._release_failure = error
                raise error from exc

            self._connection = None
            self._state = _LEASE_RELEASED
            close_error = close(connection)
            if close_error is not None or not connection_is_closed(connection):
                discard_error = discard(connection)
                error = GateReleaseError(
                    "execution-gate control connection did not close cleanly"
                )
                if discard_error is not None:
                    error.add_note(f"connection discard also failed: {discard_error!r}")
                self._release_failure = error
                if close_error is not None:
                    raise error from close_error
                raise error

    def __enter__(self) -> Self:
        if self.released:
            raise RuntimeError("cannot re-enter a released gate lease")
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.release()


__all__ = ["PostgresAdvisoryLease"]
