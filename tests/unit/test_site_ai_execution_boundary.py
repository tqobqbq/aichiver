from __future__ import annotations

from contextlib import contextmanager, nullcontext
from pathlib import Path
import signal
import socket
import struct
from threading import Lock
from types import SimpleNamespace
from typing import Iterator

import pytest

from webarchiver.application.platform_failures import (
    is_non_durable_platform_failure,
)
from webarchiver.db.models import ApexDomain, SiteAiPackage
from webarchiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from webarchiver.route_packages.gates import (
    DataTransactionFence,
    GLOBAL_EXECUTION_GATE,
    ExecutionGateQuarantine,
    GateKey,
    GateMode,
    InProcessGateBackend,
)
from webarchiver.route_packages.postgres_gates import (
    GateBackendError,
    PostgresAdvisoryGateBackend,
    data_transaction_fence_statements,
)
from webarchiver.route_packages.routing import (
    ExecutionGateController,
    RouteAdmission,
    RouteAdmissionController,
    RouteDecision,
    RouteReason,
    RouteState,
)
from webarchiver.site_ai.db_broker import (
    BackendTerminationUnknown,
    BrokerProcessTerminationUnknown,
    BrokerSettlementError,
    CommittedBoundaryUnknown,
    CommitOutcomeUnknown,
    DatabaseBrokerError,
    ExecutionBoundaryUnknown,
    RollbackOutcomeUnknown,
    SqlPolicy,
    SqlPolicyError,
    TransactionNotCommittable,
)
from webarchiver.site_ai.errors import SiteAiPlatformExecutionError
from webarchiver.site_ai.lifecycle_contract import (
    PackageContract,
    ResolvedPackageContract,
)
from webarchiver.site_ai.lifecycle_executor import InvocationContext
from webarchiver.site_ai.helper_rpc import (
    HelperSettlementError,
    PlanInvocationBudget,
    PlanInvocationBudgetExhausted,
)
from webarchiver.site_ai import invocation_child
from webarchiver.site_ai import invocation_supervisor as linux_boundary
from webarchiver.site_ai.invocation_supervisor import (
    InvocationDeadlineExceeded,
    InvocationFailed,
    InvocationLimits,
    InvocationStartupUnavailable,
    LinuxInvocation,
    LinuxInvocationSupervisor,
    LinuxIsolationConfig,
)
from webarchiver.site_ai.limits import LifecycleLimits
from webarchiver.site_ai.package_tree import PackageTree, PackageTreeEntry
from webarchiver.site_ai.package_execution import (
    ExecutableRuntimeSnapshot,
    ImmutableRuntimeResolver,
    ProductionPackageExecution,
    RuntimeSnapshotResolutionUnknown,
    RuntimeSnapshotUnavailable,
    SqlAlchemyRouteStateReader,
)
from webarchiver.site_ai.package_releases import (
    PackageReleaseError,
    PackageReleaseReadError,
    RuntimeSnapshot,
)
from webarchiver.site_ai import router_runtime
from webarchiver.site_ai.router_runtime import RouterExecutionResult, RouterExecutor


def test_child_context_apex_identity_is_read_only_and_invocation_local() -> None:
    first = invocation_child.InvocationContext(
        object(),
        object(),
        apex_domain_id=7,
        apex_hostname="first.test",
    )
    second = invocation_child.InvocationContext(
        object(),
        object(),
        apex_domain_id=8,
        apex_hostname="second.test",
    )

    assert (first.apex_domain_id, first.apex_hostname) == (7, "first.test")
    assert (second.apex_domain_id, second.apex_hostname) == (8, "second.test")
    with pytest.raises(AttributeError):
        first.apex_domain_id = 8  # type: ignore[misc]
    with pytest.raises(AttributeError):
        first.apex_hostname = "changed.test"  # type: ignore[misc]


def test_child_handshake_requires_exact_valid_apex_identity() -> None:
    payload: dict[str, object] = {
        "ok": True,
        "db_path": "/db.sock",
        "db_token": "db-token",
        "helper_path": "/helper.sock",
        "helper_token": "helper-token",
        "apex_domain_id": 7,
        "apex_hostname": "example.test",
    }

    for apex_domain_id in (-(1 << 31), -1, 0, (1 << 31) - 1):
        assert invocation_child._parse_configuration(
            {**payload, "apex_domain_id": apex_domain_id}
        )[4:] == (apex_domain_id, "example.test")
    assert invocation_child._parse_configuration(
        {**payload, "apex_domain_id": None, "apex_hostname": None}
    )[4:] == (None, None)

    invalid_payloads = (
        {key: value for key, value in payload.items() if key != "apex_hostname"},
        {**payload, "unexpected": True},
        {**payload, "apex_domain_id": -(1 << 31) - 1},
        {**payload, "apex_domain_id": 1 << 31},
        {**payload, "apex_domain_id": True},
        {**payload, "apex_domain_id": 7.0},
        {**payload, "apex_hostname": None},
        {**payload, "apex_hostname": " example.test"},
    )
    for invalid in invalid_payloads:
        with pytest.raises(RuntimeError, match="handshake|apex identity"):
            invocation_child._parse_configuration(invalid)


@pytest.mark.parametrize(
    "apex_domain_id",
    (-(1 << 31), -1, 0, (1 << 31) - 1),
)
def test_supervisor_resolves_apex_hostname_from_platform_transaction(
    apex_domain_id: int,
) -> None:
    observed: list[tuple[str, object, int]] = []

    class Transaction:
        def control_execute(
            self,
            statement: str,
            parameters: object,
            *,
            max_rows: int,
        ) -> object:
            observed.append((statement, parameters, max_rows))
            return SimpleNamespace(rows=(("example.test",),))

    assert linux_boundary._resolve_apex_identity(  # type: ignore[arg-type]
        Transaction(),
        apex_domain_id,
    ) == (apex_domain_id, "example.test")
    assert "public.apex_domains" in observed[0][0]
    assert observed[0][1:] == ((apex_domain_id,), 1)


@pytest.mark.parametrize("value", (True, 0.0, "0", -(1 << 31) - 1, 1 << 31))
def test_supervisor_rejects_non_integer_or_out_of_range_apex_identity(
    value: object,
) -> None:
    with pytest.raises(ValueError, match="PostgreSQL INTEGER"):
        linux_boundary._validate_apex_domain_id(value)


@pytest.mark.parametrize(
    "occupied",
    (
        (3, 4, 5, 6, 7, 8),
        (10, 11, 12, 13, 14, 15),
        (3, 5, 7, 11, 13, 17),
    ),
)
def test_package_shell_gate_uses_an_unoccupied_single_digit_fd(
    occupied: tuple[int, ...],
) -> None:
    descriptor = linux_boundary._shell_gate_descriptor(*occupied)

    assert 3 <= descriptor <= 9
    assert descriptor not in occupied


def test_package_shell_gate_closes_its_capability_before_exec() -> None:
    command = linux_boundary._shell_gate_command(9)

    assert "<&9" in command
    assert "exec 9<&-" in command
    assert command.endswith('exec "$@"')

    with pytest.raises(
        linux_boundary.IsolationUnavailable,
        match="descriptor is invalid",
    ):
        linux_boundary._shell_gate_command(10)


@pytest.mark.parametrize(
    ("status", "expected"),
    (
        (125 << 8, "gate_rejected"),
        (0, "exit_zero"),
        (37 << 8, "exit_nonzero"),
        (signal.SIGTERM, "signaled"),
        (signal.SIGKILL, "sigkill"),
        (None, "status_unavailable"),
    ),
)
def test_handshake_exit_status_is_reduced_to_safe_finite_category(
    status: int | None,
    expected: str,
) -> None:
    assert linux_boundary._handshake_exit_category(status) == expected


def test_pre_handshake_exit_omits_raw_wait_status_and_poll_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Listener:
        def settimeout(self, _timeout: float) -> None:
            pass

        def accept(self) -> object:
            raise TimeoutError("expected 50ms control poll")

    class Output:
        diagnostic_categories = ("runtime_error",)

        def join(self, _deadline: float) -> None:
            pass

    raw_status = 37 << 8
    monkeypatch.setattr(
        linux_boundary.os,
        "waitpid",
        lambda _pid, _options: (321, raw_status),
    )
    invocation = object.__new__(LinuxInvocation)
    invocation._pid = 321
    invocation._child_reaped = False
    invocation._output = Output()
    invocation._remaining = lambda: 1.0

    with pytest.raises(InvocationStartupUnavailable) as captured:
        invocation._accept_child_control(Listener())  # type: ignore[arg-type]

    assert str(captured.value) == (
        "package child exited before control handshake; "
        "child_exit=exit_nonzero; stderr_categories=runtime_error"
    )
    assert str(raw_status) not in str(captured.value)
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert captured.value.__suppress_context__ is False


@pytest.mark.parametrize(
    "statement,parameters",
    (
        ("SELECT 1", None),
        ("SELECT %s::int", [1]),
        ("SELECT %(value)s::int", {"value": 1}),
        ("WITH row AS (SELECT 1) SELECT * FROM row", None),
        ("INSERT INTO any_table(value) VALUES (%s) RETURNING value", [1]),
        ("UPDATE any_table SET value = 2", None),
        ("DELETE FROM any_table", None),
        ("CREATE TEMP TABLE any_table(value integer)", None),
        ("ALTER TABLE any_table ADD COLUMN note text", None),
        ("CREATE UNIQUE INDEX any_idx ON any_table(value)", None),
        ("DROP TABLE any_table", None),
        ("SELECT '; COMMIT'", None),
        ("SELECT $$; ROLLBACK$$", None),
    ),
)
def test_sql_policy_allows_table_data_and_transactional_ddl(
    statement: str,
    parameters: object,
) -> None:
    assert SqlPolicy().validate(statement, parameters) == statement


