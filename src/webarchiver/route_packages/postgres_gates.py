"""Crash-released PostgreSQL implementation of the execution gates.

Every lease owns a dedicated control connection.  Session advisory locks are
therefore released by PostgreSQL when either this process or its connection
dies.  Data transactions never use these connections and package code never
receives them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from threading import RLock
import time
from typing import Callable, Self

from webarchiver.route_packages.gates import (
    DataTransactionFence,
    GateBackendError,
    GateFence,
    GateKey,
    GateKind,
    GateMode,
)


_MAX_LOCK_ID = (1 << 63) - 1
_LOCK_TIMEOUT_SQLSTATE = "55P03"
_MAX_POSTGRES_TIMEOUT_MS = 2_147_483_647
_DATA_GLOBAL_LOCK_ID = -(1 << 63)
_CONTROL_SCHEMA = "webarchiver_control"
_LATCH_RELATION = f'{_CONTROL_SCHEMA}.execution_gate'
_LEASE_ACTIVE = "active"
_LEASE_RELEASING = "releasing"
_LEASE_RELEASED = "released"
_LEASE_UNCERTAIN = "uncertain"
_MISSING_DRIVER_CONNECTION = object()


@dataclass(frozen=True, slots=True)
class ExecutionLatchSnapshot:
    """Durable admission state owned only by the private control role."""

    poisoned: bool
    epoch: int


@dataclass(frozen=True, slots=True)
class ControlPlaneRolePolicy:
    """Expected private owner and roles that must never inherit its power."""

    owner_role: str
    denied_roles: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.owner_role or not isinstance(self.owner_role, str):
            raise ValueError("control-plane owner role must be a non-empty string")
        if (
            not isinstance(self.denied_roles, tuple)
            or not self.denied_roles
            or any(not isinstance(role, str) or not role for role in self.denied_roles)
            or len(self.denied_roles) != len(set(self.denied_roles))
            or self.owner_role in self.denied_roles
        ):
            raise ValueError("control-plane denied roles must be unique role names")


class GateReleaseError(GateBackendError):
    """A lease could not prove that its control connection was discarded."""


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
                else f" AND EXISTS (SELECT 1 FROM {_LATCH_RELATION} "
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
                held = _scalar(
                    connection,
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_locks "
                    "WHERE locktype = 'advisory' "
                    "AND pid = %s AND pid = pg_backend_pid() "
                    "AND classid::bigint = %s AND objid::bigint = %s "
                    "AND objsubid = 2 AND granted AND mode = %s"
                    ")"
                    + latch_clause,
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
            epoch = _recover_latch(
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
                unlocked = _scalar(connection, unlock, self._lock_id)
                if unlocked is not True:
                    raise GateReleaseError(
                        "PostgreSQL did not confirm advisory unlock"
                    )
            except BaseException as exc:
                close_error = _discard(connection)
                discarded = close_error is None and _connection_is_closed(connection)
                error = GateReleaseError(
                    "execution-gate control connection failed during release"
                )
                if close_error is not None:
                    error.add_note(
                        f"connection discard also failed: {close_error!r}"
                    )
                self._state = _LEASE_RELEASED if discarded else _LEASE_UNCERTAIN
                self._connection = None if discarded else connection
                self._release_failure = error
                raise error from exc

            self._connection = None
            self._state = _LEASE_RELEASED
            close_error = _close(connection)
            if close_error is not None or not _connection_is_closed(connection):
                discard_error = _discard(connection)
                error = GateReleaseError(
                    "execution-gate control connection did not close cleanly"
                )
                if discard_error is not None:
                    error.add_note(
                        f"connection discard also failed: {discard_error!r}"
                    )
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


class PostgresAdvisoryGateBackend:
    """Cross-process shared/exclusive gates on dedicated PG connections.

    ``connect`` must return a *new physical* DB-API connection.  It must not be
    a package data connection and must not silently multiplex one connection
    between leases.  SQLAlchemy users should pass ``engine.raw_connection``
    only when that engine is a dedicated control-lane pool.
    """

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
            backend_pid = _backend_pid(connection)
            acquired = _scalar(
                connection,
                "SELECT pg_try_advisory_lock_shared(%s, %s)",
                lock_id,
            )
            if acquired is not True:
                _close_proved(
                    connection,
                    "unacquired gate control connection did not close",
                )
                return None
            latch = _read_latch(connection, role_policy=self._role_policy)
            if latch.poisoned:
                _release_gate_lock(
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
                backend_pid=backend_pid,
                latch_epoch=latch.epoch,
                role_policy=self._role_policy,
            )
        except BaseException as exc:
            discard_error = _discard(connection)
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
        return self._acquire_exclusive(
            key,
            timeout=timeout,
            bootstrap=False,
        )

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
        acquired = False
        try:
            backend_pid = _backend_pid(connection)
            if timeout_value == 0:
                acquired = _scalar(
                    connection,
                    "SELECT pg_try_advisory_lock(%s, %s)",
                    lock_id,
                ) is True
            elif timeout_value is None:
                _execute(connection, "SELECT pg_advisory_lock(%s, %s)", lock_id)
                acquired = True
            else:
                acquired = self._acquire_until(
                    connection,
                    lock_id=lock_id,
                    deadline=time.monotonic() + timeout_value,
                )

            if not acquired:
                _close_proved(
                    connection,
                    "timed-out gate control connection did not close",
                )
                return None

            if bootstrap:
                _initialize_latch(connection, role_policy=self._role_policy)
            latch = _read_latch(connection, role_policy=self._role_policy)
            if latch.poisoned and not bootstrap:
                _release_gate_lock(
                    connection,
                    lock_id=lock_id,
                    mode=GateMode.EXCLUSIVE,
                )
                return None

            raw_token = _scalar(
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
                backend_pid=backend_pid,
                latch_epoch=latch.epoch,
                role_policy=self._role_policy,
                bootstrap=bootstrap,
            )
        except BaseException as exc:
            # Closing a physical connection is the only safe cleanup when the
            # server-side lock state is unknown.
            discard_error = _discard(connection)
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
                row = _one(
                    connection,
                    f"UPDATE {_LATCH_RELATION} "
                    "SET poisoned = true, epoch = epoch + 1 "
                    "WHERE id = 1 AND NOT poisoned RETURNING epoch",
                    (),
                )
                if row is not None:
                    _positive_epoch(row[0])
                latch = _read_latch(connection, role_policy=self._role_policy)
                if not latch.poisoned:
                    raise GateBackendError(
                        "durable execution latch remained open"
                    )
                _close_proved(
                    connection,
                    "execution latch control connection did not close",
                )
                connection = None
                return
            except BaseException as exc:
                failures.append(exc)
                if connection is not None:
                    _discard(connection)
        error = GateBackendError("durable execution latch could not be confirmed")
        if len(failures) > 1:
            error.add_note(f"second latch attempt failed: {failures[-1]!r}")
        raise error from failures[0]

    def latch_snapshot(self) -> ExecutionLatchSnapshot:
        """Read durable admission state without opening an execution lease."""

        connection: object | None = None
        try:
            connection = self._open_control_connection()
            snapshot = _read_latch(connection, role_policy=self._role_policy)
            _close_proved(
                connection,
                "execution latch control connection did not close",
            )
            connection = None
            return snapshot
        except BaseException as exc:
            if connection is not None:
                _discard(connection)
            if isinstance(exc, GateBackendError):
                raise
            raise GateBackendError("durable execution latch is unreadable") from exc

    def _open_control_connection(self) -> object:
        connection: object | None = None
        try:
            connection = self._connect()
            if connection is None:
                raise TypeError("gate connection factory returned None")
            _enable_control_autocommit(connection)
            return connection
        except BaseException as exc:
            discard_error = _discard(connection) if connection is not None else None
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
            _execute(
                connection,
                "SELECT set_config('lock_timeout', %s, false)",
                (f"{milliseconds}ms",),
            )
            try:
                _execute(connection, "SELECT pg_advisory_lock(%s, %s)", lock_id)
            except BaseException as exc:
                if not _has_sqlstate(exc, _LOCK_TIMEOUT_SQLSTATE):
                    raise
                if time.monotonic() >= deadline:
                    _execute(
                        connection,
                        "SELECT set_config('lock_timeout', '0', false)",
                        (),
                    )
                    return False
                continue
            _execute(
                connection,
                "SELECT set_config('lock_timeout', '0', false)",
                (),
            )
            return True


def _enable_control_autocommit(connection: object) -> None:
    """Enable durable control writes on the physical DB-API connection."""

    # SQLAlchemy ``Engine.raw_connection()`` returns a ``ConnectionFairy``.
    # Assigning an arbitrary attribute on that wrapper does not update the
    # psycopg connection, so latch writes would remain in a transaction and be
    # rolled back when the lease closed. Direct DB-API factories do not have
    # ``driver_connection`` and are already the physical target.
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


def data_transaction_fence_statements(
    fence: DataTransactionFence,
) -> tuple[tuple[str, tuple[int]], ...]:
    """Return globally ordered xact-lock SQL in the bigint key namespace.

    Control gates use PostgreSQL's two-int advisory functions (``objsubid=2``).
    Data fences use the one-bigint transaction functions (``objsubid=1``), so
    a control exclusive lease can safely start its own exclusive data fence.
    """

    if not isinstance(fence, DataTransactionFence):
        raise TypeError("data transaction fence must be a DataTransactionFence")
    statements: list[tuple[str, tuple[int]]] = []
    for key, mode in fence.locks:
        function = (
            "pg_advisory_xact_lock_shared"
            if mode is GateMode.SHARED
            else "pg_advisory_xact_lock"
        )
        statements.append(
            (f"SELECT {function}(%s)", (_data_transaction_lock_id(key),))
        )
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
    high = _signed_int32(code >> 32)
    low = _signed_int32(code & 0xFFFF_FFFF)
    return high, low


def _data_transaction_lock_id(key: GateKey) -> int:
    if not isinstance(key, GateKey):
        raise TypeError("gate key must be a GateKey")
    if key.kind is GateKind.GLOBAL_EXECUTION:
        return _DATA_GLOBAL_LOCK_ID
    package_id = key.package_id
    if package_id is None or package_id > _MAX_LOCK_ID:
        raise ValueError("package id does not fit a PostgreSQL transaction lock key")
    return package_id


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


def _backend_pid(connection: object) -> int:
    raw = _scalar(connection, "SELECT pg_backend_pid()", ())
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise GateBackendError("PostgreSQL control backend pid is invalid")
    return raw


def _execute(connection: object, statement: str, parameters: tuple[object, ...]) -> None:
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


def _scalar(connection: object, statement: str, parameters: tuple[object, ...]) -> object:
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


def _one(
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


def _positive_epoch(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise GateBackendError("durable execution latch epoch is invalid")
    return value


def _assert_control_plane(
    connection: object,
    *,
    role_policy: ControlPlaneRolePolicy | None,
    require_table: bool,
) -> None:
    try:
        owner = _one(
            connection,
            "SELECT session_user, current_user, "
            "NOT r.rolsuper AND NOT r.rolcreatedb AND NOT r.rolcreaterole "
            "AND NOT r.rolreplication AND NOT r.rolbypassrls, "
            "n.nspowner = r.oid, "
            "NOT EXISTS ("
            "SELECT 1 FROM aclexplode(COALESCE("
            "n.nspacl, acldefault('n', n.nspowner))) acl "
            "WHERE acl.grantee <> n.nspowner), "
            "NOT EXISTS ("
            "SELECT 1 FROM pg_roles inherited "
            "WHERE inherited.oid <> r.oid "
            "AND pg_has_role(r.oid, inherited.oid, 'MEMBER') "
            "AND NOT ("
            "pg_has_role('pg_monitor', inherited.oid, 'MEMBER') "
            "OR pg_has_role('pg_signal_backend', inherited.oid, 'MEMBER'))) "
            "FROM pg_namespace n JOIN pg_roles r ON r.rolname = current_user "
            "WHERE n.nspname = %s",
            (_CONTROL_SCHEMA,),
        )
    except GateBackendError:
        raise
    except BaseException as exc:
        raise GateBackendError("private control schema proof is unavailable") from exc
    if (
        owner is None
        or len(owner) != 6
        or not isinstance(owner[0], str)
        or owner[0] != owner[1]
        or owner[2:] != (True, True, True, True)
    ):
        raise GateBackendError("private control schema ownership is invalid")
    if role_policy is not None:
        if owner[0] != role_policy.owner_role:
            raise GateBackendError("private control schema owner role is unexpected")
        denied = _one(
            connection,
            "SELECT count(*) = %s, COALESCE(bool_and("
            "NOT denied.rolsuper "
            "AND NOT pg_has_role(denied.oid, owner.oid, 'MEMBER') "
            "AND NOT pg_has_role(owner.oid, denied.oid, 'MEMBER')), false) "
            "FROM pg_roles owner CROSS JOIN pg_roles denied "
            "WHERE owner.rolname = current_user "
            "AND denied.rolname = ANY(%s)",
            (len(role_policy.denied_roles), list(role_policy.denied_roles)),
        )
        if denied != (True, True):
            raise GateBackendError(
                "a project execution role can bypass the private control plane"
            )
    if not require_table:
        return
    table = _one(
        connection,
        "SELECT c.relkind = 'r', c.relowner = r.oid, "
        "NOT EXISTS ("
        "SELECT 1 FROM aclexplode(COALESCE("
        "c.relacl, acldefault('r', c.relowner))) acl "
        "WHERE acl.grantee <> c.relowner) "
        "FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_roles r ON r.rolname = current_user "
        "WHERE n.nspname = %s AND c.relname = 'execution_gate'",
        (_CONTROL_SCHEMA,),
    )
    if table != (True, True, True):
        raise GateBackendError("private execution latch ownership is invalid")


def _read_latch(
    connection: object,
    *,
    role_policy: ControlPlaneRolePolicy | None = None,
) -> ExecutionLatchSnapshot:
    try:
        row = _one(
            connection,
            f"SELECT id, poisoned, epoch, session_user, current_user "
            f"FROM {_LATCH_RELATION} ORDER BY id",
            (),
        )
    except GateBackendError:
        raise
    except BaseException as exc:
        raise GateBackendError("durable execution latch is unreadable") from exc
    if row is None:
        raise GateBackendError("durable execution latch row is missing")
    if len(row) != 5 or row[0] != 1 or isinstance(row[0], bool):
        raise GateBackendError("durable execution latch row is malformed")
    if (
        not isinstance(row[3], str)
        or row[3] != row[4]
        or (role_policy is not None and row[3] != role_policy.owner_role)
    ):
        raise GateBackendError("execution latch control identity is invalid")
    poisoned = row[1]
    if not isinstance(poisoned, bool):
        raise GateBackendError("durable execution latch poison state is invalid")
    return ExecutionLatchSnapshot(poisoned, _positive_epoch(row[2]))


def _initialize_latch(
    connection: object,
    *,
    role_policy: ControlPlaneRolePolicy | None = None,
) -> ExecutionLatchSnapshot:
    """Create the private singleton and close it for explicit maintenance."""

    try:
        _assert_control_plane(
            connection,
            role_policy=role_policy,
            require_table=False,
        )
        _execute(
            connection,
            f"CREATE TABLE IF NOT EXISTS {_LATCH_RELATION} ("
            "id smallint PRIMARY KEY CHECK (id = 1), "
            "poisoned boolean NOT NULL, "
            "epoch bigint NOT NULL CHECK (epoch > 0))",
            (),
        )
        _execute(
            connection,
            f"REVOKE ALL ON TABLE {_LATCH_RELATION} FROM PUBLIC",
            (),
        )
        _assert_control_plane(
            connection,
            role_policy=role_policy,
            require_table=True,
        )
        row = _one(
            connection,
            f"INSERT INTO {_LATCH_RELATION} AS latch (id, poisoned, epoch) "
            "VALUES (1, true, 1) "
            "ON CONFLICT (id) DO UPDATE SET "
            "epoch = CASE WHEN latch.poisoned THEN latch.epoch "
            "ELSE latch.epoch + 1 END, poisoned = true "
            "RETURNING id, poisoned, epoch",
            (),
        )
    except GateBackendError:
        raise
    except BaseException as exc:
        raise GateBackendError(
            "private execution latch could not be initialized"
        ) from exc
    if row is None or len(row) != 3:
        raise GateBackendError("private execution latch initialization was not applied")
    snapshot = _read_latch(connection, role_policy=role_policy)
    if not snapshot.poisoned or snapshot.epoch != _positive_epoch(row[2]):
        raise GateBackendError("private execution latch initialization was not proved")
    return snapshot


def _recover_latch(
    connection: object,
    *,
    expected_epoch: int,
    role_policy: ControlPlaneRolePolicy | None,
) -> int:
    """CAS the bootstrap latch open after every external effect was proved gone."""

    epoch = _positive_epoch(expected_epoch)
    _assert_control_plane(
        connection,
        role_policy=role_policy,
        require_table=True,
    )
    try:
        row = _one(
            connection,
            f"UPDATE {_LATCH_RELATION} "
            "SET poisoned = false, epoch = epoch + 1 "
            "WHERE id = 1 AND poisoned AND epoch = %s "
            "RETURNING id, poisoned, epoch",
            (epoch,),
        )
    except GateBackendError:
        raise
    except BaseException as exc:
        raise GateBackendError("durable execution latch recovery is uncertain") from exc
    if (
        row is None
        or len(row) != 3
        or row[0] != 1
        or isinstance(row[0], bool)
        or row[1] is not False
    ):
        raise GateBackendError("durable execution latch recovery CAS was rejected")
    recovered_epoch = _positive_epoch(row[2])
    snapshot = _read_latch(connection)
    if snapshot.poisoned or snapshot.epoch != recovered_epoch:
        raise GateBackendError("durable execution latch recovery was not proved")
    _assert_control_plane(
        connection,
        role_policy=role_policy,
        require_table=True,
    )
    return recovered_epoch


def _has_sqlstate(error: BaseException, expected: str) -> bool:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if getattr(current, "sqlstate", None) == expected:
            return True
        next_error = current.__cause__ or current.__context__
        current = next_error if isinstance(next_error, BaseException) else None
    return False


def _close(connection: object) -> BaseException | None:
    try:
        close = getattr(connection, "close", None)
        if callable(close):
            close()
        return None
    except BaseException as exc:  # pragma: no cover - driver-specific
        return exc


def _close_proved(connection: object, message: str) -> None:
    close_error = _close(connection)
    if close_error is None and _connection_is_closed(connection):
        return
    discard_error = _discard(connection)
    error = GateBackendError(message)
    if discard_error is not None:
        error.add_note(f"connection discard also failed: {discard_error!r}")
    if close_error is not None:
        raise error from close_error
    raise error


def _release_gate_lock(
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
        unlocked = _scalar(connection, unlock, lock_id)
        if unlocked is not True:
            raise GateReleaseError("PostgreSQL did not confirm advisory unlock")
    except BaseException as exc:
        discard_error = _discard(connection)
        error = GateReleaseError("acquired execution gate could not be released")
        if discard_error is not None:
            error.add_note(f"connection discard also failed: {discard_error!r}")
        raise error from exc
    _close_proved(connection, "released gate control connection did not close")


def _connection_is_closed(connection: object) -> bool:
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


def _discard(connection: object) -> BaseException | None:
    invalidate_error: BaseException | None = None
    try:
        invalidate = getattr(connection, "invalidate", None)
        if callable(invalidate):
            invalidate()
    except BaseException as exc:  # pragma: no cover - driver-specific
        invalidate_error = exc
    close_error = _close(connection)
    failure = close_error or invalidate_error
    if failure is not None:
        return failure
    if not _connection_is_closed(connection):
        return GateReleaseError(
            "control connection discard lacks physical-close proof"
        )
    return None


__all__ = [
    "ControlPlaneRolePolicy",
    "ExecutionLatchSnapshot",
    "GateBackendError",
    "GateReleaseError",
    "PostgresAdvisoryGateBackend",
    "PostgresAdvisoryLease",
    "acquire_dbapi_data_transaction_fence",
    "acquire_sqlalchemy_data_transaction_fence",
    "data_transaction_fence_statements",
]
