"""Spawn target that exclusively owns one package PostgreSQL transaction.

The worker is deliberately single threaded.  Normal host SQL and package SQL
therefore share one serial lane, while a second tiny control socket lets the
parent seal ingress even when a package statement is blocked in PostgreSQL.
Credentials arrive only after the parent has attached this process to its
resource lease; they are never process arguments or environment variables.
"""

from __future__ import annotations

import ctypes
import json
import logging
import math
import os
from pathlib import Path
import select
import signal
import socket
import struct
import time
from typing import Any

from psycopg import Connection, connect

from webarchiver.db.roles import quoted_database_role
from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.route_packages.postgres_gates import (
    acquire_dbapi_data_transaction_fence,
)
from webarchiver.site_ai.db_broker import (
    BrokerClosed,
    BrokerLimitExceeded,
    DatabaseBrokerError,
    SQL_POLICY_REASON_CODES,
    SqlPolicy,
    SqlPolicyError,
    _FRAME_HEADER,
    _decode_value,
    _encode_value,
    _frame_bytes,
    _recv_exact,
    _recv_frame,
    _require_in_transaction,
    _send_frame,
    _verify_data_role,
)

_PR_SET_PDEATHSIG = 1
_BUDGET_AMOUNT = struct.Struct("!Q")
_LOGGER = logging.getLogger(__name__)
_DATABASE_ERROR_ORIGIN = "ctx.db.execute"
_DATABASE_DIAGNOSTIC_INTEGER_MAX = 2_147_483_647
_DATABASE_ERROR_KINDS = frozenset(
    {
        "CardinalityViolation",
        "CheckViolation",
        "DataError",
        "DatabaseError",
        "DatatypeMismatch",
        "DeadlockDetected",
        "DependentObjectsStillExist",
        "DuplicateColumn",
        "DuplicateObject",
        "DuplicateTable",
        "ForeignKeyViolation",
        "InsufficientPrivilege",
        "IntegrityError",
        "InterfaceError",
        "InternalError",
        "InvalidColumnReference",
        "InvalidDatetimeFormat",
        "InvalidForeignKey",
        "InvalidTextRepresentation",
        "NotNullViolation",
        "NotSupportedError",
        "NumericValueOutOfRange",
        "ObjectInUse",
        "OperationalError",
        "ProgrammingError",
        "QueryCanceled",
        "SerializationFailure",
        "StringDataRightTruncation",
        "SyntaxError",
        "TooManyConnections",
        "UndefinedColumn",
        "UndefinedObject",
        "UndefinedTable",
        "UniqueViolation",
    }
)


def _safe_database_error_kind(exc: BaseException) -> str:
    error_kind = type(exc).__name__
    if error_kind not in _DATABASE_ERROR_KINDS:
        return "DatabaseError"
    return error_kind


def _safe_database_sqlstate(exc: BaseException) -> str:
    try:
        sqlstate = getattr(exc, "sqlstate", None)
    except BaseException:
        return "unknown"
    if (
        not isinstance(sqlstate, str)
        or len(sqlstate) != 5
        or not sqlstate.isascii()
        or not sqlstate.isalnum()
        or sqlstate.upper() != sqlstate
    ):
        return "unknown"
    return sqlstate


def _bounded_database_diagnostic_integer(value: object) -> int | None:
    if type(value) is not int or not 1 <= value <= _DATABASE_DIAGNOSTIC_INTEGER_MAX:
        return None
    return value


def _safe_server_statement_position(exc: BaseException) -> int | None:
    """Extract only PostgreSQL's value-free 1-based query position."""

    try:
        diagnostic = getattr(exc, "diag", None)
        value = getattr(diagnostic, "statement_position", None)
    except BaseException:
        return None
    if type(value) is str:
        if not value.isascii() or not value.isdecimal():
            return None
        try:
            value = int(value, 10)
        except ValueError:
            return None
    return _bounded_database_diagnostic_integer(value)