@pytest.mark.parametrize(
    "statement",
    (
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "SAVEPOINT hidden",
        "SET ROLE project_owner",
        "DISCARD ALL",
        "LISTEN updates",
        "PREPARE q AS SELECT 1",
        "CREATE ROLE attacker",
        "ALTER SYSTEM SET work_mem = '1GB'",
        "CREATE DATABASE other",
        "GRANT ALL ON TABLE x TO public",
        "COPY x TO PROGRAM 'id'",
        "VACUUM x",
        "CREATE INDEX CONCURRENTLY x_idx ON x(id)",
        "CREATE TABLE x TABLESPACE pg_default AS SELECT 1",
        "CREATE MATERIALIZED VIEW x TABLESPACE pg_default AS SELECT 1",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_advisory_unlock_all()",
        "SELECT set_config('role', 'other', false)",
        "SELECT 1; COMMIT",
        "DO $$ BEGIN COMMIT; END $$",
    ),
)
def test_sql_policy_rejects_transaction_session_cluster_and_server_commands(
    statement: str,
) -> None:
    with pytest.raises(SqlPolicyError):
        SqlPolicy().validate(statement)


class _GateCursor:
    def __init__(self, connection: _GateConnection) -> None:
        self.connection = connection
        self.rows: list[tuple[object, ...]] = []

    def execute(self, statement: str, parameters: object = None) -> None:
        self.connection.calls.append((statement, parameters))
        if "pg_backend_pid" in statement and "pg_locks" not in statement:
            self.rows = [(77,)]
        elif "pg_current_xact_id" in statement:
            self.rows = [("1234",)]
        elif "FROM pg_namespace n JOIN pg_roles" in statement:
            self.rows = [("control", "control", True, True, True, True)]
        elif "CROSS JOIN pg_roles denied" in statement:
            self.rows = [(True, True)]
        elif "FROM pg_class c" in statement:
            self.rows = [(True, True, True)]
        elif "FROM pg_locks" in statement:
            expected_epoch = (
                parameters[4]
                if isinstance(parameters, tuple) and len(parameters) == 5
                else None
            )
            self.rows = [
                (
                    self.connection.lock_held
                    and (
                        expected_epoch is None
                        or (
                            not self.connection.latch_poisoned
                            and expected_epoch == self.connection.latch_epoch
                        )
                    ),
                )
            ]
        elif "SELECT id, poisoned, epoch" in statement:
            self.rows = (
                [
                    (
                        1,
                        self.connection.latch_poisoned,
                        self.connection.latch_epoch,
                        "control",
                        "control",
                    )
                ]
                if self.connection.latch_exists
                else []
            )
        elif "INSERT INTO webarchiver_control.execution_gate" in statement:
            if not self.connection.latch_exists:
                self.connection.latch_exists = True
                self.connection.latch_epoch = 1
            elif not self.connection.latch_poisoned:
                self.connection.latch_epoch += 1
            self.connection.latch_poisoned = True
            self.rows = [
                (
                    1,
                    self.connection.latch_poisoned,
                    self.connection.latch_epoch,
                )
            ]
        elif "SET poisoned = false" in statement:
            expected_epoch = parameters[0] if isinstance(parameters, tuple) else None
            if (
                self.connection.latch_exists
                and self.connection.latch_poisoned
                and self.connection.latch_epoch == expected_epoch
            ):
                self.connection.latch_poisoned = False
                self.connection.latch_epoch += 1
                self.rows = [(1, False, self.connection.latch_epoch)]
            else:
                self.rows = []
        elif "SET poisoned = true" in statement:
            if self.connection.latch_exists and not self.connection.latch_poisoned:
                self.connection.latch_poisoned = True
                self.connection.latch_epoch += 1
                self.rows = [(self.connection.latch_epoch,)]
            else:
                self.rows = []
        else:
            self.rows = [(True,)]

    def fetchone(self) -> tuple[object, ...] | None:
        return self.rows.pop(0) if self.rows else None

    def close(self) -> None:
        pass


class _GateConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self.autocommit = False
        self.closed = False
        self.lock_held = True
        self.latch_exists = True
        self.latch_poisoned = False
        self.latch_epoch = 1

    def cursor(self) -> _GateCursor:
        return _GateCursor(self)

    def close(self) -> None:
        self.closed = True


def test_postgres_gate_uses_collision_free_two_int_keys_and_fence() -> None:
    connections: list[_GateConnection] = []

    def connect() -> _GateConnection:
        connection = _GateConnection()
        connections.append(connection)
        return connection

    backend = PostgresAdvisoryGateBackend(connect)
    shared = backend.try_acquire_shared(
        GateKey.package_generation(SIGNED_INT32_MIN)
    )
    assert shared is not None
    assert shared.mode is GateMode.SHARED
    assert (-1, SIGNED_INT32_MIN) in [
        parameters for _sql, parameters in connections[0].calls
    ]
    shared.release()

    exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert exclusive is not None
    assert exclusive.fence is not None
    assert exclusive.fence.epoch == 1234
    assert exclusive.fence.backend_pid == 77
    assert (-(2**31), 0) in [parameters for _sql, parameters in connections[1].calls]
    exclusive.assert_held()
    assertion_sql, assertion_parameters = next(
        (sql, parameters)
        for sql, parameters in connections[1].calls
        if "FROM pg_locks" in sql
    )
    assert "pid = %s AND pid = pg_backend_pid()" in assertion_sql
    assert "classid::bigint = %s" in assertion_sql
    assert "objid::bigint = %s" in assertion_sql
    assert "objsubid = 2" in assertion_sql
    assert assertion_parameters == (77, 2**31, 0, "ExclusiveLock", 1)
    exclusive.release()


def test_postgres_gate_enables_autocommit_on_wrapped_driver_connection() -> None:
    driver = _GateConnection()

    class WrappedConnection:
        def __init__(self) -> None:
            self.driver_connection: _GateConnection | None = driver
            self.autocommit = False

        def cursor(self) -> _GateCursor:
            assert self.driver_connection is not None
            return self.driver_connection.cursor()

        def close(self) -> None:
            assert self.driver_connection is not None
            self.driver_connection.close()
            self.driver_connection = None

    connection = WrappedConnection()
    lease = PostgresAdvisoryGateBackend(
        lambda: connection
    ).try_acquire_shared(GLOBAL_EXECUTION_GATE)

    assert lease is not None
    assert connection.autocommit is False
    assert driver.autocommit is True
    lease.release()
    assert connection.driver_connection is None


def test_postgres_gate_assert_held_rejects_missing_exact_lock() -> None:
    connection = _GateConnection()
    backend = PostgresAdvisoryGateBackend(lambda: connection)
    lease = backend.try_acquire_shared(
        GateKey.package_generation(SIGNED_INT32_MAX)
    )
    assert lease is not None
    connection.lock_held = False

    with pytest.raises(GateBackendError, match="lease was lost"):
        lease.assert_held()

    assertion_parameters = next(
        parameters for sql, parameters in connection.calls if "FROM pg_locks" in sql
    )
    assert assertion_parameters == (77, 0, SIGNED_INT32_MAX, "ShareLock", 1)
    lease.release()


def test_postgres_gate_fails_closed_for_missing_or_poisoned_latch() -> None:
    missing = _GateConnection()
    missing.latch_exists = False
    backend = PostgresAdvisoryGateBackend(lambda: missing)

    with pytest.raises(GateBackendError, match="row is missing"):
        backend.try_acquire_shared(GLOBAL_EXECUTION_GATE)
    assert missing.closed is True

    poisoned = _GateConnection()
    poisoned.latch_poisoned = True
    assert (
        PostgresAdvisoryGateBackend(lambda: poisoned).try_acquire_shared(
            GLOBAL_EXECUTION_GATE
        )
        is None
    )
    assert poisoned.closed is True


def test_postgres_gate_epoch_change_invalidates_live_lease() -> None:
    connection = _GateConnection()
    lease = PostgresAdvisoryGateBackend(lambda: connection).try_acquire_shared(
        GLOBAL_EXECUTION_GATE
    )
    assert lease is not None

    connection.latch_epoch += 1
    with pytest.raises(GateBackendError, match="lease was lost"):
        lease.assert_held()
    lease.release()


def test_postgres_gate_bootstrap_is_poisoned_until_explicit_cas_recovery() -> None:
    connection = _GateConnection()
    connection.latch_exists = False
    backend = PostgresAdvisoryGateBackend(lambda: connection)

    lease = backend.acquire_bootstrap_exclusive(timeout=0)
    assert lease is not None
    assert connection.latch_poisoned is True
    assert connection.latch_epoch == 1
    assert lease.latch_epoch == 1

    recovered_epoch = lease.recover_latch()
    assert recovered_epoch == 2
    assert connection.latch_poisoned is False
    assert lease.latch_epoch == 2
    lease.release()


def test_postgres_gate_poison_is_durable_and_idempotent() -> None:
    connection = _GateConnection()
    backend = PostgresAdvisoryGateBackend(lambda: connection)

    backend.poison()
    assert connection.latch_poisoned is True
    assert connection.latch_epoch == 2

    backend.poison()
    assert connection.latch_poisoned is True
    assert connection.latch_epoch == 2


