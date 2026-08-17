from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
import inspect
import os
from pathlib import Path
import signal
import socket
from threading import Thread
from types import MappingProxyType
from uuid import UUID

import pytest

from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.site_ai import db_broker
from webarchiver.site_ai.db_broker import (
    BackendEndProof,
    BackendTerminationUnknown,
    BrokerEndpoint,
    BrokerLimitExceeded,
    BrokerSettlementProof,
    BrokerSettlementError,
    CommittedBoundaryUnknown,
    CommitOutcomeUnknown,
    DatabaseBrokerError,
    DatabaseClient,
    DatabaseResult,
    PlatformResult,
    RollbackOutcomeUnknown,
    SqlPolicy,
    SqlPolicyError,
    TransactionNotCommittable,
    TransactionState,
    _FRAME_HEADER,
    _RpcBudget,
    _decode_value,
    _encode_value,
    _recv_frame,
    _send_frame,
    _verify_data_role,
)
from webarchiver.site_ai.db_broker_resources import (
    CgroupBrokerProcessResourceController,
)
from webarchiver.site_ai.db_broker_transaction import (
    BrokerPhase,
    BrokeredTransaction,
    PsycopgConnectionSpec,
)
from webarchiver.site_ai.db_broker_process import (
    _PackageFrameReader,
    _Worker,
    _public_package_error,
    run_broker_worker,
)


def test_public_database_error_contains_only_value_free_diagnostics() -> None:
    class Diagnostic:
        statement_position = "37"
        message_detail = "DETAIL_SENTINEL"
        context = "CONTEXT_SENTINEL"
        schema_name = "SCHEMA_SENTINEL"
        table_name = "TABLE_SENTINEL"
        column_name = "COLUMN_SENTINEL"

    class UndefinedColumn(Exception):
        sqlstate = "42703"
        diag = Diagnostic()

    payload = _public_package_error(
        UndefinedColumn("SELECT secret_value FROM private_table"),
        call_index=7,
    )

    assert payload == {
        "ok": False,
        "error": "database_error",
        "message": "database operation failed",
        "database": {
            "origin": "ctx.db.execute",
            "error_kind": "UndefinedColumn",
            "sqlstate": "42703",
            "call_index": 7,
            "server_statement_position": 37,
        },
    }
    encoded = str(payload)
    for secret in (
        "secret_value",
        "private_table",
        "DETAIL_SENTINEL",
        "CONTEXT_SENTINEL",
        "SCHEMA_SENTINEL",
        "TABLE_SENTINEL",
        "COLUMN_SENTINEL",
    ):
        assert secret not in encoded


def test_public_database_error_normalizes_untrusted_diagnostic_shape() -> None:
    class Weird(Exception):
        sqlstate = "not-a-sqlstate"

    payload = _public_package_error(Weird("ignored"), call_index=1)
    assert payload["message"] == "database operation failed"
    assert payload["database"] == {
        "origin": "ctx.db.execute",
        "error_kind": "DatabaseError",
        "sqlstate": "unknown",
        "call_index": 1,
    }


@pytest.mark.parametrize(
    "position",
    (None, "", "0", "-1", "1.5", "１２", True, 0, 2_147_483_648),
)
def test_public_database_error_omits_unsafe_statement_position(
    position: object,
) -> None:
    class Diagnostic:
        statement_position = position

    class SyntaxError(Exception):
        sqlstate = "42601"
        diag = Diagnostic()

    payload = _public_package_error(SyntaxError("SQL_SENTINEL"), call_index=3)

    assert payload["message"] == "database operation failed"
    assert payload["database"] == {
        "origin": "ctx.db.execute",
        "error_kind": "SyntaxError",
        "sqlstate": "42601",
        "call_index": 3,
    }
    assert "SQL_SENTINEL" not in str(payload)


def test_package_database_error_call_index_is_code_owned_and_monotonic() -> None:
    class SyntaxFailure(Exception):
        sqlstate = "42601"

    worker = object.__new__(_Worker)
    worker.client = object()
    worker.package_authenticated = True
    worker.sealed = False
    worker.package_request_seen = False
    worker.package_call_index = 0
    worker.active_requests = 0
    worker.commit_forbidden = False
    responses: list[dict[str, object]] = []
    worker._execute_package_message = lambda _message: (_ for _ in ()).throw(
        SyntaxFailure("SQL_SENTINEL")
    )
    worker._send_package = responses.append
    worker._urgent_pending = lambda: False

    worker._handle_package({"op": "execute", "sql": "SQL_SENTINEL", "params": None})
    worker._handle_package({"op": "execute", "sql": "SQL_SENTINEL", "params": None})

    assert [response["database"]["call_index"] for response in responses] == [
        1,
        2,
    ]
    assert worker.active_requests == 0
    assert worker.commit_forbidden is True
    assert "SQL_SENTINEL" not in str(responses)