def _safe_database_error_context(
    exc: BaseException,
    *,
    call_index: int,
) -> dict[str, object]:
    """Return a fixed-schema diagnostic without SQL, parameters, or names."""

    bounded_call_index = _bounded_database_diagnostic_integer(call_index)
    if bounded_call_index is None:
        raise DatabaseBrokerError("ctx.db call index is invalid")
    context: dict[str, object] = {
        "origin": _DATABASE_ERROR_ORIGIN,
        "error_kind": _safe_database_error_kind(exc),
        "sqlstate": _safe_database_sqlstate(exc),
        "call_index": bounded_call_index,
    }
    statement_position = _safe_server_statement_position(exc)
    if statement_position is not None:
        context["server_statement_position"] = statement_position
    return context


def _safe_database_error_message(
    exc: BaseException,
    *,
    prefix: str,
) -> str:
    """Return a value-free database diagnostic suitable for package feedback."""

    error_kind = _safe_database_error_kind(exc)
    sqlstate = _safe_database_sqlstate(exc)
    return f"{prefix}; error_kind={error_kind}; sqlstate={sqlstate}"


class _ControlTransportBudget:
    """Framing guard for trusted fixed-schema parent control messages.

    Authored payloads are charged separately.  Terminal ACKs must remain
    deliverable even after the authored RPC budget is exhausted.
    """

    limit = (1 << 64) - 1
    used = 0

    @property
    def remaining(self) -> int:
        return self.limit

    @staticmethod
    def consume(_size: int) -> None:
        return


class _UrgentControlPending(Exception):
    """Interrupt package response streaming so seal can linearize."""


class _RemoteBudget:
    """Reserve package bytes from the host invocation-wide authority."""

    def __init__(self, channel: socket.socket) -> None:
        self._channel = channel

    def consume(self, size: int) -> None:
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise BrokerLimitExceeded("ctx.db RPC byte count is invalid")
        self._channel.sendall(_BUDGET_AMOUNT.pack(size))
        response = self._channel.recv(1)
        if response != b"\x01":
            raise BrokerLimitExceeded("ctx.db exceeded its rpc_bytes limit")


class _PackageFrameReader:
    """Incremental reader: a partial package frame never blocks seal."""

    def __init__(self, budget: _RemoteBudget) -> None:
        self._budget = budget
        self._buffer = bytearray()
        self._size: int | None = None

    @property
    def pending(self) -> bool:
        """Whether a package started an RPC frame that has not settled."""

        return self._size is not None or bool(self._buffer)

    def reset(self) -> None:
        self._buffer.clear()
        self._size = None

    def receive(self, channel: socket.socket) -> list[object]:
        chunk = channel.recv(64 * 1024)
        if not chunk:
            raise EOFError
        self._buffer.extend(chunk)
        messages: list[object] = []
        while True:
            if self._size is None:
                if len(self._buffer) < _FRAME_HEADER.size:
                    break
                header = bytes(self._buffer[: _FRAME_HEADER.size])
                del self._buffer[: _FRAME_HEADER.size]
                (self._size,) = _FRAME_HEADER.unpack(header)
                self._budget.consume(self._size)
            assert self._size is not None
            if len(self._buffer) < self._size:
                break
            payload = bytes(self._buffer[: self._size])
            del self._buffer[: self._size]
            self._size = None
            try:
                messages.append(json.loads(payload))
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                raise DatabaseBrokerError("ctx.db RPC frame is invalid JSON") from exc
        return messages