def test_postgres_gate_discards_connection_when_autocommit_setup_fails() -> None:
    class Connection:
        def __init__(self) -> None:
            self.invalidated = False
            self.closed = False

        @property
        def autocommit(self) -> bool:
            return False

        @autocommit.setter
        def autocommit(self, value: bool) -> None:
            raise OSError(f"cannot set autocommit to {value}")

        def invalidate(self) -> None:
            self.invalidated = True

        def close(self) -> None:
            self.closed = True

    connection = Connection()
    backend = PostgresAdvisoryGateBackend(lambda: connection)

    with pytest.raises(GateBackendError, match="control lane is unavailable"):
        backend.try_acquire_shared(GLOBAL_EXECUTION_GATE)

    assert connection.invalidated is True
    assert connection.closed is True


def test_postgres_gate_discards_wrapper_when_driver_autocommit_fails() -> None:
    class Driver:
        @property
        def autocommit(self) -> bool:
            return False

        @autocommit.setter
        def autocommit(self, value: bool) -> None:
            raise OSError(f"cannot set driver autocommit to {value}")

    class WrappedConnection:
        def __init__(self) -> None:
            self.driver_connection: Driver | None = Driver()
            self.invalidated = False
            self.closed = False

        def invalidate(self) -> None:
            self.invalidated = True
            self.driver_connection = None

        def close(self) -> None:
            self.closed = True

    connection = WrappedConnection()
    backend = PostgresAdvisoryGateBackend(lambda: connection)

    with pytest.raises(GateBackendError, match="control lane is unavailable"):
        backend.try_acquire_shared(GLOBAL_EXECUTION_GATE)

    assert connection.invalidated is True
    assert connection.closed is True
    assert connection.driver_connection is None


def test_quarantine_retains_lease_before_durable_poison_failure() -> None:
    class Lease:
        def assert_held(self) -> None:
            return None

    lease = Lease()
    observed: list[tuple[bool, int]] = []
    quarantine: ExecutionGateQuarantine

    def durable(_cause: BaseException | None) -> None:
        observed.append((quarantine.poisoned, quarantine.held_count))
        raise GateBackendError("durable latch unavailable")

    quarantine = ExecutionGateQuarantine(durable_poison=durable)

    with pytest.raises(GateBackendError, match="durable latch unavailable"):
        quarantine.poison_and_hold(ConnectionError("boundary unknown"), lease)  # type: ignore[arg-type]

    assert observed == [(True, 1)]
    assert quarantine.poisoned is True
    assert quarantine.held_count == 1
    assert quarantine.cause_type == "ConnectionError"


def test_quarantine_confirms_durable_poison_once() -> None:
    causes: list[BaseException | None] = []
    quarantine = ExecutionGateQuarantine(durable_poison=causes.append)

    quarantine.poison(ConnectionError("first"))
    quarantine.poison(OSError("second"))

    assert len(causes) == 1
    assert isinstance(causes[0], ConnectionError)


@pytest.mark.parametrize(
    ("fence", "expected"),
    (
        (
            DataTransactionFence.project(),
            (("pg_advisory_xact_lock_shared", -(1 << 63)),),
        ),
        (
            DataTransactionFence.router(7),
            (
                ("pg_advisory_xact_lock_shared", -(1 << 63)),
                ("pg_advisory_xact_lock_shared", 7),
            ),
        ),
        (
            DataTransactionFence.validation(),
            (("pg_advisory_xact_lock", -(1 << 63)),),
        ),
        (
            DataTransactionFence.activation(7),
            (
                ("pg_advisory_xact_lock", -(1 << 63)),
                ("pg_advisory_xact_lock", 7),
            ),
        ),
        (
            DataTransactionFence.package_write((9, 2)),
            (
                ("pg_advisory_xact_lock_shared", -(1 << 63)),
                ("pg_advisory_xact_lock", 2),
                ("pg_advisory_xact_lock", 9),
            ),
        ),
    ),
)
def test_data_transaction_fences_use_independent_bigint_namespace_in_lock_order(
    fence: DataTransactionFence,
    expected: tuple[tuple[str, int], ...],
) -> None:
    statements = data_transaction_fence_statements(fence)

    assert (
        tuple(
            (sql.removeprefix("SELECT ").split("(", 1)[0], parameters[0])
            for sql, parameters in statements
        )
        == expected
    )
    assert all(sql.count("%s") == 1 for sql, _parameters in statements)
    assert DataTransactionFence.from_wire(fence.as_wire()) == fence


def test_data_transaction_fence_rejects_duplicate_or_unordered_package_keys() -> None:
    with pytest.raises(ValueError, match="unique and ordered"):
        DataTransactionFence(
            GateMode.SHARED,
            ((7, GateMode.SHARED), (7, GateMode.EXCLUSIVE)),
        )
    with pytest.raises(ValueError, match="payload is invalid"):
        DataTransactionFence.from_wire(
            {
                "global_mode": "shared",
                "packages": [{"package_id": True, "mode": "shared"}],
            }
        )


def test_only_unknown_settlement_outcomes_are_platform_failures() -> None:
    assert issubclass(ExecutionBoundaryUnknown, SiteAiPlatformExecutionError)
    assert issubclass(BackendTerminationUnknown, ExecutionBoundaryUnknown)
    assert issubclass(BrokerProcessTerminationUnknown, ExecutionBoundaryUnknown)
    assert issubclass(CommitOutcomeUnknown, SiteAiPlatformExecutionError)
    assert issubclass(RollbackOutcomeUnknown, SiteAiPlatformExecutionError)
    assert not issubclass(BrokerSettlementError, SiteAiPlatformExecutionError)
    assert not issubclass(TransactionNotCommittable, SiteAiPlatformExecutionError)
    assert not issubclass(HelperSettlementError, SiteAiPlatformExecutionError)
    assert not issubclass(BrokerSettlementError, ExecutionBoundaryUnknown)
    assert not issubclass(DatabaseBrokerError, SiteAiPlatformExecutionError)
    assert not issubclass(SqlPolicyError, SiteAiPlatformExecutionError)


@pytest.mark.parametrize(
    "failure",
    (
        BrokerSettlementError("settled protocol failure"),
        TransactionNotCommittable("rollback required"),
        HelperSettlementError("helper settled dirty"),
        OSError("dead handle did not close"),
    ),
)
def test_settled_failures_are_not_classified_as_unknown(failure: Exception) -> None:
    assert is_non_durable_platform_failure(failure) is False


@pytest.mark.parametrize(
    "failure",
    (
        ExecutionBoundaryUnknown("capability may be live"),
        CommitOutcomeUnknown("commit ACK was lost"),
        RollbackOutcomeUnknown("rollback could not be proved"),
        GateBackendError("gate connection outcome is unknown"),
    ),
)
def test_unknown_boundaries_remain_non_durable(failure: Exception) -> None:
    assert is_non_durable_platform_failure(failure) is True


def test_suppressed_cleanup_context_does_not_override_final_outcome() -> None:
    try:
        raise GateBackendError("obsolete pre-settlement diagnostic")
    except GateBackendError:
        try:
            raise RuntimeError("reliably rolled back") from None
        except RuntimeError as failure:
            assert is_non_durable_platform_failure(failure) is False


@pytest.mark.parametrize(
    ("waiting", "pending", "status", "should_resolve"),
    (
        (False, None, "active", True),
        (True, None, "active", False),
        (True, 8, "active", False),
        (False, 0, "active", False),
        (False, None, "updating", False),
    ),
)
def test_route_state_reader_resolves_only_stable_routable_current(
    waiting: bool,
    pending: int | None,
    status: str,
    should_resolve: bool,
) -> None:
    class Db:
        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def get(self, model: object, identity: int) -> object:
            if model is ApexDomain:
                assert identity == 11
                return SimpleNamespace(
                    site_ai_package_id=0,
                    pending_site_ai_package_id=pending,
                    site_ai_package_waiting=waiting,
                )
            if model is SiteAiPackage:
                assert identity == 0
                return SimpleNamespace(
                    is_active={"active": True, "updating": False}[status]
                )
            raise AssertionError(f"unexpected route-state model: {model!r}")

    class Resolver:
        def __init__(self) -> None:
            self.calls: list[int] = []
            self.snapshot = SimpleNamespace(revision="release:0")

        def __call__(self, package_id: int):
            self.calls.append(package_id)
            return self.snapshot

    resolver = Resolver()
    reader = SqlAlchemyRouteStateReader(Db, resolver)  # type: ignore[arg-type]

    state = reader.read(11)

    assert state.apex_id == 11
    assert state.current_package_id == 0
    assert state.pending_package_id == pending
    assert state.waiting is waiting
    assert state.package_status == status
    assert resolver.calls == ([0] if should_resolve else [])
    assert state.runtime_revision == ("release:0" if should_resolve else None)
    assert state.runtime_snapshot is (resolver.snapshot if should_resolve else None)


def test_route_state_reader_cancels_unavailable_snapshot_but_propagates_unknown() -> (
    None
):
    class Db:
        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def get(self, model: object, identity: int) -> object:
            if model is ApexDomain:
                return SimpleNamespace(
                    site_ai_package_id=7,
                    pending_site_ai_package_id=None,
                    site_ai_package_waiting=False,
                )
            if model is SiteAiPackage:
                return SimpleNamespace(is_active=True)
            raise AssertionError(f"unexpected route-state model: {model!r}")

    def unavailable(_package_id: int):
        raise RuntimeSnapshotUnavailable("repair required")

    state = SqlAlchemyRouteStateReader(Db, unavailable).read(11)  # type: ignore[arg-type]
    assert state.package_status == "active"
    assert state.runtime_revision is None
    assert state.runtime_snapshot is None

    def unknown(_package_id: int):
        raise RuntimeSnapshotResolutionUnknown("read outcome unknown")

    with pytest.raises(RuntimeSnapshotResolutionUnknown):
        SqlAlchemyRouteStateReader(Db, unknown).read(11)  # type: ignore[arg-type]