def test_public_sql_policy_error_exposes_allowlisted_positional_reason_only() -> None:
    secret = "must-not-cross"
    try:
        SqlPolicy().validate(
            f"SELECT %s, %s /* {secret} */",
            ["private-value"],
        )
    except SqlPolicyError as exc:
        payload = _public_package_error(exc, call_index=1)
    else:
        raise AssertionError("policy unexpectedly accepted mismatched parameters")

    assert payload == {
        "ok": False,
        "error": "sql_rejected",
        "message": "database statement is not permitted",
        "reason_code": "positional_parameter_count_mismatch",
    }
    assert secret not in str(payload)
    assert "private-value" not in str(payload)


def test_public_sql_policy_error_uses_safe_default_without_detail() -> None:
    secret = "SELECT secret_value FROM private_table"

    payload = _public_package_error(SqlPolicyError(secret), call_index=1)

    assert payload == {
        "ok": False,
        "error": "sql_rejected",
        "message": "database statement is not permitted",
        "reason_code": "statement_policy_rejected",
    }
    assert secret not in str(payload)


def test_public_sql_policy_error_rechecks_reason_code_at_wire_boundary() -> None:
    failure = SqlPolicyError("safe host detail")
    failure.reason_code = "secret-derived-reason"

    payload = _public_package_error(failure, call_index=1)

    assert payload["reason_code"] == "statement_policy_rejected"
    assert "secret-derived-reason" not in str(payload)


def test_connection_spec_is_immutable_and_never_reveals_credentials() -> None:
    secret = "postgresql://data:very-secret@db.example/project"
    options = {"password": "another-secret", "connect_timeout": 1}

    spec = PsycopgConnectionSpec(
        secret,
        owner_role="webarchiver_owner",
        kwargs=options,
    )
    options["password"] = "changed"

    assert isinstance(spec.kwargs, MappingProxyType)
    assert spec.kwargs["password"] == "another-secret"
    assert "very-secret" not in repr(spec)
    assert "another-secret" not in repr(spec)


@pytest.mark.parametrize(
    "key",
    (
        "application_name",
        "autocommit",
        "connection_factory",
        "context",
        "cursor_factory",
        "row_factory",
    ),
)
def test_connection_spec_reserves_process_owned_driver_options(key: str) -> None:
    with pytest.raises(ValueError, match="broker-owned"):
        PsycopgConnectionSpec(
            "postgresql:///project",
            owner_role="webarchiver_owner",
            kwargs={key: "forbidden"},
        )


def test_production_transaction_has_no_thread_or_callable_fallback() -> None:
    spec = PsycopgConnectionSpec(
        "postgresql:///project",
        owner_role="webarchiver_owner",
    )
    testing = object()

    with pytest.raises(TypeError, match="cgroup resource controller"):
        BrokeredTransaction(
            spec,
            data_transaction_fence=DataTransactionFence.project(),
            backend_control_connect=lambda: object(),
            resource_controller=testing,  # type: ignore[arg-type]
            memory_bytes=1,
            pids=1,
            wall_seconds=1.0,
            cleanup_seconds=1.0,
            rpc_bytes=1,
        )
    with pytest.raises(TypeError, match="PsycopgConnectionSpec"):
        BrokeredTransaction(
            lambda: object(),  # type: ignore[arg-type]
            data_transaction_fence=DataTransactionFence.project(),
            backend_control_connect=lambda: object(),
            resource_controller=object(),  # type: ignore[arg-type]
            memory_bytes=1,
            pids=1,
            wall_seconds=1.0,
            cleanup_seconds=1.0,
            rpc_bytes=1,
        )

    assert not hasattr(db_broker, "InvocationDbBroker")
    assert not hasattr(db_broker, "ThreadedBrokeredTransactionTestDouble")


def test_production_transaction_exposes_only_phase_specific_sql_lanes() -> None:
    controller = object.__new__(CgroupBrokerProcessResourceController)
    transaction = BrokeredTransaction(
        PsycopgConnectionSpec(
            "postgresql:///project",
            owner_role="webarchiver_owner",
        ),
        data_transaction_fence=DataTransactionFence.project(),
        backend_control_connect=lambda: object(),
        resource_controller=controller,
        memory_bytes=1,
        pids=1,
        wall_seconds=1.0,
        cleanup_seconds=1.0,
        rpc_bytes=1,
    )

    assert callable(transaction.control_execute)
    assert callable(transaction.helper_execute)
    assert callable(transaction.seal)
    assert callable(transaction.assert_settled)
    assert not hasattr(transaction, "broker")
    assert not hasattr(transaction, "platform_execute")
    assert not hasattr(transaction, "connection")