class _Worker:
    def __init__(
        self,
        control: socket.socket,
        urgent: socket.socket,
        budget_channel: socket.socket,
        bootstrap: dict[str, object],
    ) -> None:
        self.control = control
        self.urgent = urgent
        self.parent_token = _text(bootstrap.get("parent_token"), "parent token")
        self.package_token = _text(bootstrap.get("package_token"), "package token")
        self.broker_id = _text(bootstrap.get("broker_id"), "broker id")
        self.application_name = _text(
            bootstrap.get("application_name"), "broker application name"
        )
        self.rpc_bytes = _positive_int(bootstrap.get("rpc_bytes"), "rpc_bytes")
        self.wall_seconds = _positive_number(
            bootstrap.get("wall_seconds"), "wall_seconds"
        )
        self.cleanup_seconds = _positive_number(
            bootstrap.get("cleanup_seconds"), "cleanup_seconds"
        )
        self.deadline = time.monotonic() + self.wall_seconds
        self.parent_budget = _ControlTransportBudget()
        self.urgent_budget = _ControlTransportBudget()
        self.package_budget = _RemoteBudget(budget_channel)
        self.budget_channel = budget_channel
        self.policy = SqlPolicy()
        self.connection: Connection[Any] | None = None
        self.backend_pid: int | None = None
        self.backend_start: object | None = None
        self.listener: socket.socket | None = None
        self.client: socket.socket | None = None
        self.reader = _PackageFrameReader(self.package_budget)
        self.package_authenticated = False
        self.endpoint_opened = False
        self.package_request_seen = False
        self.package_call_index = 0
        self.helper_request_seen = False
        self.active_requests = 0
        self.sealed = False
        self.had_inflight_at_seal = False
        self.commit_forbidden = False

    def start(self, bootstrap: dict[str, object]) -> None:
        spec = bootstrap.get("connection")
        if not isinstance(spec, dict) or set(spec) != {
            "conninfo",
            "owner_role",
            "kwargs",
        }:
            raise DatabaseBrokerError("broker connection specification is invalid")
        conninfo = _text(spec.get("conninfo"), "PostgreSQL conninfo")
        try:
            owner_role = quoted_database_role(spec.get("owner_role"))
        except ValueError as exc:
            raise DatabaseBrokerError("broker owner role is invalid") from exc
        supplied_kwargs = spec.get("kwargs")
        if not isinstance(supplied_kwargs, dict) or not all(
            isinstance(key, str) for key in supplied_kwargs
        ):
            raise DatabaseBrokerError("PostgreSQL connection kwargs are invalid")
        try:
            data_transaction_fence = DataTransactionFence.from_wire(
                bootstrap.get("data_transaction_fence")
            )
        except (TypeError, ValueError) as exc:
            raise DatabaseBrokerError(
                "broker data transaction fence is invalid"
            ) from exc
        kwargs = dict(supplied_kwargs)
        kwargs["application_name"] = self.application_name
        kwargs.pop("autocommit", None)
        connection = connect(conninfo, **kwargs)
        if not isinstance(connection, Connection):
            raise DatabaseBrokerError("broker did not obtain a physical connection")
        self.connection = connection
        connection.autocommit = True
        cursor = connection.cursor()
        try:
            cursor.execute(
                "SELECT pid, backend_start, application_name "
                "FROM pg_stat_activity WHERE pid = pg_backend_pid()"
            )
            row = cursor.fetchone()
        finally:
            cursor.close()
        if (
            row is None
            or len(row) != 3
            or isinstance(row[0], bool)
            or not isinstance(row[0], int)
            or row[0] <= 0
            or row[1] is None
            or row[2] != self.application_name
        ):
            raise DatabaseBrokerError("database backend identity is invalid")
        self.backend_pid = row[0]
        self.backend_start = row[1]
        cursor = connection.cursor()
        try:
            # Capture backend_start while current_user is still the login role;
            # PostgreSQL may redact it after SET ROLE for non-pg_monitor roles.
            cursor.execute(f"SET ROLE {owner_role}")
        finally:
            cursor.close()
        _verify_data_role(
            connection,
            owner_role=_text(spec.get("owner_role"), "owner role"),
        )
        connection.autocommit = False
        cursor = connection.cursor()
        try:
            acquire_dbapi_data_transaction_fence(
                connection,
                data_transaction_fence,
            )
            cursor.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (f"{max(1, math.ceil(self.wall_seconds * 1000))}ms",),
            )
        finally:
            cursor.close()
        _require_in_transaction(connection)

    def serve(self) -> None:
        self._reply(
            self.control,
            {
                "ok": True,
                "kind": "ready",
                "broker_id": self.broker_id,
                "application_name": self.application_name,
                "backend_pid": self.backend_pid,
                "backend_start": _encode_value(self.backend_start),
            },
            request_id=0,
        )
        while True:
            readers = [self.urgent, self.control]
            remaining = self.deadline - time.monotonic()
            accepting_work = remaining > 0 and not self.sealed
            if not accepting_work and not self.sealed:
                self.commit_forbidden = True
                self._close_package_ingress()
            if accepting_work and self.listener is not None:
                readers.append(self.listener)
            if accepting_work and self.client is not None:
                readers.append(self.client)
            ready, _, _ = select.select(
                readers,
                (),
                (),
                remaining if accepting_work else None,
            )
            if not ready:
                self.commit_forbidden = True
                self._close_package_ingress()
                continue
            if self.urgent in ready:
                if not self._handle_urgent():
                    return
                continue
            if self.control in ready:
                if not self._handle_control():
                    return
                continue
            if self.listener is not None and self.listener in ready:
                self._accept_package()
                continue
            if self.client is not None and self.client in ready:
                try:
                    messages = self.reader.receive(self.client)
                except EOFError:
                    self._close_client()
                    continue
                for index, message in enumerate(messages):
                    if self._urgent_pending():
                        if index < len(messages):
                            self._mark_inflight_at_seal()
                        break
                    self._handle_package(message)
                    if self._urgent_pending() and index + 1 < len(messages):
                        self._mark_inflight_at_seal()
                        break

    def _handle_urgent(self) -> bool:
        message = _recv_frame(self.urgent, self.urgent_budget, allow_eof=True)
        if message is None:
            return False
        request_id = _request_id(message)
        self._authenticate_parent(message)
        if message.get("op") != "seal":
            raise DatabaseBrokerError("unknown urgent broker operation")
        if self.active_requests or self.reader.pending:
            self._mark_inflight_at_seal()
        self.sealed = True
        self._close_package_ingress()
        clean = self._clean_for_commit()
        self._reply(
            self.urgent,
            {
                "ok": True,
                "kind": "sealed",
                "clean": clean,
                "active_requests": self.active_requests,
                "had_inflight_at_seal": self.had_inflight_at_seal,
                "commit_forbidden": self.commit_forbidden,
            },
            request_id=request_id,
        )
        return True

    def _handle_control(self) -> bool:
        message = _recv_frame(self.control, self.parent_budget, allow_eof=True)
        if message is None:
            return False
        request_id = _request_id(message)
        self._authenticate_parent(message)
        operation = message.get("op")
        if operation == "listen":
            if self.commit_forbidden or time.monotonic() >= self.deadline:
                return self._reject_control(
                    request_id, "ctx.db ingress work deadline expired"
                )
            return self._listen(message, request_id=request_id)
        if operation == "control_execute":
            phase = message.get("phase")
            if phase == "pre_endpoint":
                allowed = (
                    not self.endpoint_opened
                    and not self.package_request_seen
                    and not self.helper_request_seen
                    and not self.sealed
                    and not self.commit_forbidden
                )
            elif phase == "settled":
                allowed = self.sealed and self._clean_for_commit()
            else:
                allowed = False
            if not allowed:
                return self._reject_control(
                    request_id, "control SQL is unavailable in this broker phase"
                )
            return self._execute_control_message(message, request_id=request_id)
        if operation == "helper_execute":
            if not self.endpoint_opened or self.sealed or self.commit_forbidden:
                return self._reject_control(
                    request_id, "helper SQL is unavailable in this broker phase"
                )
            self.helper_request_seen = True
            self.active_requests += 1
            try:
                return self._execute_control_message(message, request_id=request_id)
            finally:
                self.active_requests -= 1
                if self._urgent_pending():
                    self._mark_inflight_at_seal()
        if operation == "commit":
            if not self.sealed or not self._clean_for_commit():
                return self._reject_control(
                    request_id, "unclean broker transaction cannot commit"
                )
            connection = self._require_connection()
            connection.commit()
            self._reply(
                self.control,
                {"ok": True, "kind": "committed"},
                request_id=request_id,
            )
            return False
        if operation == "rollback":
            try:
                self._require_connection().rollback()
                response = {"ok": True, "kind": "rolled_back"}
            except BaseException:
                response = {
                    "ok": False,
                    "error": "rollback_failed",
                    "message": "database rollback was not acknowledged",
                }
            self._reply(self.control, response, request_id=request_id)
            return False
        return self._reject_control(request_id, "unknown broker parent operation")

    def _listen(self, message: dict[str, object], *, request_id: int) -> bool:
        if self.sealed or self.endpoint_opened:
            return self._reject_control(
                request_id, "ctx.db ingress is sealed or already listening"
            )
        root = Path(_text(message.get("directory"), "broker endpoint directory"))
        root.mkdir(mode=0o711, parents=True, exist_ok=False)
        if root.is_symlink() or not root.is_dir():
            raise DatabaseBrokerError("broker endpoint root is not a plain directory")
        path = root / "db.sock"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(os.fspath(path))
            os.chmod(path, 0o666)
            listener.listen(1)
            listener.setblocking(False)
        except BaseException:
            listener.close()
            raise
        self.listener = listener
        self.endpoint_opened = True
        self._reply(
            self.control,
            {"ok": True, "kind": "listening"},
            request_id=request_id,
        )
        return True

    def _execute_control_message(
        self,
        message: dict[str, object],
        *,
        request_id: int,
    ) -> bool:
        try:
            if (
                message.get("op") == "helper_execute"
                or message.get("phase") == "pre_endpoint"
            ):
                timeout_seconds = self.deadline - time.monotonic()
            else:
                timeout_seconds = self.cleanup_seconds
            self._set_statement_timeout(timeout_seconds)
            statement = message.get("sql")
            parameters = _parameters(message.get("params"))
            max_rows = _positive_int(message.get("max_rows"), "max_rows")
            result = self._execute_detached(statement, parameters, max_rows=max_rows)
            response = {"ok": True, "kind": "control_result", **result}
            self._reply(
                self.control,
                response,
                request_id=request_id,
            )
        except BaseException as exc:
            self.commit_forbidden = True
            sqlstate = getattr(exc, "sqlstate", None)
            if (
                not isinstance(sqlstate, str)
                or len(sqlstate) != 5
                or not sqlstate.isalnum()
            ):
                sqlstate = "unknown"
            _LOGGER.error(
                "Site-AI trusted database operation failed; operation=%s "
                "error_kind=%s sqlstate=%s",
                (
                    "helper_execute"
                    if message.get("op") == "helper_execute"
                    else "control_execute"
                ),
                type(exc).__name__,
                sqlstate,
            )
            self._reply(
                self.control,
                {
                    "ok": False,
                    "error": "database_error",
                    "message": _safe_database_error_message(
                        exc,
                        prefix="trusted database operation failed",
                    ),
                },
                request_id=request_id,
            )
        return True

    def _accept_package(self) -> None:
        assert self.listener is not None
        client, _address = self.listener.accept()
        client.setblocking(False)
        if self.client is not None or self.sealed:
            client.close()
            return
        self.client = client

    def _handle_package(self, message: object) -> None:
        if self.client is None:
            return
        if not self.package_authenticated:
            if message != {"op": "hello", "token": self.package_token}:
                self.commit_forbidden = True
                raise DatabaseBrokerError("invalid ctx.db endpoint capability")
            self.package_authenticated = True
            self._send_package({"ok": True, "broker_id": self.broker_id})
            return
        if self.sealed:
            raise BrokerClosed("ctx.db ingress is sealed")
        self.package_request_seen = True
        self.package_call_index += 1
        call_index = self.package_call_index
        self.active_requests += 1
        try:
            self._execute_package_message(message)
        except _UrgentControlPending:
            self._mark_inflight_at_seal()
        except BaseException as exc:
            self.commit_forbidden = True
            try:
                self._send_package(_public_package_error(exc, call_index=call_index))
            except _UrgentControlPending:
                self._mark_inflight_at_seal()
            except BaseException:
                pass
        finally:
            self.active_requests -= 1
            if self._urgent_pending():
                self._mark_inflight_at_seal()

    def _execute_package_message(self, message: object) -> None:
        if not isinstance(message, dict) or set(message) != {"op", "sql", "params"}:
            raise DatabaseBrokerError("invalid ctx.db request envelope")
        if message.get("op") != "execute":
            raise DatabaseBrokerError("ctx.db supports only execute RPC")
        parameters = _parameters(message.get("params"))
        sql = self.policy.validate(message.get("sql"), parameters)
        connection = self._require_connection()
        self._set_statement_timeout(self.deadline - time.monotonic())
        cursor = connection.cursor()
        try:
            cursor.execute(sql, parameters)
            description = cursor.description
            columns = tuple(str(item.name) for item in description or ())
            rowcount = _rowcount(cursor.rowcount)
            self._send_package(
                {"ok": True, "kind": "start", "columns": columns, "rowcount": rowcount}
            )
            if description:
                while True:
                    rows = cursor.fetchmany(128)
                    if not rows:
                        break
                    self._send_package(
                        {
                            "ok": True,
                            "kind": "rows",
                            "rows": _encode_value([tuple(row) for row in rows]),
                        }
                    )
            _require_in_transaction(connection)
            self._send_package({"ok": True, "kind": "end"})
        finally:
            cursor.close()

    def _execute_detached(
        self,
        statement: object,
        parameters: object,
        *,
        max_rows: int,
    ) -> dict[str, object]:
        if not isinstance(statement, str) or not statement.strip():
            raise DatabaseBrokerError("trusted SQL must be non-empty text")
        connection = self._require_connection()
        cursor = connection.cursor()
        try:
            cursor.execute(statement, parameters)
            description = cursor.description
            columns = tuple(str(item.name) for item in description or ())
            rows: list[tuple[object, ...]] = []
            if description:
                for _index in range(max_rows + 1):
                    row = cursor.fetchone()
                    if row is None:
                        break
                    rows.append(tuple(row))
                if len(rows) > max_rows:
                    raise BrokerLimitExceeded(
                        "trusted query exceeded its detached row limit"
                    )
            _require_in_transaction(connection)
            return {
                "columns": columns,
                "rows": _encode_value(rows),
                "rowcount": _rowcount(cursor.rowcount),
            }
        finally:
            cursor.close()

    def _send_package(self, message: object) -> None:
        client = self.client
        if client is None:
            raise BrokerClosed("ctx.db package channel is closed")
        payload = _frame_bytes(message)
        self.package_budget.consume(len(payload))
        data = memoryview(_FRAME_HEADER.pack(len(payload)) + payload)
        while data:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("ctx.db package response exceeded wall_seconds")
            readable, writable, _ = select.select(
                (self.urgent,),
                (client,),
                (),
                remaining,
            )
            if readable:
                raise _UrgentControlPending
            if not writable:
                continue
            try:
                sent = client.send(data)
            except BlockingIOError:
                continue
            if sent <= 0:
                raise BrokerClosed("ctx.db package channel closed during response")
            data = data[sent:]

    def _reply(
        self,
        channel: socket.socket,
        message: dict[str, object],
        *,
        request_id: int,
    ) -> None:
        response = dict(message)
        response["token"] = self.parent_token
        response["id"] = request_id
        budget = self.urgent_budget if channel is self.urgent else self.parent_budget
        _send_frame(channel, response, budget)

    def _reject_control(self, request_id: int, message: str) -> bool:
        self._reply(
            self.control,
            {"ok": False, "error": "invalid_phase", "message": message},
            request_id=request_id,
        )
        return True

    def _authenticate_parent(self, message: object) -> None:
        if not isinstance(message, dict) or message.get("token") != self.parent_token:
            raise DatabaseBrokerError("invalid broker parent capability")

    def _urgent_pending(self) -> bool:
        return bool(select.select((self.urgent,), (), (), 0)[0])

    def _mark_inflight_at_seal(self) -> None:
        self.had_inflight_at_seal = True
        self.commit_forbidden = True

    def _clean_for_commit(self) -> bool:
        return bool(
            self.sealed
            and self.active_requests == 0
            and not self.had_inflight_at_seal
            and not self.commit_forbidden
        )

    def _close_package_ingress(self) -> None:
        if self.reader.pending:
            self._mark_inflight_at_seal()
        listener, self.listener = self.listener, None
        client, self.client = self.client, None
        self.package_authenticated = False
        self.reader.reset()
        if listener is not None:
            listener.close()
        if client is not None:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            client.close()

    def _close_client(self) -> None:
        if self.reader.pending:
            self._mark_inflight_at_seal()
        client, self.client = self.client, None
        self.package_authenticated = False
        self.reader.reset()
        if client is not None:
            client.close()

    def _require_connection(self) -> Connection[Any]:
        if self.connection is None:
            raise DatabaseBrokerError("broker data connection is unavailable")
        return self.connection

    def _set_statement_timeout(self, seconds: float) -> None:
        if not math.isfinite(seconds) or seconds <= 0:
            raise TimeoutError("database broker work deadline expired")
        cursor = self._require_connection().cursor()
        try:
            cursor.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (f"{max(1, math.ceil(seconds * 1000))}ms",),
            )
        finally:
            cursor.close()

    def close(self) -> None:
        self._close_package_ingress()
        connection, self.connection = self.connection, None
        if connection is not None:
            try:
                connection.close()
            except BaseException:
                pass
        for channel in (self.control, self.urgent):
            try:
                channel.close()
            except OSError:
                pass
        try:
            self.budget_channel.close()
        except OSError:
            pass