def _resolved_contract() -> ResolvedPackageContract:
    tree = PackageTree.from_entries(
        (
            PackageTreeEntry("router.py", 0o100644, b"def run(ctx, request): pass\n"),
            PackageTreeEntry(
                "lifecycle.py",
                0o100644,
                b"LIMITS={'validation':{},'runtime':{}}\n"
                b"def prepare(ctx): pass\n"
                b"def trial(ctx): pass\n",
            ),
        )
    )
    limits = LifecycleLimits(
        validation={
            "wall_seconds": 1.0,
            "memory_bytes": 1,
            "pids": 1,
            "scratch_bytes": 1,
            "result_bytes": 1000,
            "log_bytes": 1000,
            "rpc_bytes": 1000,
        },
        runtime={
            "wall_seconds": 1.0,
            "memory_bytes": 1,
            "pids": 1,
            "scratch_bytes": 1,
            "result_bytes": 1000,
            "log_bytes": 1000,
            "rpc_bytes": 1000,
        },
    )
    return ResolvedPackageContract(
        PackageContract(tree, limits, ("router.py", "lifecycle.py")), limits
    )


def test_linux_invocation_initializes_host_deadline_before_first_timeout(
    tmp_path: Path,
) -> None:
    contract = _resolved_contract()
    invocation = LinuxInvocation(
        supervisor=SimpleNamespace(state_root=tmp_path),
        contract=contract,
        limits=InvocationLimits.parse(contract.effective_limits.validation),
        authorization=SimpleNamespace(assert_active=lambda: None),
    )
    try:
        assert invocation._host_command_deadline is None
        assert invocation._listener is not None
    finally:
        invocation.close_ingress()
        linux_boundary._remove_invocation_root(
            invocation._root,
            expected_parent=tmp_path,
        )


def test_linux_invocation_binds_control_socket_below_a_long_state_path(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / ("long-invocation-state-" + "x" * 96)
    state_root.mkdir()
    contract = _resolved_contract()
    invocation = LinuxInvocation(
        supervisor=SimpleNamespace(state_root=state_root),
        contract=contract,
        limits=InvocationLimits.parse(contract.effective_limits.validation),
        authorization=SimpleNamespace(assert_active=lambda: None),
    )
    try:
        assert len(str(invocation._control_path).encode()) > 107
        assert invocation._control_path.is_socket()
    finally:
        invocation.close_ingress()
        linux_boundary._remove_invocation_root(
            invocation._root,
            expected_parent=state_root,
        )


def test_production_execution_proves_and_pins_admission(tmp_path: Path) -> None:
    contract = _resolved_contract()
    snapshot = ExecutableRuntimeSnapshot(
        runtime=RuntimeSnapshot(7, tmp_path, contract.digest, None, None),
        contract=contract,
        revision=f"{contract.digest}:limits",
    )

    class Lease:
        def __init__(self, key: GateKey) -> None:
            self.key = key
            self.mode = GateMode.SHARED
            self.released = False
            self.held = True
            self.assertions = 0

        @property
        def fencing_token(self):
            return None

        @property
        def fence(self):
            return None

        @property
        def backend_pid(self):
            return None

        def assert_held(self) -> None:
            self.assertions += 1
            if self.released or not self.held:
                raise RuntimeError("test lease was lost")

        def release(self) -> None:
            self.released = True

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            self.release()

    class Backend:
        def __init__(self) -> None:
            self.leases: dict[GateKey, Lease] = {}

        def try_acquire_shared(self, key: GateKey) -> Lease:
            lease = Lease(key)
            self.leases[key] = lease
            return lease

        def acquire_exclusive(self, key, *, timeout=None):
            raise AssertionError("exclusive acquisition was not expected")

    class Reader:
        def read(self, apex_id: int) -> RouteState[ExecutableRuntimeSnapshot]:
            return RouteState(
                apex_id=apex_id,
                current_package_id=7,
                pending_package_id=None,
                waiting=False,
                package_status="active",
                runtime_revision=snapshot.revision,
                runtime_snapshot=snapshot,
            )

    class Router:
        def __init__(self) -> None:
            self.calls = 0
            self.authorizations: list[object] = []

        def execute(
            self,
            *,
            package_id,
            contract,
            request,
            authorization,
            apex_domain_id,
            before_commit=None,
            on_plan_budget_exhausted=None,
            plan_budget=None,
        ):
            self.calls += 1
            self.authorizations.append(authorization)
            assert apex_domain_id == 19
            assert before_commit is not None
            assert on_plan_budget_exhausted is None
            assert plan_budget is None
            before_commit(object(), {"ok": True})
            return RouterExecutionResult(package_id, {"ok": True})

    backend = Backend()
    quarantine = ExecutionGateQuarantine()
    releases = object()
    admissions = RouteAdmissionController(
        backend=backend,
        reader=Reader(),
        quarantine=quarantine,
    )
    router = Router()
    execution = ProductionPackageExecution(
        gate_backend=backend,  # type: ignore[arg-type]
        quarantine=quarantine,
        releases=releases,  # type: ignore[arg-type]
        execution=ExecutionGateController(backend, quarantine=quarantine),
        admissions=admissions,
        runtime_resolver=lambda _package_id: snapshot,  # type: ignore[arg-type]
        supervisor=object(),  # type: ignore[arg-type]
        router=router,  # type: ignore[arg-type]
        runtime_transaction_scope=object(),  # type: ignore[arg-type]
        validation_transaction_scope=object(),  # type: ignore[arg-type]
        activation_transaction_scope=object(),  # type: ignore[arg-type]
        context_factory=object(),  # type: ignore[arg-type]
    )
    settlements: list[object] = []

    assert execution.quarantine is quarantine
    assert execution.releases is releases

    with admissions.selection_scope() as selection:
        admission = selection.admit(19)
        result = execution.execute_admitted(
            admission,
            {"entrypoint": "fetch"},
            before_commit=lambda _transaction, value: settlements.append(value),
        )
        assert result == RouterExecutionResult(7, {"ok": True})
        assert router.authorizations == [admission]
        assert backend.leases[GLOBAL_EXECUTION_GATE].assertions == 3
        assert backend.leases[GateKey.package_generation(7)].assertions == 3

    assert settlements == [{"ok": True}]
    with pytest.raises(RuntimeError, match="already been released"):
        execution.execute_admitted(admission, {"entrypoint": "fetch"})
    assert router.calls == 1

    for lost_key in (
        GLOBAL_EXECUTION_GATE,
        GateKey.package_generation(7),
    ):
        with admissions.selection_scope() as selection:
            lost_admission = selection.admit(19)
            backend.leases[lost_key].held = False
            with pytest.raises(RuntimeError, match="lease was lost"):
                execution.execute_admitted(
                    lost_admission,
                    {"entrypoint": "fetch"},
                )
        assert router.calls == 1

    with admissions.selection_scope() as selection:
        poisoned_admission = selection.admit(19)
        quarantine.poison(
            BrokerProcessTerminationUnknown("maintenance began before frame entry")
        )
        with pytest.raises(RuntimeError, match="quarantined"):
            execution.execute_admitted(
                poisoned_admission,
                {"entrypoint": "fetch"},
            )
        assert poisoned_admission.quarantined
    assert router.calls == 1


@pytest.mark.parametrize(
    ("budget_terminal", "expected"),
    ((False, ["normal"]), (True, ["budget"])),
)
def test_production_execution_keeps_normal_and_budget_settlements_mutually_exclusive(
    tmp_path: Path,
    budget_terminal: bool,
    expected: list[str],
) -> None:
    contract = _resolved_contract()
    snapshot = ExecutableRuntimeSnapshot(
        runtime=RuntimeSnapshot(7, tmp_path, contract.digest, None, None),
        contract=contract,
        revision=f"{contract.digest}:limits",
    )

    class Lease:
        mode = GateMode.SHARED
        released = False
        held = True
        fencing_token = None
        fence = None
        backend_pid = None

        def __init__(self, key):
            self.key = key

        def assert_held(self):
            if not self.held:
                raise RuntimeError("lease lost")

        def release(self):
            self.released = True

    class Backend:
        def try_acquire_shared(self, key):
            return Lease(key)

    class Reader:
        def read(self, apex_id):
            return RouteState(
                apex_id=apex_id,
                current_package_id=7,
                pending_package_id=None,
                waiting=False,
                package_status="active",
                runtime_revision=snapshot.revision,
                runtime_snapshot=snapshot,
            )

    class Router:
        def execute(self, **kwargs):
            callback = (
                kwargs["on_plan_budget_exhausted"]
                if budget_terminal
                else kwargs["before_commit"]
            )
            callback(object(), None)
            return RouterExecutionResult(
                package_id=7,
                value=None,
                plan_budget_exhausted=budget_terminal,
            )

    backend = Backend()
    quarantine = ExecutionGateQuarantine()
    admissions = RouteAdmissionController(
        backend=backend,
        reader=Reader(),
        quarantine=quarantine,
    )
    execution = ProductionPackageExecution(
        gate_backend=backend,  # type: ignore[arg-type]
        quarantine=quarantine,
        releases=object(),  # type: ignore[arg-type]
        execution=ExecutionGateController(backend, quarantine=quarantine),
        admissions=admissions,
        runtime_resolver=lambda _package_id: snapshot,  # type: ignore[arg-type]
        supervisor=object(),  # type: ignore[arg-type]
        router=Router(),  # type: ignore[arg-type]
        runtime_transaction_scope=object(),  # type: ignore[arg-type]
        validation_transaction_scope=object(),  # type: ignore[arg-type]
        activation_transaction_scope=object(),  # type: ignore[arg-type]
        context_factory=object(),  # type: ignore[arg-type]
    )
    budget = PlanInvocationBudget(max_fetches=1, max_seconds=5.0)
    events: list[str] = []

    with admissions.selection_scope() as selection:
        execution.execute_admitted(
            selection.admit(19),
            {"kind": "plan", "budget": budget.as_dict()},
            before_commit=lambda *_args: events.append("normal"),
            on_plan_budget_exhausted=lambda *_args: events.append("budget"),
            plan_budget=budget,
        )

    assert events == expected


@pytest.mark.parametrize(
    ("payload", "plan_budget", "message"),
    (
        (
            {"kind": "plan", "budget": {"max_fetches": 1, "max_seconds": 5.0}},
            None,
            "host-owned invocation budget",
        ),
        (
            {"kind": "plan", "budget": {"max_fetches": 2, "max_seconds": 5.0}},
            PlanInvocationBudget(max_fetches=1, max_seconds=5.0),
            "differs from its host authority",
        ),
        (
            {"kind": "capture", "budget": {"max_fetches": 1, "max_seconds": 5.0}},
            PlanInvocationBudget(max_fetches=1, max_seconds=5.0),
            "host-owned invocation budget",
        ),
    ),
)
def test_production_execution_rejects_unpaired_or_spoofed_plan_budget(
    payload: dict[str, object],
    plan_budget: PlanInvocationBudget | None,
    message: str,
) -> None:
    execution = object.__new__(ProductionPackageExecution)
    admission = RouteAdmission(
        decision=RouteDecision.RUN,
        reason=RouteReason.READY,
        package_id=7,
        state=RouteState(
            apex_id=19,
            current_package_id=7,
            pending_package_id=None,
            waiting=False,
            package_status="active",
            runtime_revision="snapshot-a",
            runtime_snapshot=object(),
        ),
        _package_lease=object(),  # type: ignore[arg-type]
        _assert_selection_active=lambda: None,
        _quarantine_leases=object(),  # type: ignore[arg-type]
    )

    with pytest.raises((TypeError, ValueError), match=message):
        execution.execute_admitted(
            admission,
            payload,
            on_plan_budget_exhausted=(
                None if plan_budget is None else lambda *_args: None
            ),
            plan_budget=plan_budget,
        )


@pytest.mark.parametrize(
    "boundary_error",
    (
        BackendTerminationUnknown,
        BrokerProcessTerminationUnknown,
        CommittedBoundaryUnknown,
        None,
    ),
    ids=("backend", "broker_process", "committed", "poison_callback"),
)
@pytest.mark.parametrize("borrow_global_scope", [False, True])
def test_execution_boundary_failure_quarantines_both_route_leases(
    tmp_path: Path,
    boundary_error: type[ExecutionBoundaryUnknown] | None,
    borrow_global_scope: bool,
) -> None:
    contract = _resolved_contract()
    snapshot = ExecutableRuntimeSnapshot(
        runtime=RuntimeSnapshot(7, tmp_path, contract.digest, None, None),
        contract=contract,
        revision=f"{contract.digest}:limits",
    )

    class Reader:
        def read(self, apex_id: int) -> RouteState[ExecutableRuntimeSnapshot]:
            return RouteState(
                apex_id=apex_id,
                current_package_id=7,
                pending_package_id=None,
                waiting=False,
                package_status="active",
                runtime_revision=snapshot.revision,
                runtime_snapshot=snapshot,
            )

    class Router:
        def execute(self, **_kwargs: object) -> RouterExecutionResult:
            if boundary_error is None:
                quarantine.poison(
                    BrokerProcessTerminationUnknown(
                        "broker maintenance callback lost its exception"
                    )
                )
                raise RuntimeError("caller converted the platform failure")
            uncertainty = boundary_error("execution boundary could not be proved")
            raise RuntimeError("caller converted the platform failure") from uncertainty

    backend = InProcessGateBackend()
    quarantine = ExecutionGateQuarantine()
    admissions = RouteAdmissionController(
        backend=backend,
        reader=Reader(),
        quarantine=quarantine,
    )
    execution = ProductionPackageExecution(
        gate_backend=backend,  # type: ignore[arg-type]
        quarantine=quarantine,
        releases=object(),  # type: ignore[arg-type]
        execution=ExecutionGateController(backend, quarantine=quarantine),
        admissions=admissions,
        runtime_resolver=lambda _package_id: snapshot,  # type: ignore[arg-type]
        supervisor=object(),  # type: ignore[arg-type]
        router=Router(),  # type: ignore[arg-type]
        runtime_transaction_scope=object(),  # type: ignore[arg-type]
        validation_transaction_scope=object(),  # type: ignore[arg-type]
        activation_transaction_scope=object(),  # type: ignore[arg-type]
        context_factory=object(),  # type: ignore[arg-type]
    )
    outer_context = (
        execution.execution_scope() if borrow_global_scope else nullcontext()
    )

    with outer_context as global_scope:
        with admissions.selection_scope(global_scope=global_scope) as selection:
            admission = selection.admit(19)
            with pytest.raises(RuntimeError, match="caller converted"):
                execution.execute_admitted(admission, {"entrypoint": "fetch"})

            assert admission.quarantined
            assert admission.released
            assert selection.can_select is False
            with pytest.raises(RuntimeError, match="can only be closed"):
                selection.admit(19)
            assert (
                backend.acquire_exclusive(GateKey.package_generation(7), timeout=0)
                is None
            )
            assert backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0) is None

    assert quarantine.held_count == 2
    assert backend.acquire_exclusive(GateKey.package_generation(7), timeout=0) is None
    assert backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0) is None
    with admissions.selection_scope() as blocked:
        assert blocked.can_select is False
        assert blocked.decision is RouteDecision.MAINTENANCE
        assert blocked.reason is RouteReason.EXECUTION_QUARANTINED