def test_production_control_lane_accepts_only_clean_settled_phase() -> None:
    controller = object.__new__(CgroupBrokerProcessResourceController)
    transaction = BrokeredTransaction(
        PsycopgConnectionSpec(
            "postgresql:///project",
            owner_role="webarchiver_owner",
        ),
        data_transaction_fence=DataTransactionFence.project(),
        backend_control_connect=lambda: object(),
        resource_controller=controller,
        memory_bytes=1,
        pids=1,
        wall_seconds=1.0,
        cleanup_seconds=1.0,
        rpc_bytes=1,
    )
    transaction._state = TransactionState.OPEN
    transaction._phase = BrokerPhase.RUNNING

    with pytest.raises(BrokerSettlementError, match="control SQL requires"):
        transaction.control_execute("UPDATE public.example SET value = 1")

    transaction._phase = BrokerPhase.SETTLED
    transaction._settlement_proof = BrokerSettlementProof(
        broker_id=transaction.broker_id,
        db_backend_pid=123,
        ingress_sealed=True,
        rpc_thread_stopped=True,
        active_requests=0,
        had_inflight_at_seal=False,
        commit_forbidden=False,
    )
    observed: list[tuple[str, str]] = []

    def authored_request(operation: str, *, deadline: float, **values: object):
        assert deadline > 0
        observed.append((operation, str(values["phase"])))
        return {
            "kind": "control_result",
            "columns": [],
            "rows": [],
            "rowcount": 1,
        }

    transaction._authored_request = authored_request  # type: ignore[method-assign]

    result = transaction.control_execute("UPDATE public.example SET value = 1")

    assert type(result) is PlatformResult
    assert result.rowcount == 1
    assert observed == [("control_execute", "settled")]


def test_typed_wire_round_trips_authored_envelopes_without_collision() -> None:
    payload = {
        "$type": "date",
        "value": "authored-not-a-date",
        "$wa": ["uuid", "authored-not-a-uuid"],
        "nested": {
            "$wa": ["date", "also-authored"],
            "actual": date(2026, 8, 4),
        },
        "values": (
            b"bytes",
            Decimal("1.25"),
            datetime(2026, 8, 4, 1, 2, 3),
            time(4, 5, 6),
            UUID("12345678-1234-5678-1234-567812345678"),
        ),
    }

    decoded = _decode_value(_encode_value(payload))

    assert decoded["$wa"] == ["uuid", "authored-not-a-uuid"]
    assert decoded["nested"]["$wa"] == ["date", "also-authored"]
    assert decoded["nested"]["actual"] == date(2026, 8, 4)
    assert decoded["values"] == list(payload["values"])


@pytest.mark.parametrize(
    "function",
    (
        "pg_notify",
        "pg_export_snapshot",
        "pg_logical_emit_message",
        "pg_ls_archive_statusdir",
        "pg_ls_logicalsnapdir",
        "pg_ls_logicalmapdir",
        "pg_ls_replslotdir",
        "pg_ls_summariesdir",
        "pg_file_write",
        "pg_file_rename",
        "pg_file_unlink",
        "pg_backup_start",
        "pg_backup_stop",
        "dblink",
        "dblink_connect",
        "dblink_disconnect",
        "dblink_exec",
        "dblink_get_result",
    ),
)
def test_sql_policy_rejects_cluster_and_server_side_functions(function: str) -> None:
    with pytest.raises(SqlPolicyError):
        SqlPolicy().validate(f"SELECT {function}()")


class _RoleCursor:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.row = row
        self.statement = ""

    def execute(self, statement: str, _parameters: object = None) -> None:
        self.statement = statement

    def fetchone(self) -> tuple[object, ...]:
        return self.row

    def close(self) -> None:
        pass


class _RoleConnection:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.cursor_value = _RoleCursor(row)

    def cursor(self) -> _RoleCursor:
        return self.cursor_value


def _safe_role_row(
    *,
    data_inherit: bool = True,
    safe_owner_membership: bool = True,
    only_owner_membership: bool = True,
    safe_executable_function_surface: bool = True,
) -> tuple[object, ...]:
    return (
        "site_ai_data",
        "webarchiver_owner",
        False,
        False,
        False,
        False,
        False,
        False,
        True,
        data_inherit,
        False,
        False,
        False,
        False,
        False,
        safe_owner_membership,
        only_owner_membership,
        safe_executable_function_surface,
    )