def run_broker_worker(
    control: socket.socket,
    urgent: socket.socket,
    budget_channel: socket.socket,
    expected_parent_pid: int,
) -> None:
    """Multiprocessing spawn target; accepts sockets, never credentials."""

    worker: _Worker | None = None
    failed = False
    try:
        _arm_parent_death_signal(expected_parent_pid)
        bootstrap = _recv_bootstrap(control)
        if not isinstance(bootstrap, dict) or bootstrap.get("op") != "bootstrap":
            raise DatabaseBrokerError("broker bootstrap envelope is invalid")
        worker = _Worker(control, urgent, budget_channel, bootstrap)
        worker.start(bootstrap)
        worker.serve()
    except BaseException:
        failed = True
        if worker is not None:
            try:
                worker._reply(
                    worker.control,
                    {
                        "ok": False,
                        "error": "worker_failed",
                        "message": "database broker worker failed",
                    },
                    request_id=0,
                )
            except BaseException:
                pass
    finally:
        if worker is not None:
            worker.close()
        else:
            for channel in (control, urgent, budget_channel):
                try:
                    channel.close()
                except OSError:
                    pass
    if failed:
        raise SystemExit(1)


def _recv_bootstrap(channel: socket.socket) -> object:
    """Read one trusted bootstrap frame without a hidden configured cap."""

    header = _recv_exact(channel, _FRAME_HEADER.size)
    assert header is not None
    (size,) = _FRAME_HEADER.unpack(header)
    if size <= 0:
        raise DatabaseBrokerError("broker bootstrap frame is empty")
    payload = _recv_exact(channel, size)
    assert payload is not None
    try:
        return json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise DatabaseBrokerError("broker bootstrap frame is invalid JSON") from exc