@pytest.mark.parametrize(
    "package_id",
    (SIGNED_INT32_MIN, -1, 0, SIGNED_INT32_MAX),
)
def test_router_accepts_every_signed_package_and_commits_after_cleanup(
    tmp_path: Path,
    package_id: int,
) -> None:
    events: list[str] = []

    class Transaction:
        def commit(self) -> None:
            events.append("commit")

        def rollback(self) -> None:
            events.append("rollback")

    @contextmanager
    def transaction_scope(
        _limits: object,
        observed_package_id: int,
    ) -> Iterator[Transaction]:
        assert observed_package_id == package_id
        events.append("begin")
        yield Transaction()

    class Invocation:
        def load(self) -> object:
            events.append("load")
            return self

        def invoke_router(self, request: object) -> object:
            assert request == {
                "url": "https://example.test",
                "apex_domain_id": 19,
                "apex_hostname": "example.test",
            }
            events.append("run")
            return {"ok": True}

        def close_ingress(self) -> None:
            events.append("close_invocation")

        def terminate_and_wait(self) -> None:
            events.append("cgroup_empty")

        def assert_settled(self) -> None:
            events.append("rpc_settled")

    class Supervisor:
        def start(self, **kwargs: object) -> Invocation:
            assert kwargs["authorization"] is authorization
            events.append("start")
            return Invocation()

    class Authorization:
        def assert_active(self) -> None:
            events.append("authorize")

        def quarantine(self, cause: BaseException | None = None) -> None:
            raise AssertionError(f"unexpected quarantine: {cause!r}")

    authorization = Authorization()

    def context_factory(**kwargs: object) -> InvocationContext:
        assert kwargs["apex_domain_id"] == 19
        return InvocationContext(
            value=object(),
            close=lambda: events.append("close_context"),
            apex_domain_id=19,
            apex_hostname="example.test",
        )

    result = RouterExecutor(
        transaction_scope=transaction_scope,
        context_factory=context_factory,
        supervisor=Supervisor(),
    ).execute(
        package_id=package_id,
        contract=_resolved_contract(),
        request={"url": "https://example.test"},
        authorization=authorization,
        apex_domain_id=19,
        before_commit=lambda _transaction, value: events.append(
            f"settle:{value['ok']}"
        ),
    )

    assert result == RouterExecutionResult(package_id, {"ok": True})
    assert events == [
        "authorize",
        "begin",
        "start",
        "load",
        "run",
        "close_context",
        "close_invocation",
        "cgroup_empty",
        "rpc_settled",
        "authorize",
        "settle:True",
        "authorize",
        "commit",
    ]


@pytest.mark.parametrize(
    "package_id",
    (True, SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1),
)
def test_router_rejects_non_database_package_identity(package_id: object) -> None:
    executor = RouterExecutor(
        transaction_scope=lambda *_args: pytest.fail("transaction must not open"),
        context_factory=lambda **_kwargs: pytest.fail("context must not open"),
        supervisor=object(),  # type: ignore[arg-type]
    )

    with pytest.raises(ValueError, match="package_id"):
        executor.execute(
            package_id=package_id,  # type: ignore[arg-type]
            contract=object(),  # type: ignore[arg-type]
            request={},
            authorization=SimpleNamespace(
                assert_active=lambda: pytest.fail("authorization must not run")
            ),
        )


@pytest.mark.parametrize(
    "payload",
    (
        {"apex_domain_id": 8},
        {"apex_domain_id": True},
        {"apex_domain_id": None},
        {"apex_hostname": "other.test"},
        {"apex_hostname": None},
    ),
)
def test_router_rejects_request_identity_that_differs_from_host_context(
    payload: dict[str, object],
) -> None:
    context = InvocationContext(
        value=object(),
        close=lambda: None,
        apex_domain_id=7,
        apex_hostname="example.test",
    )

    with pytest.raises(ValueError, match="does not match admission"):
        router_runtime._bind_request_identity(
            payload,
            context,
            apex_domain_id=7,
        )