def test_data_login_and_common_owner_role_are_strictly_verified() -> None:
    safe = _RoleConnection(_safe_role_row())
    _verify_data_role(safe, owner_role="webarchiver_owner")
    statement = " ".join(safe.cursor_value.statement.split())
    assert "current_user" in statement
    assert "session_user" in statement
    assert "login.rolinherit" in statement
    assert "pg_catalog.pg_auth_members" in statement
    assert "membership.roleid = owner.oid" in statement
    assert "membership.admin_option IS FALSE" in statement
    assert "membership.inherit_option IS TRUE" in statement
    assert "membership.set_option IS TRUE" in statement
    assert "function_proc.prosecdef IS FALSE" in statement
    assert "pg_catalog.has_function_privilege" in statement
    assert (
        "extension_membership.classid = "
        "'pg_catalog.pg_proc'::pg_catalog.regclass"
    ) in statement
    assert (
        "extension_membership.refclassid = "
        "'pg_catalog.pg_extension'::pg_catalog.regclass"
    ) in statement
    assert "extension_membership.deptype = 'e'" in statement
    assert "installed_extension.extname = 'plpgsql'" in statement
    assert "'pg_catalog', 'information_schema'" in statement
    assert "function_namespace.nspname = 'public'" in statement
    assert "function_proc.proname = 'webarchiver_project_second'" in statement


@pytest.mark.parametrize(
    "role_row",
    (
        _safe_role_row(data_inherit=False),
        _safe_role_row(safe_owner_membership=False),
        _safe_role_row(only_owner_membership=False),
        _safe_role_row(safe_executable_function_surface=False),
    ),
    ids=(
        "login-noinherit",
        "owner-membership-options-or-count",
        "additional-membership",
        "unsafe-executable-function",
    ),
)
def test_data_role_verification_rejects_each_catalog_proof_failure(
    role_row: tuple[object, ...],
) -> None:
    with pytest.raises(DatabaseBrokerError, match="forbidden privileges"):
        _verify_data_role(
            _RoleConnection(role_row),
            owner_role="webarchiver_owner",
        )


def test_frame_receiver_rejects_exhausted_budget_before_reading_payload() -> None:
    sender, receiver = socket.socketpair()
    budget = _RpcBudget(8)
    budget.consume(7)
    try:
        sender.sendall((2).to_bytes(8, "big"))
        with pytest.raises(BrokerLimitExceeded):
            _recv_frame(receiver, budget)
    finally:
        sender.close()
        receiver.close()


class _UnlimitedRemoteBudget:
    @staticmethod
    def consume(_size: int) -> None:
        pass


@pytest.mark.parametrize(
    "fragment",
    (
        _FRAME_HEADER.pack(5)[:4],
        _FRAME_HEADER.pack(5) + b"{",
    ),
    ids=("partial-header", "partial-body"),
)
def test_partial_package_frame_makes_urgent_seal_unclean(fragment: bytes) -> None:
    control_parent, control_worker = socket.socketpair()
    urgent_parent, urgent_worker = socket.socketpair()
    budget_parent, budget_worker = socket.socketpair()
    package_parent, package_worker = socket.socketpair()
    worker = _Worker(
        control_worker,
        urgent_worker,
        budget_worker,
        {
            "parent_token": "parent",
            "package_token": "package",
            "broker_id": "broker",
            "application_name": "application",
            "rpc_bytes": 10_000,
            "wall_seconds": 10.0,
            "cleanup_seconds": 1.0,
        },
    )
    worker.reader = _PackageFrameReader(_UnlimitedRemoteBudget())  # type: ignore[arg-type]
    worker.client = package_worker
    worker.endpoint_opened = True
    transport = _RpcBudget(100_000)
    try:
        package_parent.sendall(fragment)
        assert worker.reader.receive(package_worker) == []
        assert worker.reader.pending is True
        _send_frame(
            urgent_parent,
            {"op": "seal", "id": 1, "token": "parent"},
            transport,
        )

        assert worker._handle_urgent() is True
        response = _recv_frame(urgent_parent, transport)

        assert isinstance(response, dict)
        assert response["clean"] is False
        assert response["had_inflight_at_seal"] is True
        assert response["commit_forbidden"] is True
        assert worker.reader.pending is False
    finally:
        worker.close()
        for channel in (control_parent, urgent_parent, budget_parent, package_parent):
            channel.close()


def test_partial_frame_eof_is_sticky_and_cannot_leak_into_next_client() -> None:
    worker = object.__new__(_Worker)
    worker.reader = _PackageFrameReader(_UnlimitedRemoteBudget())  # type: ignore[arg-type]
    worker.had_inflight_at_seal = False
    worker.commit_forbidden = False
    worker.package_authenticated = True
    first_parent, first_worker = socket.socketpair()
    worker.client = first_worker
    try:
        first_parent.sendall(_FRAME_HEADER.pack(5) + b"{")
        assert worker.reader.receive(first_worker) == []
        first_parent.close()
        with pytest.raises(EOFError):
            worker.reader.receive(first_worker)

        worker._close_client()

        assert worker.had_inflight_at_seal is True
        assert worker.commit_forbidden is True
        assert worker.reader.pending is False

        second_parent, second_worker = socket.socketpair()
        worker.client = second_worker
        try:
            second_parent.sendall(_FRAME_HEADER.pack(2) + b"{}")
            assert worker.reader.receive(second_worker) == [{}]
        finally:
            second_parent.close()
            second_worker.close()
    finally:
        if first_parent.fileno() != -1:
            first_parent.close()
        if first_worker.fileno() != -1:
            first_worker.close()


