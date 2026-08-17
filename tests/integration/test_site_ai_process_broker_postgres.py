"""Real PostgreSQL checks for the process-owned Site-AI transaction boundary.

These tests intentionally replace only the cgroup lease.  The broker still runs
as a spawned process and owns the sole physical data connection and root
transaction.  Set ``WEBARCHIVER_TEST_POSTGRES_URL`` to an administrative
PostgreSQL connection string to run them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
import json
import os
from pathlib import Path
import secrets
import select
import signal
import socket
import time
from typing import Any
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.site_ai.db_broker import (
    BackendTerminationUnknown,
    CommitOutcomeUnknown,
    DatabaseClient,
    TransactionState,
    _FRAME_HEADER,
    _frame_bytes,
)
from webarchiver.site_ai.db_broker_resources import (
    BrokerProcessResourceLease,
    BrokerResourceError,
    CgroupBrokerProcessResourceController,
)
from webarchiver.site_ai.db_broker_transaction import (
    BrokeredTransaction,
    PsycopgConnectionSpec,
)

pytestmark = pytest.mark.integration

_RPC_BYTES = 1024 * 1024
_MEMORY_BYTES = 128 * 1024 * 1024


class _NoCgroupLease:
    """Test-only direct-child lease with pidfd-based exit proof on Linux."""

    def __init__(self) -> None:
        self._pid: int | None = None
        self._pidfd: int | None = None
        self.closed = False

    def attach(self, pid: int) -> None:
        if self._pid is not None or pid <= 0:
            raise BrokerResourceError("invalid no-cgroup broker attach")
        self._pid = pid
        pidfd_open = getattr(os, "pidfd_open", None)
        if pidfd_open is not None:
            self._pidfd = pidfd_open(pid)

    def kill(self) -> None:
        if self._pid is None:
            return
        try:
            pidfd_send_signal = getattr(signal, "pidfd_send_signal", None)
            if self._pidfd is not None and pidfd_send_signal is not None:
                pidfd_send_signal(self._pidfd, signal.SIGKILL)
            else:
                os.kill(self._pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def wait_empty(self, *, deadline: float) -> None:
        if self._pid is None:
            return
        if self._pidfd is not None:
            remaining = max(0.0, deadline - time.monotonic())
            if select.select((self._pidfd,), (), (), remaining)[0]:
                return
            raise BrokerResourceError("no-cgroup broker process remained alive")
        while True:
            try:
                os.kill(self._pid, 0)
            except ProcessLookupError:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BrokerResourceError("no-cgroup broker process remained alive")
            time.sleep(min(0.01, remaining))

    def close(self) -> None:
        if self.closed:
            return
        if self._pidfd is not None:
            os.close(self._pidfd)
            self._pidfd = None
        self.closed = True


class _NoCgroupController(CgroupBrokerProcessResourceController):
    """Deliberate integration-only escape hatch from delegated cgroup setup."""

    def __init__(self) -> None:
        self.leases: list[_NoCgroupLease] = []

    def create(
        self,
        broker_id: str,
        *,
        memory_bytes: int,
        pids: int,
    ) -> BrokerProcessResourceLease:
        if not broker_id or memory_bytes <= 0 or pids <= 0:
            raise BrokerResourceError("invalid no-cgroup broker request")
        lease = _NoCgroupLease()
        self.leases.append(lease)
        return lease


@dataclass(frozen=True, slots=True)
class _PostgresBroker:
    admin_url: str
    role: str
    owner_role: str
    schema: str
    data_spec: PsycopgConnectionSpec
    controller: _NoCgroupController

    def control_connect(self) -> psycopg.Connection[Any]:
        return psycopg.connect(self.admin_url)

    def transaction(
        self,
        *,
        cleanup_seconds: float = 10.0,
        maintenance_callback: Callable[[BaseException], None] | None = None,
        data_transaction_fence: DataTransactionFence | None = None,
    ) -> BrokeredTransaction:
        return BrokeredTransaction(
            self.data_spec,
            data_transaction_fence=(
                DataTransactionFence.project()
                if data_transaction_fence is None
                else data_transaction_fence
            ),
            backend_control_connect=self.control_connect,
            resource_controller=self.controller,
            memory_bytes=_MEMORY_BYTES,
            pids=1,
            wall_seconds=10.0,
            cleanup_seconds=cleanup_seconds,
            rpc_bytes=_RPC_BYTES,
            maintenance_callback=maintenance_callback,
        )

    @property
    def effects_table(self) -> str:
        return _qualified(self.schema, "package_effects")

    @property
    def control_table(self) -> str:
        return _qualified(self.schema, "control_state")


@pytest.fixture(scope="module")
def postgres_broker() -> Iterator[_PostgresBroker]:
    admin_url = os.environ.get("WEBARCHIVER_TEST_POSTGRES_URL", "").strip()
    if not admin_url:
        pytest.skip("set WEBARCHIVER_TEST_POSTGRES_URL for PostgreSQL integration")

    suffix = uuid4().hex[:20]
    role = f"wa_broker_role_{suffix}"
    owner_role = f"wa_broker_owner_{suffix}"
    schema = f"wa_broker_schema_{suffix}"
    password = secrets.token_urlsafe(32)
    controller = _NoCgroupController()
    admin = psycopg.connect(admin_url, autocommit=True)
    role_created = False
    owner_created = False
    try:
        with admin.cursor() as cursor:
            cursor.execute(
                sql.SQL(
                    "CREATE ROLE {} NOLOGIN NOINHERIT NOSUPERUSER "
                    "NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(owner_role))
            )
            owner_created = True
            cursor.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN PASSWORD {} INHERIT NOSUPERUSER "
                    "NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(role), sql.Literal(password))
            )
            role_created = True
            cursor.execute(
                sql.SQL(
                    "GRANT {} TO {} "
                    "WITH ADMIN FALSE, INHERIT TRUE, SET TRUE"
                ).format(
                    sql.Identifier(owner_role),
                    sql.Identifier(role),
                )
            )
            cursor.execute(
                "SELECT login.rolinherit, membership.admin_option, "
                "membership.inherit_option, membership.set_option "
                "FROM pg_roles AS login "
                "JOIN pg_auth_members AS membership "
                "  ON membership.member = login.oid "
                "JOIN pg_roles AS owner ON owner.oid = membership.roleid "
                "WHERE login.rolname = %s AND owner.rolname = %s",
                (role, owner_role),
            )
            assert cursor.fetchall() == [(True, False, True, True)]
            cursor.execute(
                sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                    sql.Identifier(schema),
                    sql.Identifier(owner_role),
                )
            )
            cursor.execute(
                "SELECT pg_get_userbyid(datdba) <> %s "
                "FROM pg_database WHERE datname = current_database()",
                (owner_role,),
            )
            assert cursor.fetchone() == (True,), "data role must not own the database"
            cursor.execute(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_proc p WHERE p.prosecdef "
                "AND has_function_privilege(%s, p.oid, 'EXECUTE'))",
                (owner_role,),
            )
            if cursor.fetchone() == (True,):
                pytest.skip(
                    "test database grants the fresh data role a "
                    "SECURITY DEFINER function"
                )
            cursor.execute(
                sql.SQL(
                    "CREATE TABLE {}.package_effects ("
                    "execution_id text PRIMARY KEY, payload text NOT NULL)"
                ).format(sql.Identifier(schema))
            )
            cursor.execute(
                sql.SQL("ALTER TABLE {}.package_effects OWNER TO {}").format(
                    sql.Identifier(schema), sql.Identifier(owner_role)
                )
            )
            cursor.execute(
                sql.SQL(
                    "CREATE TABLE {}.control_state ("
                    "execution_id text PRIMARY KEY, revision integer NOT NULL)"
                ).format(sql.Identifier(schema))
            )
            cursor.execute(
                sql.SQL("ALTER TABLE {}.control_state OWNER TO {}").format(
                    sql.Identifier(schema), sql.Identifier(owner_role)
                )
            )

        yield _PostgresBroker(
            admin_url=admin_url,
            role=role,
            owner_role=owner_role,
            schema=schema,
            data_spec=PsycopgConnectionSpec(
                make_conninfo(
                    admin_url,
                    user=role,
                    password=password,
                    options=f"-c search_path={schema},public",
                ),
                owner_role=owner_role,
            ),
            controller=controller,
        )
    finally:
        try:
            if role_created or owner_created:
                with admin.cursor() as cursor:
                    if role_created:
                        cursor.execute(
                            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                            "WHERE usename = %s AND pid <> pg_backend_pid()",
                            (role,),
                        )
                    cursor.execute(
                        sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                            sql.Identifier(schema)
                        )
                    )
                    if role_created:
                        cursor.execute(
                            sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role))
                        )
                    if owner_created:
                        cursor.execute(
                            sql.SQL("DROP OWNED BY {}").format(
                                sql.Identifier(owner_role)
                            )
                        )
                    if role_created:
                        cursor.execute(
                            sql.SQL("DROP ROLE IF EXISTS {}").format(
                                sql.Identifier(role)
                            )
                        )
                    if owner_created:
                        cursor.execute(
                            sql.SQL("DROP ROLE IF EXISTS {}").format(
                                sql.Identifier(owner_role)
                            )
                        )
        finally:
            admin.close()


def test_executable_security_invoker_wrapper_fails_role_verification(
    postgres_broker: _PostgresBroker,
) -> None:
    function_name = f"unsafe_wrapper_{uuid4().hex}"
    created = False
    created_oid: int | None = None
    transaction = postgres_broker.transaction()
    admin = psycopg.connect(postgres_broker.admin_url, autocommit=True)
    try:
        with admin.cursor() as cursor:
            cursor.execute(
                sql.SQL(
                    "CREATE FUNCTION {}.{}() RETURNS void "
                    "LANGUAGE sql SECURITY INVOKER SET search_path = '' "
                    "AS 'SELECT pg_catalog.pg_notify("
                    "''webarchiver_broker_canary'', ''blocked'')'"
                ).format(
                    sql.Identifier(postgres_broker.schema),
                    sql.Identifier(function_name),
                )
            )
            created = True
            cursor.execute(
                "SELECT function_proc.oid "
                "FROM pg_proc AS function_proc "
                "JOIN pg_namespace AS function_namespace "
                "  ON function_namespace.oid = function_proc.pronamespace "
                "WHERE function_namespace.nspname = %s "
                "  AND function_proc.proname = %s "
                "  AND function_proc.pronargs = 0",
                (postgres_broker.schema, function_name),
            )
            rows = cursor.fetchall()
            assert len(rows) == 1
            created_oid = rows[0][0]
            assert isinstance(created_oid, int)
            cursor.execute(
                sql.SQL("ALTER FUNCTION {}.{}() OWNER TO {}").format(
                    sql.Identifier(postgres_broker.schema),
                    sql.Identifier(function_name),
                    sql.Identifier(postgres_broker.owner_role),
                )
            )
            cursor.execute(
                sql.SQL("GRANT EXECUTE ON FUNCTION {}.{}() TO PUBLIC").format(
                    sql.Identifier(postgres_broker.schema),
                    sql.Identifier(function_name),
                )
            )
            cursor.execute(
                "SELECT function_proc.prosecdef, "
                "has_function_privilege(%s, function_proc.oid, 'EXECUTE'), "
                "has_function_privilege(%s, function_proc.oid, 'EXECUTE'), "
                "NOT EXISTS ("
                "  SELECT 1 FROM pg_depend AS dependency "
                "  WHERE dependency.classid = 'pg_proc'::regclass "
                "    AND dependency.objid = function_proc.oid "
                "    AND dependency.objsubid = 0 "
                "    AND dependency.refclassid = 'pg_extension'::regclass "
                "    AND dependency.deptype = 'e'"
                ") FROM pg_proc AS function_proc "
                "WHERE function_proc.oid = %s",
                (
                    postgres_broker.role,
                    postgres_broker.owner_role,
                    created_oid,
                ),
            )
            assert cursor.fetchone() == (False, True, True, True)

        with pytest.raises(
            BackendTerminationUnknown,
            match="identity was never durably observed",
        ):
            with transaction:
                pytest.fail("unsafe SECURITY INVOKER wrapper was accepted")

        _assert_application_backend_absent(postgres_broker, transaction)
        assert postgres_broker.controller.leases[-1].closed
    finally:
        try:
            if created:
                with admin.cursor() as cursor:
                    cursor.execute(
                        "SELECT function_proc.oid "
                        "FROM pg_proc AS function_proc "
                        "JOIN pg_namespace AS function_namespace "
                        "  ON function_namespace.oid = function_proc.pronamespace "
                        "WHERE function_namespace.nspname = %s "
                        "  AND function_proc.proname = %s "
                        "  AND function_proc.pronargs = 0",
                        (postgres_broker.schema, function_name),
                    )
                    rows = cursor.fetchall()
                    if rows:
                        assert len(rows) == 1
                        assert created_oid is None or rows[0][0] == created_oid
                        cursor.execute(
                            sql.SQL("DROP FUNCTION {}.{}()").format(
                                sql.Identifier(postgres_broker.schema),
                                sql.Identifier(function_name),
                            )
                        )
                    cursor.execute(
                        "SELECT count(*) FROM pg_proc AS function_proc "
                        "JOIN pg_namespace AS function_namespace "
                        "  ON function_namespace.oid = "
                        "     function_proc.pronamespace "
                        "WHERE function_namespace.nspname = %s "
                        "  AND function_proc.proname = %s "
                        "  AND function_proc.pronargs = 0",
                        (postgres_broker.schema, function_name),
                    )
                    assert cursor.fetchone() == (0,)
        finally:
            admin.close()


def test_prepare_and_trial_share_ddl_and_dml_then_everything_rolls_back(
    postgres_broker: _PostgresBroker,
    tmp_path: Path,
) -> None:
    table = f"validation_{uuid4().hex}"
    relation = _qualified(postgres_broker.schema, table)
    transaction = postgres_broker.transaction()

    with transaction:
        client = DatabaseClient(
            transaction.open_endpoint(tmp_path / "ipc"), rpc_bytes=_RPC_BYTES
        )
        try:
            # prepare
            client.execute(f"CREATE TABLE {relation} (value integer NOT NULL)")
            client.execute(f"INSERT INTO {relation} (value) VALUES (%s)", (7,))
            # trial sees prepare's uncommitted DDL and DML in the same root tx.
            assert client.scalar(f"SELECT value FROM {relation}") == 7
        finally:
            client.close()

        assert _to_regclass(postgres_broker, relation) is None
        assert transaction.seal().committable
        transaction.rollback()

    assert _to_regclass(postgres_broker, relation) is None
    assert transaction.state is TransactionState.ROLLED_BACK
    _assert_backend_absent(postgres_broker, transaction)


def test_package_write_and_settled_control_cas_commit_together(
    postgres_broker: _PostgresBroker,
    tmp_path: Path,
) -> None:
    execution_id = uuid4().hex
    _seed_control(postgres_broker, execution_id, revision=1)
    transaction = postgres_broker.transaction()

    with transaction:
        client = DatabaseClient(
            transaction.open_endpoint(tmp_path / "ipc"), rpc_bytes=_RPC_BYTES
        )
        try:
            client.execute(
                f"INSERT INTO {postgres_broker.effects_table} "
                "(execution_id, payload) VALUES (%s, %s)",
                (execution_id, "package"),
            )
        finally:
            client.close()

        assert transaction.seal().committable
        cas = transaction.control_execute(
            f"UPDATE {postgres_broker.control_table} "
            "SET revision = revision + 1 "
            "WHERE execution_id = %s AND revision = %s RETURNING revision",
            (execution_id, 1),
        )
        assert cas.scalar() == 2
        transaction.commit()

    assert _effect_payload(postgres_broker, execution_id) == "package"
    assert _control_revision(postgres_broker, execution_id) == 2
    assert transaction.state is TransactionState.COMMITTED
    _assert_backend_absent(postgres_broker, transaction)


def test_stale_control_cas_rolls_back_the_package_write(
    postgres_broker: _PostgresBroker,
    tmp_path: Path,
) -> None:
    execution_id = uuid4().hex
    _seed_control(postgres_broker, execution_id, revision=4)
    transaction = postgres_broker.transaction()

    with transaction:
        client = DatabaseClient(
            transaction.open_endpoint(tmp_path / "ipc"), rpc_bytes=_RPC_BYTES
        )
        try:
            client.execute(
                f"INSERT INTO {postgres_broker.effects_table} "
                "(execution_id, payload) VALUES (%s, %s)",
                (execution_id, "must disappear"),
            )
        finally:
            client.close()

        assert transaction.seal().committable
        stale = transaction.control_execute(
            f"UPDATE {postgres_broker.control_table} "
            "SET revision = revision + 1 "
            "WHERE execution_id = %s AND revision = %s RETURNING revision",
            (execution_id, 3),
        )
        assert stale.scalar() is None
        assert stale.rowcount == 0
        transaction.rollback()

    assert _effect_payload(postgres_broker, execution_id) is None
    assert _control_revision(postgres_broker, execution_id) == 4
    _assert_backend_absent(postgres_broker, transaction)


def test_commit_ack_loss_is_indeterminate_and_cannot_rollback_the_commit(
    postgres_broker: _PostgresBroker,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    execution_id = uuid4().hex
    transaction = postgres_broker.transaction()

    with transaction:
        client = DatabaseClient(
            transaction.open_endpoint(tmp_path / "ipc"), rpc_bytes=_RPC_BYTES
        )
        try:
            client.execute(
                f"INSERT INTO {postgres_broker.effects_table} "
                "(execution_id, payload) VALUES (%s, %s)",
                (execution_id, "durable"),
            )
        finally:
            client.close()
        assert transaction.seal().committable

        receive = transaction._receive_control

        def lose_committed_ack(
            *, deadline: float, max_frame_bytes: int | None = None
        ) -> object:
            frame = receive(deadline=deadline, max_frame_bytes=max_frame_bytes)
            if isinstance(frame, dict) and frame.get("kind") == "committed":
                raise ConnectionResetError(
                    "injected loss of the COMMIT acknowledgement"
                )
            return frame

        monkeypatch.setattr(transaction, "_receive_control", lose_committed_ack)
        with pytest.raises(CommitOutcomeUnknown):
            transaction.commit()

    assert transaction.state is TransactionState.INDETERMINATE
    assert _effect_payload(postgres_broker, execution_id) == "durable"
    with pytest.raises(RuntimeError, match="cannot roll back"):
        transaction.rollback()
    _assert_backend_absent(postgres_broker, transaction)


@pytest.mark.parametrize("partial", ("header", "body"))
def test_partial_package_frame_seals_quickly_but_cannot_prove_clean(
    postgres_broker: _PostgresBroker,
    tmp_path: Path,
    partial: str,
) -> None:
    transaction = postgres_broker.transaction(cleanup_seconds=2.0)

    with transaction:
        endpoint = transaction.open_endpoint(tmp_path / "ipc")
        channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        channel.settimeout(2.0)
        try:
            channel.connect(os.fspath(endpoint.socket_path))
            _send_wire_frame(channel, {"op": "hello", "token": endpoint.token})
            hello = _receive_wire_frame(channel)
            assert isinstance(hello, dict) and hello.get("ok") is True

            payload = _frame_bytes({"op": "execute", "sql": "SELECT 1", "params": None})
            header = _FRAME_HEADER.pack(len(payload))
            channel.sendall(header[:3] if partial == "header" else header + payload[:3])
            # Give the worker one scheduling turn to consume the incomplete frame.
            time.sleep(0.05)

            started = time.monotonic()
            proof = transaction.seal()
            elapsed = time.monotonic() - started
        finally:
            channel.close()

        assert elapsed < 1.5
        assert proof.committable is False
        transaction.rollback()

    assert transaction.state is TransactionState.ROLLED_BACK
    assert transaction.maintenance_required is False
    _assert_backend_absent(postgres_broker, transaction)


def test_worker_crash_rolls_back_and_clean_proofs_avoid_maintenance(
    postgres_broker: _PostgresBroker,
    tmp_path: Path,
) -> None:
    execution_id = uuid4().hex
    maintenance_causes: list[BaseException] = []
    transaction = postgres_broker.transaction(
        maintenance_callback=maintenance_causes.append
    )

    with transaction:
        client = DatabaseClient(
            transaction.open_endpoint(tmp_path / "ipc"), rpc_bytes=_RPC_BYTES
        )
        try:
            client.execute(
                f"INSERT INTO {postgres_broker.effects_table} "
                "(execution_id, payload) VALUES (%s, %s)",
                (execution_id, "uncommitted"),
            )
        finally:
            client.close()

        process = transaction._process
        assert process is not None and process.pid is not None
        os.kill(process.pid, signal.SIGKILL)
        transaction.rollback()

    assert transaction.state is TransactionState.ROLLED_BACK
    assert _effect_payload(postgres_broker, execution_id) is None
    assert transaction.maintenance_required is False
    assert maintenance_causes == []
    _assert_backend_absent(postgres_broker, transaction)


def _qualified(schema: str, table: str) -> str:
    for identifier in (schema, table):
        if not identifier or not all(
            char.isalnum() or char == "_" for char in identifier
        ):
            raise ValueError("test SQL identifier is unsafe")
    return f'"{schema}"."{table}"'


def _send_wire_frame(channel: socket.socket, message: object) -> None:
    payload = _frame_bytes(message)
    channel.sendall(_FRAME_HEADER.pack(len(payload)) + payload)


def _receive_wire_frame(channel: socket.socket) -> object:
    header = _receive_exact(channel, _FRAME_HEADER.size)
    (size,) = _FRAME_HEADER.unpack(header)
    return json.loads(_receive_exact(channel, size))


def _receive_exact(channel: socket.socket, size: int) -> bytes:
    payload = bytearray()
    while len(payload) < size:
        chunk = channel.recv(size - len(payload))
        if not chunk:
            raise AssertionError("broker closed the integration fault channel")
        payload.extend(chunk)
    return bytes(payload)


def _seed_control(
    fixture: _PostgresBroker,
    execution_id: str,
    *,
    revision: int,
) -> None:
    with psycopg.connect(fixture.admin_url) as connection:
        connection.execute(
            f"INSERT INTO {fixture.control_table} (execution_id, revision) "
            "VALUES (%s, %s)",
            (execution_id, revision),
        )


def _to_regclass(fixture: _PostgresBroker, relation: str) -> object | None:
    unquoted = relation.replace('"', "")
    with psycopg.connect(fixture.admin_url) as connection:
        return connection.execute("SELECT to_regclass(%s)", (unquoted,)).fetchone()[0]


def _effect_payload(fixture: _PostgresBroker, execution_id: str) -> object | None:
    with psycopg.connect(fixture.admin_url) as connection:
        row = connection.execute(
            f"SELECT payload FROM {fixture.effects_table} WHERE execution_id = %s",
            (execution_id,),
        ).fetchone()
    return None if row is None else row[0]


def _control_revision(fixture: _PostgresBroker, execution_id: str) -> object | None:
    with psycopg.connect(fixture.admin_url) as connection:
        row = connection.execute(
            f"SELECT revision FROM {fixture.control_table} WHERE execution_id = %s",
            (execution_id,),
        ).fetchone()
    return None if row is None else row[0]


def _assert_backend_absent(
    fixture: _PostgresBroker,
    transaction: BrokeredTransaction,
) -> None:
    proof = transaction.backend_end_proof
    identity = transaction.backend_identity
    assert proof is not None and proof.clean
    assert identity is not None
    with psycopg.connect(fixture.admin_url) as connection:
        present = connection.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
            "WHERE pid = %s AND application_name = %s)",
            (identity.backend_pid, identity.application_name),
        ).fetchone()[0]
    assert present is False


def _assert_application_backend_absent(
    fixture: _PostgresBroker,
    transaction: BrokeredTransaction,
) -> None:
    with psycopg.connect(fixture.admin_url) as connection:
        present = connection.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
            "WHERE application_name = %s)",
            (transaction.application_name,),
        ).fetchone()[0]
    assert present is False