@pytest.mark.parametrize(
    "apex_domain_id",
    (-(1 << 31), -1, 0, (1 << 31) - 1),
)
def test_router_binds_every_postgresql_integer_apex_identity(
    apex_domain_id: int,
) -> None:
    context = InvocationContext(
        value=object(),
        close=lambda: None,
        apex_domain_id=apex_domain_id,
        apex_hostname="example.test",
    )

    assert router_runtime._bind_request_identity(
        {},
        context,
        apex_domain_id=apex_domain_id,
    ) == {
        "apex_domain_id": apex_domain_id,
        "apex_hostname": "example.test",
    }


@pytest.mark.parametrize("value", (True, 0.0, "0", -(1 << 31) - 1, 1 << 31))
def test_router_rejects_non_integer_or_out_of_range_admitted_apex_identity(
    value: object,
) -> None:
    context = InvocationContext(
        value=object(),
        close=lambda: None,
        apex_domain_id=7,
        apex_hostname="example.test",
    )

    with pytest.raises(ValueError, match="PostgreSQL INTEGER"):
        router_runtime._bind_request_identity(
            {},
            context,
            apex_domain_id=value,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    ("context_apex_domain_id", "admitted_apex_domain_id"),
    ((8, 7), (True, 1)),
)
def test_router_rejects_context_identity_that_differs_from_admission(
    context_apex_domain_id: object,
    admitted_apex_domain_id: int,
) -> None:
    context = InvocationContext(
        value=object(),
        close=lambda: None,
        apex_domain_id=context_apex_domain_id,  # type: ignore[arg-type]
        apex_hostname="example.test",
    )

    with pytest.raises(RuntimeError, match="lacks host-bound apex identity"):
        router_runtime._bind_request_identity(
            {},
            context,
            apex_domain_id=admitted_apex_domain_id,
        )


def test_immutable_runtime_resolver_rechecks_tree_and_freezes_limit_revision(
    tmp_path: Path,
) -> None:
    source = tmp_path / "release"
    source.mkdir()
    (source / "router.py").write_text(
        "def run(ctx, request):\n    return None\n",
        encoding="utf-8",
    )
    (source / "lifecycle.py").write_text(
        "LIMITS={'validation':{},'runtime':{}}\n"
        "def prepare(ctx):\n    pass\n"
        "def trial(ctx):\n    pass\n",
        encoding="utf-8",
    )
    tree = PackageTree.capture(source)

    class Releases:
        def current(self, package_id: int) -> RuntimeSnapshot:
            return RuntimeSnapshot(package_id, source, tree.digest, None, None)

    limits = _resolved_contract().effective_limits
    resolver = ImmutableRuntimeResolver(Releases(), lambda: limits)  # type: ignore[arg-type]

    snapshot = resolver(0)

    assert snapshot.runtime.digest == tree.digest
    assert snapshot.contract.digest == tree.digest
    assert snapshot.revision.startswith(f"{tree.digest}:")


@pytest.mark.parametrize(
    ("failure", "expected"),
    (
        (PackageReleaseError("corrupt snapshot"), RuntimeSnapshotUnavailable),
        (
            PackageReleaseReadError("storage read failed"),
            RuntimeSnapshotResolutionUnknown,
        ),
    ),
)
def test_runtime_resolver_types_stable_corruption_separately_from_unknown_io(
    failure: Exception,
    expected: type[Exception],
) -> None:
    class Releases:
        def current(self, _package_id: int) -> RuntimeSnapshot:
            raise failure

    resolver = ImmutableRuntimeResolver(  # type: ignore[arg-type]
        Releases(),
        lambda: _resolved_contract().effective_limits,
    )

    with pytest.raises(expected):
        resolver(7)


def test_runtime_resolver_classifies_invalid_contract_as_unavailable(
    tmp_path: Path,
) -> None:
    source = tmp_path / "invalid-release"
    source.mkdir()
    (source / "router.py").write_text(
        "def run(ctx, request):\n    return None\n",
        encoding="utf-8",
    )
    tree = PackageTree.capture(source)

    class Releases:
        def current(self, package_id: int) -> RuntimeSnapshot:
            return RuntimeSnapshot(package_id, source, tree.digest, None, None)

    resolver = ImmutableRuntimeResolver(  # type: ignore[arg-type]
        Releases(),
        lambda: _resolved_contract().effective_limits,
    )

    with pytest.raises(RuntimeSnapshotUnavailable):
        resolver(7)


def test_router_settlement_cas_failure_rolls_back_before_commit(tmp_path: Path) -> None:
    events: list[str] = []

    class Transaction:
        def commit(self) -> None:
            events.append("commit")

        def rollback(self) -> None:
            events.append("rollback")

    @contextmanager
    def transaction_scope(
        _limits: object,
        package_id: int,
    ) -> Iterator[Transaction]:
        assert package_id == 1
        yield Transaction()

    class Invocation:
        def load(self):
            return self

        def invoke_router(self, _request):
            return None

        def close_ingress(self):
            pass

        def terminate_and_wait(self):
            pass

        def assert_settled(self):
            pass

    class Supervisor:
        def start(self, **_kwargs):
            return Invocation()

    executor = RouterExecutor(
        transaction_scope=transaction_scope,
        context_factory=lambda **_kwargs: InvocationContext(object(), lambda: None),
        supervisor=Supervisor(),
    )

    def lose_cursor_cas(_transaction: object, _value: object) -> None:
        raise LookupError("cursor CAS lost")

    authorization = SimpleNamespace(
        assert_active=lambda: None,
        quarantine=lambda _cause=None: None,
    )

    with pytest.raises(LookupError, match="cursor CAS lost"):
        executor.execute(
            package_id=1,
            contract=_resolved_contract(),
            request={},
            authorization=authorization,
            before_commit=lose_cursor_cas,
        )
    assert events == ["rollback"]


@pytest.mark.parametrize("grouped", [False, True])
def test_router_commits_clean_plan_budget_terminal_and_uses_only_continuation(
    grouped: bool,
) -> None:
    events: list[str] = []
    budget = PlanInvocationBudget(max_fetches=1, max_seconds=5.0)

    class Transaction:
        def commit(self) -> None:
            events.append("commit")

        def rollback(self) -> None:
            events.append("rollback")

    @contextmanager
    def transaction_scope(_limits, _package_id):
        yield Transaction()

    class Invocation:
        def load(self):
            return None

        def invoke_router(self, _request):
            budget.precharge_network_attempt()
            with pytest.raises(PlanInvocationBudgetExhausted):
                budget.precharge_network_attempt()
            failure = PlanInvocationBudgetExhausted("exhausted")
            if grouped:
                raise ExceptionGroup(
                    "budget",
                    [
                        failure,
                        ExceptionGroup(
                            "nested budget",
                            [PlanInvocationBudgetExhausted("exhausted")],
                        ),
                    ],
                )
            raise failure

        def close_ingress(self):
            pass

        def terminate_and_wait(self):
            pass

        def assert_settled(self):
            raise PlanInvocationBudgetExhausted("exhausted")

    executor = RouterExecutor(
        transaction_scope=transaction_scope,
        context_factory=lambda **_kwargs: InvocationContext(object(), lambda: None),
        supervisor=SimpleNamespace(start=lambda **_kwargs: Invocation()),
    )
    result = executor.execute(
        package_id=1,
        contract=_resolved_contract(),
        request={},
        authorization=SimpleNamespace(assert_active=lambda: None),
        before_commit=lambda *_args: events.append("normal"),
        on_plan_budget_exhausted=lambda *_args: events.append("continuation"),
        plan_budget=budget,
    )

    assert result.plan_budget_exhausted is True
    assert events == ["continuation", "commit"]


def test_router_rolls_back_mixed_plan_budget_and_cleanup_failure() -> None:
    events: list[str] = []
    budget = PlanInvocationBudget(max_fetches=1, max_seconds=5.0)

    class Transaction:
        def commit(self) -> None:
            events.append("commit")

        def rollback(self) -> None:
            events.append("rollback")

    @contextmanager
    def transaction_scope(_limits, _package_id):
        yield Transaction()

    class Invocation:
        def load(self):
            return None

        def invoke_router(self, _request):
            budget.precharge_network_attempt()
            with pytest.raises(PlanInvocationBudgetExhausted):
                budget.precharge_network_attempt()
            raise ExceptionGroup(
                "mixed",
                [
                    PlanInvocationBudgetExhausted("exhausted"),
                    ExceptionGroup("cleanup", [OSError("cleanup failed")]),
                ],
            )

        def close_ingress(self):
            pass

        def terminate_and_wait(self):
            pass

        def assert_settled(self):
            raise PlanInvocationBudgetExhausted("exhausted")

    executor = RouterExecutor(
        transaction_scope=transaction_scope,
        context_factory=lambda **_kwargs: InvocationContext(object(), lambda: None),
        supervisor=SimpleNamespace(start=lambda **_kwargs: Invocation()),
    )

    with pytest.raises(ExceptionGroup) as raised:
        executor.execute(
            package_id=1,
            contract=_resolved_contract(),
            request={},
            authorization=SimpleNamespace(assert_active=lambda: None),
            on_plan_budget_exhausted=lambda *_args: events.append("continuation"),
            plan_budget=budget,
        )
    assert raised.value.subgroup(PlanInvocationBudgetExhausted) is not None
    cleanup = raised.value.subgroup(OSError)
    assert cleanup is not None
    assert "cleanup failed" in repr(cleanup)
    assert events == ["rollback"]