@pytest.mark.parametrize(
    "frames,match",
    (
        (
            ({"ok": True, "kind": "start", "columns": [1], "rowcount": 1},),
            "invalid columns",
        ),
        (
            (
                {"ok": True, "kind": "start", "columns": ["value"], "rowcount": 1},
                {"ok": True, "kind": "rows", "rows": _encode_value([(1, 2)])},
            ),
            "malformed row",
        ),
    ),
)
def test_database_client_rejects_malformed_detached_results(
    tmp_path: Path,
    frames: tuple[object, ...],
    match: str,
) -> None:
    path = tmp_path / "db.sock"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(os.fspath(path))
    listener.listen(1)
    endpoint = BrokerEndpoint("broker", path, "token")

    def serve() -> None:
        channel, _address = listener.accept()
        budget = _RpcBudget(100_000)
        try:
            assert _recv_frame(channel, budget) == {"op": "hello", "token": "token"}
            _send_frame(channel, {"ok": True, "broker_id": "broker"}, budget)
            assert isinstance(_recv_frame(channel, budget), dict)
            for frame in frames:
                _send_frame(channel, frame, budget)
        finally:
            channel.close()
            listener.close()

    server = Thread(target=serve)
    server.start()
    client = DatabaseClient(endpoint, rpc_bytes=100_000)
    try:
        with pytest.raises(DatabaseBrokerError, match=match):
            client.execute("SELECT 1")
    finally:
        client.close()
        server.join(1.0)
    assert not server.is_alive()


@pytest.mark.parametrize(
    ("method", "expected"),
    (
        ("execute", DatabaseResult(("value",), ((7,),), 1)),
        ("scalar", 7),
        ("scalars", [7]),
    ),
)
@pytest.mark.parametrize("sql_keyword", ("sql", "statement"))
def test_database_client_accepts_disclosed_sql_keyword_and_legacy_alias(
    tmp_path: Path,
    method: str,
    expected: object,
    sql_keyword: str,
) -> None:
    path = tmp_path / "db-keyword.sock"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(os.fspath(path))
    listener.listen(1)
    endpoint = BrokerEndpoint("broker", path, "token")
    observed: list[object] = []

    def serve() -> None:
        channel, _address = listener.accept()
        budget = _RpcBudget(100_000)
        try:
            assert _recv_frame(channel, budget) == {"op": "hello", "token": "token"}
            _send_frame(channel, {"ok": True, "broker_id": "broker"}, budget)
            observed.append(_recv_frame(channel, budget))
            _send_frame(
                channel,
                {"ok": True, "kind": "start", "columns": ["value"], "rowcount": 1},
                budget,
            )
            _send_frame(
                channel,
                {"ok": True, "kind": "rows", "rows": _encode_value([(7,)])},
                budget,
            )
            _send_frame(channel, {"ok": True, "kind": "end"}, budget)
        finally:
            channel.close()
            listener.close()

    server = Thread(target=serve)
    server.start()
    client = DatabaseClient(endpoint, rpc_bytes=100_000)
    try:
        result = getattr(client, method)(
            **{sql_keyword: "SELECT %(value)s", "parameters": {"value": 7}}
        )
        assert result == expected
    finally:
        client.close()
        server.join(1.0)
    assert observed == [
        {
            "op": "execute",
            "sql": "SELECT %(value)s",
            "params": _encode_value({"value": 7}),
        }
    ]


def test_database_client_requires_sql_argument() -> None:
    client = object.__new__(DatabaseClient)

    with pytest.raises(TypeError, match="required"):
        client.execute()


class _StartupControlCursor:
    def __init__(self) -> None:
        self.row: tuple[object, ...] | None = None
        self.rows: list[tuple[object, ...]] = []

    def execute(self, statement: str, _parameters: object = None) -> None:
        if "r.rolsuper OR" in statement:
            self.row = (True,)
        elif "count(*)" in statement:
            self.row = (0,)
        else:
            self.row = None
            self.rows = []

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    def close(self) -> None:
        pass


class _StartupControlConnection:
    autocommit = False

    def cursor(self) -> _StartupControlCursor:
        return _StartupControlCursor()

    def close(self) -> None:
        pass