def _arm_parent_death_signal(expected_parent_pid: int) -> None:
    """Kill a blocked broker when its supervising process disappears."""

    if (
        isinstance(expected_parent_pid, bool)
        or not isinstance(expected_parent_pid, int)
        or expected_parent_pid <= 1
        or os.getppid() != expected_parent_pid
    ):
        os.kill(os.getpid(), signal.SIGKILL)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, "cannot arm broker parent-death signal")
    if os.getppid() != expected_parent_pid:
        os.kill(os.getpid(), signal.SIGKILL)


def _request_id(message: object) -> int:
    if not isinstance(message, dict):
        raise DatabaseBrokerError("broker parent request is invalid")
    value = message.get("id")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise DatabaseBrokerError("broker parent request id is invalid")
    return value


def _parameters(value: object) -> object:
    parameters = _decode_value(value)
    if parameters is not None and not isinstance(parameters, (dict, list, tuple)):
        raise DatabaseBrokerError("SQL parameters must be a mapping or sequence")
    return parameters


def _rowcount(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _public_package_error(
    exc: BaseException,
    *,
    call_index: int,
) -> dict[str, object]:
    reason_code: str | None = None
    database_context: dict[str, object] | None = None
    if isinstance(exc, SqlPolicyError):
        code = "sql_rejected"
        message = "database statement is not permitted"
        candidate_reason = getattr(exc, "reason_code", None)
        reason_code = (
            candidate_reason
            if type(candidate_reason) is str
            and candidate_reason in SQL_POLICY_REASON_CODES
            else "statement_policy_rejected"
        )
    elif isinstance(exc, BrokerLimitExceeded):
        code = "limit_exceeded"
        message = "database RPC limit exceeded"
    elif isinstance(exc, BrokerClosed):
        code = "closed"
        message = "database ingress is closed"
    else:
        code = "database_error"
        message = "database operation failed"
        database_context = _safe_database_error_context(exc, call_index=call_index)
    response: dict[str, object] = {
        "ok": False,
        "error": code,
        "message": message,
    }
    if reason_code is not None:
        response["reason_code"] = reason_code
    if database_context is not None:
        response["database"] = database_context
    return response


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise DatabaseBrokerError(f"{label} must be non-empty text")
    return value


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise DatabaseBrokerError(f"{label} must be a positive integer")
    return value


def _positive_number(value: object, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise DatabaseBrokerError(f"{label} must be finite and positive")
    return float(value)


__all__ = ["run_broker_worker"]