@pytest.mark.parametrize(
    "response",
    (
        InvocationDeadlineExceeded("timed out"),
        {"ok": True, "value": None},
        {"ok": False, "error": "candidate_error"},
    ),
)
def test_linux_command_uses_host_elapsed_budget_terminal(response: object) -> None:
    now = [10.0]
    budget = PlanInvocationBudget(
        max_fetches=1,
        max_seconds=2.0,
        clock=lambda: now[0],
    )
    invocation = object.__new__(LinuxInvocation)
    invocation._authorization = SimpleNamespace(assert_active=lambda: None)
    invocation._control = SimpleNamespace(settimeout=lambda _timeout: None)
    invocation._sealed = False
    invocation._plan_budget = budget
    invocation._output = None
    invocation._remaining = lambda: 1.0
    invocation._send = lambda *_args: None

    def receive(_control):
        now[0] = 12.0
        if isinstance(response, BaseException):
            raise response
        return response

    invocation._receive_result = receive

    with pytest.raises(PlanInvocationBudgetExhausted) as raised:
        invocation._command({"op": "run"}, stage="run")
    assert type(raised.value) is PlanInvocationBudgetExhausted
    assert budget.exhausted_reason == "max_seconds"


@pytest.mark.parametrize(
    "response",
    (
        InvocationDeadlineExceeded("timed out"),
        {"ok": True, "value": None},
        {"ok": False, "error": "candidate_error"},
    ),
)
def test_linux_command_uses_latched_fetch_budget_terminal(response: object) -> None:
    budget = PlanInvocationBudget(max_fetches=1, max_seconds=5.0)
    budget.precharge_network_attempt()
    with pytest.raises(PlanInvocationBudgetExhausted):
        budget.precharge_network_attempt()
    invocation = object.__new__(LinuxInvocation)
    invocation._authorization = SimpleNamespace(assert_active=lambda: None)
    invocation._control = SimpleNamespace(settimeout=lambda _timeout: None)
    invocation._sealed = False
    invocation._plan_budget = budget
    invocation._output = None
    invocation._remaining = lambda: 1.0
    invocation._send = lambda *_args: None
    invocation._receive_result = lambda _control: response

    with pytest.raises(PlanInvocationBudgetExhausted) as raised:
        invocation._command({"op": "run"}, stage="run")
    assert type(raised.value) is PlanInvocationBudgetExhausted
    assert budget.exhausted_reason == "max_fetches"


def test_linux_command_preserves_runtime_timeout_before_plan_deadline() -> None:
    budget = PlanInvocationBudget(max_fetches=1, max_seconds=5.0)
    invocation = object.__new__(LinuxInvocation)
    invocation._authorization = SimpleNamespace(assert_active=lambda: None)
    invocation._control = SimpleNamespace(settimeout=lambda _timeout: None)
    invocation._sealed = False
    invocation._plan_budget = budget
    invocation._output = None
    invocation._remaining = lambda: 1.0
    invocation._send = lambda *_args: None
    invocation._receive_result = lambda _control: (_ for _ in ()).throw(
        InvocationDeadlineExceeded("runtime deadline")
    )

    with pytest.raises(InvocationFailed) as raised:
        invocation._command({"op": "run"}, stage="run")
    assert type(raised.value) is InvocationFailed
    assert not isinstance(raised.value, PlanInvocationBudgetExhausted)
    assert budget.exhausted is False