class _RecordingLease:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.pid: int | None = None

    def attach(self, pid: int) -> None:
        self.pid = pid
        self.events.append("attach")

    def kill(self) -> None:
        if self.pid is not None:
            try:
                os.kill(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def wait_empty(self, *, deadline: float) -> None:
        self.events.append("wait_empty")

    def close(self) -> None:
        self.events.append("close")


def test_worker_is_attached_before_connection_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    controller = object.__new__(CgroupBrokerProcessResourceController)

    def create(
        _self: object,
        _broker_id: str,
        *,
        memory_bytes: int,
        pids: int,
    ) -> _RecordingLease:
        assert memory_bytes == 4096
        assert pids == 1
        events.append("create")
        return _RecordingLease(events)

    monkeypatch.setattr(CgroupBrokerProcessResourceController, "create", create)
    transaction = BrokeredTransaction(
        PsycopgConnectionSpec(
            "postgresql://127.0.0.1:1/unreachable",
            owner_role="webarchiver_owner",
            kwargs={"connect_timeout": 1},
        ),
        data_transaction_fence=DataTransactionFence.project(),
        backend_control_connect=_StartupControlConnection,
        resource_controller=controller,
        memory_bytes=4096,
        pids=1,
        wall_seconds=2.0,
        cleanup_seconds=2.0,
        rpc_bytes=4096,
    )

    with pytest.raises(DatabaseBrokerError):
        transaction.__enter__()

    assert transaction.startup_events == (
        "process_started",
        "resource_attached",
        "bootstrap_sent",
    )
    assert events == ["create", "attach", "wait_empty", "close"]
    assert transaction.maintenance_required is True
    assert isinstance(transaction.maintenance_cause, BackendTerminationUnknown)


def test_attach_failure_never_sends_connection_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    controller = object.__new__(CgroupBrokerProcessResourceController)

    class Lease(_RecordingLease):
        def attach(self, pid: int) -> None:
            self.pid = pid
            events.append("attach_failed")
            raise OSError("injected attach failure")

    monkeypatch.setattr(
        CgroupBrokerProcessResourceController,
        "create",
        lambda *_args, **_kwargs: Lease(events),
    )
    transaction = BrokeredTransaction(
        PsycopgConnectionSpec(
            "postgresql://credential-must-not-be-sent",
            owner_role="webarchiver_owner",
        ),
        data_transaction_fence=DataTransactionFence.project(),
        backend_control_connect=lambda: pytest.fail(
            "backend control is unnecessary before bootstrap"
        ),
        resource_controller=controller,
        memory_bytes=4096,
        pids=1,
        wall_seconds=2.0,
        cleanup_seconds=2.0,
        rpc_bytes=4096,
    )

    with pytest.raises(OSError, match="attach"):
        transaction.__enter__()

    assert transaction.startup_events == ("process_started",)
    assert events == ["attach_failed", "wait_empty", "close"]
    assert transaction.maintenance_required is False


def test_ambiguous_bootstrap_send_without_backend_identity_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    control_calls = 0
    controller = object.__new__(CgroupBrokerProcessResourceController)
    monkeypatch.setattr(
        CgroupBrokerProcessResourceController,
        "create",
        lambda *_args, **_kwargs: _RecordingLease(events),
    )

    def control_connect() -> _StartupControlConnection:
        nonlocal control_calls
        control_calls += 1
        return _StartupControlConnection()

    transaction = BrokeredTransaction(
        PsycopgConnectionSpec(
            "postgresql://credential-send-is-ambiguous",
            owner_role="webarchiver_owner",
        ),
        data_transaction_fence=DataTransactionFence.project(),
        backend_control_connect=control_connect,
        resource_controller=controller,
        memory_bytes=4096,
        pids=1,
        wall_seconds=2.0,
        cleanup_seconds=2.0,
        rpc_bytes=4096,
    )
    monkeypatch.setattr(
        transaction,
        "_send_bootstrap",
        lambda: (_ for _ in ()).throw(OSError("injected send failure")),
    )

    with pytest.raises(BackendTerminationUnknown, match="identity was never"):
        transaction.__enter__()

    assert transaction.startup_events == (
        "process_started",
        "resource_attached",
    )
    assert control_calls == 1
    assert transaction.backend_end_proof is None
    assert transaction.maintenance_required is True


def test_spawn_target_has_no_credential_bearing_argument() -> None:
    assert tuple(inspect.signature(run_broker_worker).parameters) == (
        "control",
        "urgent",
        "budget_channel",
        "expected_parent_pid",
    )


class _TerminalProcess:
    pid = 123

    def __init__(self, *, exitcode: int = 0) -> None:
        self.exitcode = exitcode
        self.kill_calls = 0

    def join(self, _timeout: float) -> None:
        pass

    def is_alive(self) -> bool:
        return False

    def kill(self) -> None:
        self.kill_calls += 1


class _TerminalLease:
    def __init__(self) -> None:
        self.kill_calls = 0
        self.wait_calls = 0
        self.close_calls = 0

    def attach(self, _pid: int) -> None:
        pass

    def kill(self) -> None:
        self.kill_calls += 1

    def wait_empty(self, *, deadline: float) -> None:
        assert deadline > 0
        self.wait_calls += 1

    def close(self) -> None:
        self.close_calls += 1


def _terminal_transaction(
    *,
    maintenance_callback: object = None,
    process_exitcode: int = 0,
    backend_absent: bool = True,
) -> tuple[BrokeredTransaction, socket.socket, _TerminalLease]:
    controller = object.__new__(CgroupBrokerProcessResourceController)
    transaction = BrokeredTransaction(
        PsycopgConnectionSpec(
            "postgresql:///unused",
            owner_role="webarchiver_owner",
        ),
        data_transaction_fence=DataTransactionFence.project(),
        backend_control_connect=lambda: object(),
        resource_controller=controller,
        memory_bytes=1,
        pids=1,
        wall_seconds=1.0,
        cleanup_seconds=1.0,
        rpc_bytes=1,
        maintenance_callback=maintenance_callback,  # type: ignore[arg-type]
    )
    parent, worker = socket.socketpair()
    transaction._control = parent
    transaction._state = TransactionState.OPEN
    transaction._phase = BrokerPhase.SETTLED
    transaction._settlement_proof = BrokerSettlementProof(
        broker_id=transaction.broker_id,
        db_backend_pid=123,
        ingress_sealed=True,
        rpc_thread_stopped=True,
        active_requests=0,
        had_inflight_at_seal=False,
        commit_forbidden=False,
    )
    transaction._process = _TerminalProcess(  # type: ignore[assignment]
        exitcode=process_exitcode
    )
    lease = _TerminalLease()
    transaction._lease = lease
    if backend_absent:
        transaction._backend_end_proof = BackendEndProof(
            backend_pid=456,
            terminate_requested=False,
            backend_absent=True,
        )
    return transaction, worker, lease


def _terminal_server(
    channel: socket.socket,
    response: str,
    operations: list[str],
) -> Thread:
    def serve() -> None:
        budget = _RpcBudget(100_000)
        try:
            request = _recv_frame(channel, budget)
            assert isinstance(request, dict)
            operations.append(str(request.get("op")))
            if response == "eof":
                return
            if response == "invalid_json":
                channel.sendall((1).to_bytes(8, "big") + b"{")
                return
            frame: dict[str, object] = {
                "ok": True,
                "kind": response,
                "id": request["id"],
                "token": request["token"],
            }
            if response == "wrong_token":
                frame["kind"] = "committed"
                frame["token"] = "wrong"
            elif response == "remote_error":
                frame["ok"] = False
                frame["kind"] = "error"
                frame["message"] = "generic failure"
            _send_frame(channel, frame, budget)
        finally:
            channel.close()

    thread = Thread(target=serve)
    thread.start()
    return thread


@pytest.mark.parametrize(
    "response",
    ("eof", "invalid_json", "wrong_token", "remote_error", "wrong_kind"),
)
def test_commit_without_exact_ack_is_always_indeterminate_and_never_rolls_back(
    response: str,
) -> None:
    transaction, worker, lease = _terminal_transaction()
    operations: list[str] = []
    server = _terminal_server(worker, response, operations)

    with pytest.raises(CommitOutcomeUnknown):
        transaction.commit()

    server.join(1.0)
    assert operations == ["commit"]
    assert transaction.state is TransactionState.INDETERMINATE
    assert transaction.maintenance_required is False
    assert lease.kill_calls == 1
    assert not server.is_alive()


def test_terminal_ack_does_not_consume_the_authored_rpc_budget() -> None:
    transaction, worker, _lease = _terminal_transaction()
    transaction.rpc_budget.consume(1)
    operations: list[str] = []
    server = _terminal_server(worker, "committed", operations)

    transaction.commit()

    server.join(1.0)
    assert operations == ["commit"]
    assert transaction.state is TransactionState.COMMITTED


def test_exact_commit_ack_with_reclaimed_nonzero_worker_is_not_boundary_unknown() -> (
    None
):
    transaction, worker, _lease = _terminal_transaction(process_exitcode=-9)
    operations: list[str] = []
    server = _terminal_server(worker, "committed", operations)

    transaction.commit()

    server.join(1.0)
    assert operations == ["commit"]
    assert transaction.state is TransactionState.COMMITTED
    assert transaction.maintenance_required is False
    assert transaction.cleanup_debt


def test_noncommittable_broker_is_settled_and_rolls_back_without_commit() -> None:
    transaction, worker, _lease = _terminal_transaction()
    transaction._settlement_proof = BrokerSettlementProof(
        broker_id=transaction.broker_id,
        db_backend_pid=123,
        ingress_sealed=True,
        rpc_thread_stopped=True,
        active_requests=0,
        had_inflight_at_seal=False,
        commit_forbidden=True,
    )
    transaction._commit_forbidden = True

    proof = transaction.assert_settled()
    assert proof.settled is True
    assert proof.committable is False
    with pytest.raises(TransactionNotCommittable):
        transaction.commit()

    operations: list[str] = []
    server = _terminal_server(worker, "rolled_back", operations)
    transaction.rollback()
    server.join(1.0)

    assert operations == ["rollback"]
    assert transaction.state is TransactionState.ROLLED_BACK
    assert transaction.maintenance_required is False


def test_exact_commit_ack_reports_committed_boundary_unknown_without_rollback() -> None:
    poisoned: list[BaseException] = []
    transaction, worker, _lease = _terminal_transaction(
        maintenance_callback=poisoned.append,
        backend_absent=False,
    )

    def unavailable_control() -> object:
        raise OSError("control unavailable")

    transaction._backend_control_connect = unavailable_control
    operations: list[str] = []
    server = _terminal_server(worker, "committed", operations)

    with pytest.raises(CommittedBoundaryUnknown):
        transaction.commit()

    server.join(1.0)
    assert operations == ["commit"]
    assert transaction.state is TransactionState.COMMITTED
    assert transaction.maintenance_required is True
    assert len(poisoned) == 1


def test_failing_maintenance_callback_cannot_hide_committed_boundary_unknown() -> None:
    def failing_callback(_failure: BaseException) -> None:
        raise RuntimeError("gate assertion failed")

    transaction, worker, _lease = _terminal_transaction(
        maintenance_callback=failing_callback,
        backend_absent=False,
    )
    transaction._backend_control_connect = lambda: (_ for _ in ()).throw(
        OSError("control unavailable")
    )
    server = _terminal_server(worker, "committed", [])

    with pytest.raises(CommittedBoundaryUnknown):
        transaction.commit()

    server.join(1.0)
    assert transaction.state is TransactionState.COMMITTED
    assert transaction.maintenance_required is True
    assert transaction.maintenance_cause is not None


def test_rollback_reply_loss_is_known_rollback_only_after_backend_absence() -> None:
    transaction, worker, _lease = _terminal_transaction()
    server = _terminal_server(worker, "eof", [])

    transaction.rollback()

    server.join(1.0)
    assert transaction.state is TransactionState.ROLLED_BACK
    assert transaction.maintenance_required is False


def test_rollback_reply_and_backend_absence_unknown_remain_indeterminate() -> None:
    transaction, worker, _lease = _terminal_transaction(backend_absent=False)
    transaction._backend_control_connect = lambda: (_ for _ in ()).throw(
        OSError("control unavailable")
    )
    server = _terminal_server(worker, "eof", [])

    with pytest.raises(RollbackOutcomeUnknown):
        transaction.rollback()

    server.join(1.0)
    assert transaction.state is TransactionState.INDETERMINATE
    assert transaction.maintenance_required is True


def test_known_worker_crash_and_backend_absence_do_not_poison_global_execution() -> (
    None
):
    transaction, worker, _lease = _terminal_transaction(process_exitcode=-9)
    server = _terminal_server(worker, "eof", [])

    with pytest.raises(CommitOutcomeUnknown):
        transaction.commit()

    server.join(1.0)
    assert transaction.state is TransactionState.INDETERMINATE
    assert transaction.maintenance_required is False


@pytest.mark.parametrize("failure_at", (1, 2, 3))
def test_socket_setup_failure_closes_every_created_descriptor(
    monkeypatch: pytest.MonkeyPatch,
    failure_at: int,
) -> None:
    controller = object.__new__(CgroupBrokerProcessResourceController)
    transaction = BrokeredTransaction(
        PsycopgConnectionSpec(
            "postgresql:///unused",
            owner_role="webarchiver_owner",
        ),
        data_transaction_fence=DataTransactionFence.project(),
        backend_control_connect=lambda: object(),
        resource_controller=controller,
        memory_bytes=1,
        pids=1,
        wall_seconds=1.0,
        cleanup_seconds=1.0,
        rpc_bytes=1,
    )
    real_socketpair = socket.socketpair
    calls = 0

    def failing_socketpair(
        *args: object, **kwargs: object
    ) -> tuple[socket.socket, socket.socket]:
        nonlocal calls
        calls += 1
        if calls == failure_at:
            raise OSError("injected socketpair failure")
        return real_socketpair(*args, **kwargs)

    before = len(tuple(Path("/proc/self/fd").iterdir()))
    monkeypatch.setattr(socket, "socketpair", failing_socketpair)
    with pytest.raises(OSError, match="socketpair"):
        transaction.__enter__()
    after = len(tuple(Path("/proc/self/fd").iterdir()))

    assert after == before
    assert transaction.state is TransactionState.CLOSED
    assert transaction.maintenance_required is False