def test_production_supervisor_start_accepts_and_rechecks_lifecycle_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = _resolved_contract()
    source = tmp_path / "source"
    source.mkdir()
    for entry in contract.tree.entries:
        target = source / entry.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    captured: dict[str, object] = {}

    def fake_invocation(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(linux_boundary, "LinuxInvocation", fake_invocation)
    supervisor = object.__new__(LinuxInvocationSupervisor)
    authorization = SimpleNamespace(
        assert_active=lambda: None,
        quarantine=lambda _cause=None: None,
    )

    LinuxInvocationSupervisor.start(
        supervisor,
        contract=contract,
        source=source,
        limits=contract.effective_limits.validation,
        authorization=authorization,
    )

    assert captured["supervisor"] is supervisor
    assert captured["contract"] is contract
    assert captured["authorization"] is authorization

    (source / "router.py").write_text(
        "def run(ctx, request): return 'changed'\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="package tree digest changed"):
        LinuxInvocationSupervisor.start(
            supervisor,
            contract=contract,
            source=source,
            limits=contract.effective_limits.validation,
            authorization=authorization,
        )


def test_sandbox_argv_uses_host_identity_privilege_drop(tmp_path: Path) -> None:
    mask_path = Path("/usr/share/doc/bubblewrap")
    invocation = object.__new__(LinuxInvocation)
    invocation._supervisor = SimpleNamespace(
        config=LinuxIsolationConfig(
            delegated_cgroup_root=tmp_path / "unused-cgroup",
            invocation_state_root=tmp_path / "unused-state",
            runtime_uid=65534,
            runtime_gid=65534,
            mask_paths=(mask_path,),
        )
    )
    invocation._package = tmp_path / "package"
    invocation._ipc = tmp_path / "ipc"
    invocation._control_token = "token"
    invocation._limits = InvocationLimits(1.0, 1, 1, 1, 1, 1, 1)

    argv = invocation._sandbox_argv()

    assert "--unshare-all" not in argv
    assert "--unshare-user" not in argv
    assert "--disable-userns" not in argv
    assert {
        "--unshare-ipc",
        "--unshare-pid",
        "--unshare-uts",
        "--unshare-net",
    } <= set(argv)
    assert "--share-net" not in argv
    assert "/privilege-launcher" in argv
    assert "--reuid" in argv
    assert "--regid" in argv
    assert "CAP_NET_RAW" not in argv
    assert "--require-net-raw" not in argv
    assert "--bounding-set=-all" in argv
    assert "--inh-caps=-all" in argv
    assert "--ambient-caps=-all" in argv
    assert "--no-new-privs" in argv
    assert argv[argv.index("--setenv", argv.index("PWD") - 1) + 1] == "PWD"
    usr_bind = argv.index("/usr", argv.index("--ro-bind"))
    mask_mount = argv.index(str(mask_path), usr_bind + 1)
    assert usr_bind < mask_mount < argv.index("--symlink")
    assert argv[mask_mount - 3 : mask_mount + 7] == (
        "--size",
        "4096",
        "--tmpfs",
        str(mask_path),
        "--chmod",
        "0555",
        str(mask_path),
        "--remount-ro",
        str(mask_path),
        "--symlink",
    )
    child_mask = argv.index("--masked-path")
    assert argv[child_mask + 1] == str(mask_path)


def test_child_hello_requires_kernel_proved_netns_and_zero_capabilities(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invocation = object.__new__(LinuxInvocation)
    invocation._supervisor = SimpleNamespace(
        config=SimpleNamespace(
            runtime_uid=65534,
            runtime_gid=65534,
            mask_paths=(),
        )
    )
    invocation._control_token = "token"
    peer_boundary = {
        "pid": 321,
        "uid": 65534,
        "gid": 65534,
        "network_namespace": {"device": 4, "inode": 200},
        "capabilities": {
            "CapInh": 0,
            "CapPrm": 0,
            "CapEff": 0,
            "CapBnd": 0,
            "CapAmb": 0,
        },
    }
    monkeypatch.setattr(
        linux_boundary,
        "_trusted_child_boundary",
        lambda control: peer_boundary,
    )
    monkeypatch.setattr(
        linux_boundary,
        "_network_namespace_identity",
        lambda _path: {"device": 4, "inode": 100},
    )
    boundary = {
        "uid": 65534,
        "gid": 65534,
        "host_identity": True,
        "system_masks": [],
        "pid_namespace": True,
        "package_read_only": True,
        "scratch_bounded": True,
        "clean_environment": True,
        "clean_fds": True,
        "no_new_privileges": True,
        "network_namespace": {"device": 4, "inode": 200},
        "capabilities": dict(peer_boundary["capabilities"]),
    }
    control = object()
    hello = {"op": "hello", "token": "token", "boundary": boundary}

    assert invocation._valid_child_hello(hello, control) is True  # type: ignore[arg-type]

    for field, value in (
        ("uid", 1),
        ("gid", 1),
        ("network_namespace", {"device": 4, "inode": 100}),
        (
            "capabilities",
            {**peer_boundary["capabilities"], "CapEff": 1},
        ),
    ):
        monkeypatch.setattr(
            linux_boundary,
            "_trusted_child_boundary",
            lambda control, field=field, value=value: {
                **peer_boundary,
                field: value,
            },
        )
        assert invocation._valid_child_hello(hello, control) is False  # type: ignore[arg-type]

    monkeypatch.setattr(
        linux_boundary,
        "_trusted_child_boundary",
        lambda control: peer_boundary,
    )
    assert (
        invocation._valid_child_hello(
            {
                **hello,
                "boundary": {
                    **boundary,
                    "network_namespace": {"device": 4, "inode": 201},
                },
            },
            control,  # type: ignore[arg-type]
        )
        is False
    )


def test_trusted_child_boundary_reads_peercred_netns_and_all_capability_sets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status = tmp_path / "status"
    status.write_text(
        "CapInh:\t0000000000000000\n"
        "CapPrm:\t0000000000000000\n"
        "CapEff:\t0000000000000000\n"
        "CapBnd:\t0000000000000000\n"
        "CapAmb:\t0000000000000000\n",
        encoding="ascii",
    )

    class Control:
        def getsockopt(self, level: int, option: int, size: int) -> bytes:
            assert (level, option, size) == (
                socket.SOL_SOCKET,
                socket.SO_PEERCRED,
                struct.calcsize("3i"),
            )
            return struct.pack("3i", 321, 65534, 65534)

    monkeypatch.setattr(
        linux_boundary,
        "_network_namespace_identity",
        lambda path: (
            {"device": 4, "inode": 200}
            if path == Path("/proc/321/ns/net")
            else pytest.fail(f"unexpected path: {path}")
        ),
    )
    original_capability_state = linux_boundary._capability_state
    monkeypatch.setattr(
        linux_boundary,
        "_capability_state",
        lambda path: (
            original_capability_state(status)
            if path == Path("/proc/321/status")
            else pytest.fail(f"unexpected path: {path}")
        ),
    )

    assert linux_boundary._trusted_child_boundary(Control()) == {  # type: ignore[arg-type]
        "pid": 321,
        "uid": 65534,
        "gid": 65534,
        "network_namespace": {"device": 4, "inode": 200},
        "capabilities": {
            "CapInh": 0,
            "CapPrm": 0,
            "CapEff": 0,
            "CapBnd": 0,
            "CapAmb": 0,
        },
    }


def test_cleanup_uses_fresh_deadline_and_can_retry_after_partial_failure(
    tmp_path: Path,
) -> None:
    class Cgroup:
        def __init__(self) -> None:
            self.waits = 0
            self.removed = False
            self.deadlines: list[float] = []

        def kill(self) -> None:
            pass

        def wait_empty(self, *, deadline: float) -> None:
            self.deadlines.append(deadline)
            self.waits += 1
            if self.waits == 1:
                raise InvocationDeadlineExceeded("still populated")

        def close(self) -> None:
            if self.waits < 2:
                raise RuntimeError("still populated")
            self.removed = True

    class Transaction:
        def seal(self) -> None:
            pass

        def assert_settled(self) -> object:
            return SimpleNamespace(
                broker_id="broker",
                db_backend_pid=42,
                committable=True,
            )

    class Helper:
        def __init__(self) -> None:
            self.prove_timeouts: list[float] = []

        def seal(self) -> None:
            pass

        def prove_settled(self, *, timeout: float) -> object:
            self.prove_timeouts.append(timeout)
            return SimpleNamespace(
                broker_id="helper-broker",
                backend_id="helper-backend",
                committable=True,
                clean_budget_terminal=False,
            )

        def close(self) -> None:
            pass

    root = tmp_path / "state" / "invocation"
    root.mkdir(parents=True)
    cgroup = Cgroup()
    transaction = Transaction()
    helper = Helper()
    quarantined: list[BaseException] = []
    invocation = object.__new__(LinuxInvocation)
    invocation._supervisor = SimpleNamespace(
        config=SimpleNamespace(cleanup_seconds=2.0),
        state_root=root.parent,
    )
    invocation._root = root
    invocation._deadline = 0.0
    invocation._transaction = transaction
    invocation._helper = helper
    invocation._authorization = SimpleNamespace(
        quarantine=quarantined.append,
    )
    invocation._control = None
    invocation._listener = None
    invocation._cgroup = cgroup
    invocation._pid = None
    invocation._output = None
    invocation._sealed = False
    invocation._terminated = False
    invocation._cgroup_empty = False
    invocation._child_reaped = True
    invocation._settlement = None
    invocation._settlement_failure = None
    invocation._lock = Lock()
    invocation._cleanup_lock = Lock()

    with pytest.raises(InvocationDeadlineExceeded):
        invocation.terminate_and_wait()

    assert invocation._terminated is False
    assert len(quarantined) == 1
    assert cgroup.deadlines[0] > linux_boundary.time.monotonic()

    invocation.terminate_and_wait()
    invocation.assert_settled()

    assert invocation._terminated is True
    assert cgroup.removed is True
    assert invocation.settlement_proof is not None
    assert invocation.settlement_proof.cgroup_empty is True
    assert invocation.settlement_proof.child_reaped is True
    assert helper.prove_timeouts and helper.prove_timeouts[0] > 0
    assert not root.exists()


@pytest.mark.parametrize(
    ("helper_committable", "broker_committable", "expected"),
    (
        (False, True, HelperSettlementError),
        (True, False, TransactionNotCommittable),
    ),
)
def test_settled_noncommittable_invocation_fails_without_quarantine(
    tmp_path: Path,
    helper_committable: bool,
    broker_committable: bool,
    expected: type[BaseException],
) -> None:
    class Transaction:
        def assert_settled(self) -> object:
            return SimpleNamespace(
                broker_id="broker",
                db_backend_pid=42,
                committable=broker_committable,
            )

    class Helper:
        def prove_settled(self, *, timeout: float) -> object:
            assert timeout > 0
            return SimpleNamespace(
                broker_id="helper-broker",
                backend_id="helper-backend",
                committable=helper_committable,
                clean_budget_terminal=False,
            )

        def close(self) -> None:
            pass

    root = tmp_path / "state" / "invocation"
    root.mkdir(parents=True)
    quarantined: list[BaseException] = []
    invocation = object.__new__(LinuxInvocation)
    invocation._supervisor = SimpleNamespace(
        config=SimpleNamespace(cleanup_seconds=1.0),
        state_root=root.parent,
    )
    invocation._root = root
    invocation._transaction = Transaction()
    invocation._helper = Helper()
    invocation._authorization = SimpleNamespace(quarantine=quarantined.append)
    invocation._terminated = True
    invocation._cgroup = None
    invocation._pid = None
    invocation._output = None
    invocation._cgroup_empty = True
    invocation._child_reaped = True
    invocation._settlement = None
    invocation._settlement_failure = None
    invocation._cleanup_lock = Lock()

    with pytest.raises(expected):
        invocation.assert_settled()

    assert quarantined == []
    assert invocation.settlement_proof is not None
    assert root.exists() is False
    with pytest.raises(expected):
        invocation.assert_settled()


def test_settled_invocation_records_host_cleanup_debt_without_quarantine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Cgroup:
        def kill(self) -> None:
            pass

        def wait_empty(self, *, deadline: float) -> None:
            assert deadline > 0

        def close(self) -> None:
            raise OSError("empty cgroup directory is busy")

    class Transaction:
        def seal(self) -> None:
            pass

        def assert_settled(self) -> object:
            return SimpleNamespace(
                broker_id="broker",
                db_backend_pid=42,
                committable=True,
            )

    class Helper:
        def seal(self) -> None:
            pass

        def prove_settled(self, *, timeout: float) -> object:
            assert timeout > 0
            return SimpleNamespace(
                broker_id="helper-broker",
                backend_id="helper-backend",
                committable=True,
                clean_budget_terminal=False,
            )

        def close(self) -> None:
            raise OSError("dead helper handle did not close")

    root = tmp_path / "state" / "invocation"
    root.mkdir(parents=True)
    quarantined: list[BaseException] = []
    invocation = object.__new__(LinuxInvocation)
    invocation._supervisor = SimpleNamespace(
        config=SimpleNamespace(cleanup_seconds=1.0),
        state_root=root.parent,
    )
    invocation._root = root
    invocation._transaction = Transaction()
    invocation._helper = Helper()
    invocation._authorization = SimpleNamespace(quarantine=quarantined.append)
    invocation._control = None
    invocation._listener = None
    invocation._cgroup = Cgroup()
    invocation._pid = None
    invocation._output = None
    invocation._sealed = False
    invocation._terminated = False
    invocation._cgroup_empty = False
    invocation._child_reaped = True
    invocation._settlement = None
    invocation._settlement_failure = None
    invocation._cleanup_debt = []
    invocation._lock = Lock()
    invocation._cleanup_lock = Lock()
    monkeypatch.setattr(
        linux_boundary,
        "_remove_invocation_root",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError("private invocation directory is busy")
        ),
    )

    invocation.terminate_and_wait()
    invocation.assert_settled()

    assert quarantined == []
    assert invocation.settlement_proof is not None
    assert invocation.settlement_proof.cleanup_debt == (
        "empty cgroup removal: OSError",
        "settled helper close: OSError",
        "invocation root removal: OSError",
    )


def test_close_ingress_closes_control_even_when_broker_seal_fails() -> None:
    events: list[str] = []

    class Channel:
        def shutdown(self, _how: int) -> None:
            events.append("shutdown")

        def close(self) -> None:
            events.append("close_control")

    class Listener:
        def close(self) -> None:
            events.append("close_listener")

    class Transaction:
        def seal(self) -> None:
            events.append("seal")
            raise RuntimeError("cancel failed")

    class Helper:
        def seal(self) -> None:
            events.append("seal_helper")

    class Authorization:
        def quarantine(self, cause: BaseException | None = None) -> None:
            assert isinstance(cause, RuntimeError)
            events.append("quarantine")

    invocation = object.__new__(LinuxInvocation)
    invocation._lock = Lock()
    invocation._sealed = False
    invocation._transaction = Transaction()
    invocation._helper = Helper()
    invocation._authorization = Authorization()
    invocation._control = Channel()
    invocation._listener = Listener()

    with pytest.raises(RuntimeError, match="cancel failed"):
        invocation.close_ingress()

    assert invocation._control is None
    assert invocation._listener is None
    assert events == [
        "seal_helper",
        "seal",
        "close_listener",
        "shutdown",
        "close_control",
    ]


def test_assert_settled_rejects_boolean_only_cleanup_claim() -> None:
    invocation = object.__new__(LinuxInvocation)
    invocation._cleanup_lock = Lock()
    invocation._terminated = True
    invocation._cgroup = object()
    invocation._pid = None
    invocation._output = None
    invocation._cgroup_empty = False
    invocation._child_reaped = True
    invocation._settlement = None

    with pytest.raises(BrokerSettlementError, match="child/cgroup cleanup"):
        invocation.assert_settled()
