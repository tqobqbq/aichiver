"""Production parent for the resource-bounded PostgreSQL broker process."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import json
import logging
import math
import multiprocessing
from multiprocessing.process import BaseProcess
import os
from pathlib import Path
import secrets
import socket
import struct
from threading import Lock, Thread
import time
from types import MappingProxyType
from typing import Self
from uuid import uuid4

from webarchiver.db.roles import validate_database_role_name
from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.site_ai.db_broker import (
    BackendEndProof,
    BackendTerminationUnknown,
    BrokerClosed,
    BrokerEndpoint,
    BrokerProcessTerminationUnknown,
    BrokerSettlementError,
    BrokerSettlementProof,
    CommittedBoundaryUnknown,
    CommitOutcomeUnknown,
    DatabaseBrokerError,
    ExecutionBoundaryUnknown,
    PlatformResult,
    RollbackOutcomeUnknown,
    SqlParameters,
    TransactionNotCommittable,
    TransactionState,
    _FRAME_HEADER,
    _decode_value,
    _encode_value,
    _frame_bytes,
    _recv_exact,
    _recv_frame,
    _send_frame,
)
from webarchiver.site_ai.db_broker_resources import (
    BrokerProcessResourceLease,
    BrokerResourceError,
    CgroupBrokerProcessResourceController,
    CgroupInvocationResourceGroup,
)
from webarchiver.site_ai.rpc_budget import InvocationRpcBudget, RpcLimitExceeded

ConnectionOption = str | int | float | bool | None
MaintenanceCallback = Callable[[BaseException], None]
_LOGGER = logging.getLogger(__name__)


class BrokerPhase(StrEnum):
    PRE_ENDPOINT = "pre_endpoint"
    RUNNING = "running"
    SEALING = "sealing"
    SETTLED = "settled"
    TERMINAL = "terminal"
    MAINTENANCE = "maintenance"


@dataclass(frozen=True, slots=True)
class PsycopgConnectionSpec:
    """Serializable psycopg connection data sent only after cgroup attach."""

    conninfo: str = field(repr=False)
    owner_role: str
    kwargs: Mapping[str, ConnectionOption] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.conninfo, str) or not self.conninfo.strip():
            raise ValueError("PostgreSQL conninfo must be non-empty text")
        validate_database_role_name(self.owner_role)
        if not isinstance(self.kwargs, Mapping):
            raise TypeError("PostgreSQL connection kwargs must be a mapping")
        copied: dict[str, ConnectionOption] = {}
        forbidden = {
            "application_name",
            "autocommit",
            "connection_factory",
            "context",
            "cursor_factory",
            "row_factory",
        }
        for key, value in self.kwargs.items():
            if not isinstance(key, str) or not key:
                raise TypeError("PostgreSQL connection option names must be text")
            if key in forbidden:
                raise ValueError(f"PostgreSQL connection option is broker-owned: {key}")
            if not isinstance(value, (str, int, float, bool, type(None))):
                raise TypeError(
                    f"PostgreSQL connection option is not serializable: {key}"
                )
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"PostgreSQL connection option is not finite: {key}")
            copied[key] = value
        object.__setattr__(self, "kwargs", MappingProxyType(copied))

    def as_wire(self) -> dict[str, object]:
        return {
            "conninfo": self.conninfo,
            "owner_role": self.owner_role,
            "kwargs": dict(self.kwargs),
        }


@dataclass(frozen=True, slots=True)
class BackendIdentity:
    application_name: str
    backend_pid: int
    backend_start: object


class _ControlTransportBudget:
    """Parent control framing; authored data is charged independently."""

    limit = (1 << 64) - 1
    used = 0

    @property
    def remaining(self) -> int:
        return self.limit

    @staticmethod
    def consume(_size: int) -> None:
        return


_BUDGET_AMOUNT = struct.Struct("!Q")


class _BudgetAuthority:
    """Host-side integer-only bridge to the invocation's one RPC budget."""

    def __init__(self, budget: InvocationRpcBudget, channel: socket.socket) -> None:
        self._budget = budget
        self._channel = channel
        self._thread = Thread(
            target=self._serve,
            name="site-ai-rpc-budget",
            daemon=True,
        )
        self._started = False
        self._closed = False

    def start(self) -> None:
        self._thread.start()
        self._started = True

    def close(self, *, deadline: float) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._channel.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._channel.close()
        except OSError:
            pass
        if self._started:
            try:
                self._thread.join(max(0.0, deadline - time.monotonic()))
            except RuntimeError:
                pass
        if self._started and self._thread.is_alive():
            raise BrokerProcessTerminationUnknown(
                "broker RPC budget authority did not stop"
            )

    def _serve(self) -> None:
        try:
            while True:
                payload = _socket_exact(self._channel, _BUDGET_AMOUNT.size)
                if payload is None:
                    return
                (size,) = _BUDGET_AMOUNT.unpack(payload)
                try:
                    self._budget.consume(size)
                except RpcLimitExceeded:
                    response = b"\x00"
                else:
                    response = b"\x01"
                self._channel.sendall(response)
        except OSError:
            return


class BrokeredTransaction:
    """One root transaction owned exclusively by a spawned cgroup worker."""

    def __init__(
        self,
        connection_spec: PsycopgConnectionSpec,
        *,
        data_transaction_fence: DataTransactionFence,
        backend_control_connect: Callable[[], object],
        resource_controller: CgroupBrokerProcessResourceController,
        memory_bytes: int,
        pids: int,
        wall_seconds: float,
        cleanup_seconds: float,
        rpc_bytes: int,
        maintenance_callback: MaintenanceCallback | None = None,
    ) -> None:
        if not isinstance(connection_spec, PsycopgConnectionSpec):
            raise TypeError("production broker requires PsycopgConnectionSpec")
        if not isinstance(data_transaction_fence, DataTransactionFence):
            raise TypeError("production broker requires a DataTransactionFence")
        if not callable(backend_control_connect):
            raise TypeError("backend control connection factory must be callable")
        if not isinstance(resource_controller, CgroupBrokerProcessResourceController):
            raise TypeError("production broker requires the cgroup resource controller")
        if maintenance_callback is not None and not callable(maintenance_callback):
            raise TypeError("maintenance callback must be callable")
        self._connection_spec = connection_spec
        self._data_transaction_fence = data_transaction_fence
        self._backend_control_connect = backend_control_connect
        self._resource_controller = resource_controller
        self._memory_bytes = _positive_int(memory_bytes, "memory_bytes")
        self._pids = _positive_int(pids, "pids")
        self._wall_seconds = _positive_number(wall_seconds, "wall_seconds")
        self._cleanup_seconds = _positive_number(cleanup_seconds, "cleanup_seconds")
        self._rpc_bytes = _positive_int(rpc_bytes, "rpc_bytes")
        self._maintenance_callback = maintenance_callback

        self.broker_id = uuid4().hex
        self.application_name = f"wa_site_ai_{self.broker_id}"
        self._parent_token = secrets.token_urlsafe(32)
        self._package_token = secrets.token_urlsafe(32)
        self._state = TransactionState.CLOSED
        self._phase = BrokerPhase.TERMINAL
        self._identity: BackendIdentity | None = None
        self._backend_end_proof: BackendEndProof | None = None
        self._terminal_diagnostic: BaseException | None = None
        self._cleanup_debt: list[str] = []
        self._process: BaseProcess | None = None
        self._lease: BrokerProcessResourceLease | None = None
        self._resource_empty = False
        self._control: socket.socket | None = None
        self._urgent: socket.socket | None = None
        self._budget_authority: _BudgetAuthority | None = None
        self._endpoint_path: Path | None = None
        self._settlement_proof: BrokerSettlementProof | None = None
        self._request_id = 0
        self._active_parent_requests = 0
        self._commit_forbidden = False
        self._work_deadline = 0.0
        self._maintenance_required = False
        self._maintenance_cause: BaseException | None = None
        self._maintenance_callback_failure: BaseException | None = None
        self._startup_events: list[str] = []
        self._transport_budget = _ControlTransportBudget()
        self._rpc_budget = InvocationRpcBudget(self._rpc_bytes)
        self._state_lock = Lock()
        self._request_id_lock = Lock()
        self._normal_lock = Lock()
        self._urgent_lock = Lock()
        self._terminal_lock = Lock()
        self._maintenance_lock = Lock()

    @property
    def data_transaction_fence(self) -> DataTransactionFence:
        return self._data_transaction_fence

    @property
    def state(self) -> TransactionState:
        with self._state_lock:
            return self._state

    @property
    def phase(self) -> BrokerPhase:
        with self._state_lock:
            return self._phase

    @property
    def resource_group(self) -> CgroupInvocationResourceGroup:
        group = getattr(self._resource_controller, "group", None)
        if not isinstance(group, CgroupInvocationResourceGroup):
            raise BrokerResourceError(
                "broker transaction has no invocation resource group"
            )
        return group

    @property
    def backend_pid(self) -> int | None:
        identity = self._identity
        return None if identity is None else identity.backend_pid

    @property
    def backend_identity(self) -> BackendIdentity | None:
        return self._identity

    @property
    def backend_end_proof(self) -> BackendEndProof | None:
        return self._backend_end_proof

    @property
    def settlement_proof(self) -> BrokerSettlementProof | None:
        return self._settlement_proof

    @property
    def maintenance_required(self) -> bool:
        with self._maintenance_lock:
            return self._maintenance_required

    @property
    def maintenance_cause(self) -> BaseException | None:
        with self._maintenance_lock:
            return self._maintenance_cause

    @property
    def startup_events(self) -> tuple[str, ...]:
        return tuple(self._startup_events)

    @property
    def cleanup_debt(self) -> tuple[str, ...]:
        return tuple(self._cleanup_debt)

    @property
    def rpc_budget(self) -> InvocationRpcBudget:
        return self._rpc_budget

    def __enter__(self) -> Self:
        with self._state_lock:
            if self._state is not TransactionState.CLOSED:
                raise RuntimeError("brokered transaction cannot be entered twice")
            self._state = TransactionState.STARTING
            self._phase = BrokerPhase.PRE_ENDPOINT
        self._work_deadline = time.monotonic() + self._wall_seconds
        child_control: socket.socket | None = None
        child_urgent: socket.socket | None = None
        child_budget: socket.socket | None = None
        parent_budget: socket.socket | None = None
        bootstrap_sent = False
        try:
            parent_control, child_control = socket.socketpair()
            self._control = parent_control
            parent_urgent, child_urgent = socket.socketpair()
            self._urgent = parent_urgent
            parent_budget, child_budget = socket.socketpair()
            authority = _BudgetAuthority(self._rpc_budget, parent_budget)
            self._budget_authority = authority
            authority.start()
            parent_budget = None
            lease = self._resource_controller.create(
                self.broker_id,
                memory_bytes=self._memory_bytes,
                pids=self._pids,
            )
            self._lease = lease
            from webarchiver.site_ai.db_broker_process import run_broker_worker

            process = multiprocessing.get_context("spawn").Process(
                target=run_broker_worker,
                # These descriptors carry no credential until cgroup attach.
                args=(child_control, child_urgent, child_budget, os.getpid()),
                name=f"site-ai-db-{self.broker_id}",
                daemon=False,
            )
            self._process = process
            process.start()
            self._startup_events.append("process_started")
            _close_socket_quiet(child_control)
            child_control = None
            _close_socket_quiet(child_urgent)
            child_urgent = None
            _close_socket_quiet(child_budget)
            child_budget = None
            if process.pid is None:
                raise BrokerSettlementError("broker worker has no process identity")
            try:
                lease.attach(process.pid)
            except BrokerResourceError as exc:
                process.join(timeout=0)
                if process.exitcode is not None:
                    raise BrokerResourceError(
                        "broker worker exited before cgroup attachment"
                    ) from exc
                raise
            self._startup_events.append("resource_attached")
            bootstrap_sent = True
            self._send_bootstrap()
            self._startup_events.append("bootstrap_sent")
            frame = self._receive_control(deadline=self._work_deadline)
            self._accept_ready(frame)
            with self._state_lock:
                self._state = TransactionState.OPEN
                self._phase = BrokerPhase.PRE_ENDPOINT
            return self
        except BaseException as exc:
            _close_socket_quiet(child_control)
            _close_socket_quiet(child_urgent)
            _close_socket_quiet(child_budget)
            _close_socket_quiet(parent_budget)
            cleanup_error = self._abort_startup(bootstrap_sent=bootstrap_sent)
            maintenance = self.maintenance_required
            with self._state_lock:
                self._state = TransactionState.CLOSED
                self._phase = (
                    BrokerPhase.MAINTENANCE if maintenance else BrokerPhase.TERMINAL
                )
            if cleanup_error is not None:
                raise cleanup_error from exc
            raise

    def open_endpoint(self, directory: str | Path) -> BrokerEndpoint:
        root = Path(os.path.abspath(os.fspath(Path(directory).expanduser())))
        self._endpoint_path = root / "db.sock"
        with self._normal_lock:
            self._begin_parent_request(BrokerPhase.PRE_ENDPOINT)
            try:
                frame = self._request(
                    "listen",
                    deadline=self._work_deadline,
                    directory=os.fspath(root),
                )
                self._expect_kind(frame, "listening")
                path = self._endpoint_path
                with self._state_lock:
                    if self._phase is not BrokerPhase.PRE_ENDPOINT:
                        self._commit_forbidden = True
                        raise BrokerClosed("ctx.db ingress was sealed during setup")
                    self._phase = BrokerPhase.RUNNING
                return BrokerEndpoint(self.broker_id, path, self._package_token)
            finally:
                self._end_parent_request()

    def seal(self) -> BrokerSettlementProof:
        """Seal package/helper ingress and return its immutable proof."""

        return self._seal_ingress()

    def assert_settled(self) -> BrokerSettlementProof:
        proof = self.settlement_proof
        with self._state_lock:
            active_parent_requests = self._active_parent_requests
        if proof is None or not proof.settled or active_parent_requests:
            raise BrokerSettlementError("database ingress lacks a settlement proof")
        return proof

    def control_execute(
        self,
        statement: str,
        parameters: SqlParameters = None,
        *,
        max_rows: int = 1,
    ) -> PlatformResult:
        """Trusted SQL before endpoint creation or after a clean seal proof."""

        max_rows = _positive_int(max_rows, "control max_rows")
        with self._normal_lock:
            with self._state_lock:
                self._require_open_locked()
                phase = self._phase
                proof = self._settlement_proof
                if phase is BrokerPhase.PRE_ENDPOINT:
                    wire_phase = "pre_endpoint"
                    deadline = self._work_deadline
                elif (
                    phase is BrokerPhase.SETTLED
                    and proof is not None
                    and proof.committable
                ):
                    wire_phase = "settled"
                    deadline = _deadline(self._cleanup_seconds)
                else:
                    raise BrokerSettlementError(
                        "control SQL requires PRE_ENDPOINT or clean SETTLED phase"
                    )
                self._active_parent_requests += 1
            try:
                frame = self._authored_request(
                    "control_execute",
                    deadline=deadline,
                    phase=wire_phase,
                    sql=statement,
                    params=_encode_value(parameters),
                    max_rows=max_rows,
                )
                return self._platform_result(frame)
            except BaseException:
                with self._state_lock:
                    self._commit_forbidden = True
                raise
            finally:
                self._end_parent_request()

    def helper_execute(
        self,
        statement: str,
        parameters: SqlParameters = None,
        *,
        max_rows: int = 1,
    ) -> PlatformResult:
        """Trusted helper SQL serialized with ctx.db on the root transaction."""

        max_rows = _positive_int(max_rows, "helper max_rows")
        with self._normal_lock:
            self._begin_parent_request(BrokerPhase.RUNNING)
            try:
                frame = self._authored_request(
                    "helper_execute",
                    deadline=self._work_deadline,
                    sql=statement,
                    params=_encode_value(parameters),
                    max_rows=max_rows,
                )
                return self._platform_result(frame)
            except BaseException:
                with self._state_lock:
                    self._commit_forbidden = True
                raise
            finally:
                self._end_parent_request()

    def commit(self) -> None:
        with self._terminal_lock:
            self._require_committable_settlement()
            request_error: BaseException | None = None
            try:
                with self._normal_lock:
                    frame = self._request(
                        "commit",
                        deadline=_deadline(self._cleanup_seconds),
                    )
                self._expect_kind(frame, "committed")
            except BaseException as exc:
                request_error = exc
            if request_error is not None:
                with self._state_lock:
                    self._state = TransactionState.INDETERMINATE
                cleanup_error = self._finish_terminal(force=True, expected_exit=False)
                if cleanup_error is not None:
                    raise CommitOutcomeUnknown(
                        "PostgreSQL COMMIT outcome and boundary cleanup are indeterminate"
                    ) from cleanup_error
                raise CommitOutcomeUnknown(
                    "PostgreSQL COMMIT outcome is indeterminate"
                ) from request_error
            with self._state_lock:
                self._state = TransactionState.COMMITTED
                self._phase = BrokerPhase.TERMINAL
            cleanup_error = self._finish_terminal(force=False, expected_exit=True)
            if cleanup_error is not None:
                self._terminal_diagnostic = cleanup_error
                if self.maintenance_required:
                    raise CommittedBoundaryUnknown(
                        "PostgreSQL COMMIT was acknowledged but boundary cleanup "
                        "is indeterminate"
                    ) from cleanup_error

    def rollback(self) -> None:
        with self._terminal_lock:
            with self._state_lock:
                if self._state is TransactionState.ROLLED_BACK:
                    return
                if self._state is not TransactionState.OPEN:
                    raise RuntimeError("database transaction cannot roll back now")
                self._commit_forbidden = True
            try:
                self.seal()
            except BaseException:
                pass
            request_error: BaseException | None = None
            try:
                with self._normal_lock:
                    frame = self._request(
                        "rollback",
                        deadline=_deadline(self._cleanup_seconds),
                    )
                self._expect_kind(frame, "rolled_back")
            except BaseException as exc:
                request_error = exc
            cleanup_error = self._finish_terminal(
                force=request_error is not None,
                expected_exit=request_error is None,
            )
            backend_absent = bool(
                self._backend_end_proof is not None
                and self._backend_end_proof.backend_absent
            )
            if request_error is None or backend_absent:
                maintenance = self.maintenance_required
                with self._state_lock:
                    self._state = TransactionState.ROLLED_BACK
                    self._phase = (
                        BrokerPhase.MAINTENANCE if maintenance else BrokerPhase.TERMINAL
                    )
                if cleanup_error is not None:
                    raise cleanup_error
                return
            with self._state_lock:
                self._state = TransactionState.INDETERMINATE
            if cleanup_error is not None:
                raise RollbackOutcomeUnknown(
                    "PostgreSQL ROLLBACK and boundary cleanup are indeterminate"
                ) from cleanup_error
            raise RollbackOutcomeUnknown(
                "PostgreSQL ROLLBACK outcome is indeterminate"
            ) from request_error

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if self.state is not TransactionState.OPEN:
            return
        seal_error: BaseException | None = None
        try:
            proof = self.seal()
            if not proof.settled:
                raise BrokerSettlementError(
                    "ctx.db remained active when invocation returned"
                )
        except BaseException as failure:
            seal_error = failure
        rollback_error: BaseException | None = None
        try:
            self.rollback()
        except BaseException as failure:
            rollback_error = failure
        if rollback_error is not None:
            raise rollback_error
        if seal_error is not None and exc is None:
            raise seal_error

    def _seal_ingress(self) -> BrokerSettlementProof:
        with self._urgent_lock:
            proof = self._settlement_proof
            if proof is not None:
                return proof
            with self._state_lock:
                self._require_open_locked()
                if self._phase not in {
                    BrokerPhase.PRE_ENDPOINT,
                    BrokerPhase.RUNNING,
                    BrokerPhase.SEALING,
                }:
                    raise BrokerSettlementError("database ingress cannot seal now")
                had_parent_inflight = self._active_parent_requests != 0
                if had_parent_inflight:
                    self._commit_forbidden = True
                self._phase = BrokerPhase.SEALING
            request_id = self._next_request_id()
            deadline = _deadline(self._cleanup_seconds)
            message = {
                "op": "seal",
                "id": request_id,
                "token": self._parent_token,
            }
            try:
                self._unlink_endpoint()
                urgent = self._require_urgent()
                urgent.settimeout(_remaining(deadline))
                _send_frame(urgent, message, self._transport_budget)
                try:
                    self._cancel_backend(deadline=deadline)
                except BaseException:
                    # The urgent frame is already the seal linearization point.
                    # Failure to cancel cannot become fail-open: a blocked worker
                    # will miss its ACK deadline and enter forced cleanup.
                    pass
                frame = self._receive_urgent(deadline=deadline)
                self._validate_response(frame, request_id=request_id)
                self._expect_kind(frame, "sealed")
                active = frame.get("active_requests")
                remote_inflight = frame.get("had_inflight_at_seal")
                remote_forbidden = frame.get("commit_forbidden")
                remote_clean = frame.get("clean")
                if (
                    isinstance(active, bool)
                    or not isinstance(active, int)
                    or active < 0
                    or not isinstance(remote_inflight, bool)
                    or not isinstance(remote_forbidden, bool)
                    or not isinstance(remote_clean, bool)
                ):
                    raise BrokerSettlementError("broker seal proof is malformed")
                commit_forbidden = bool(
                    self._commit_forbidden
                    or remote_forbidden
                    or had_parent_inflight
                    or remote_inflight
                    or active
                    or not remote_clean
                )
                proof = BrokerSettlementProof(
                    broker_id=self.broker_id,
                    db_backend_pid=self.backend_pid or 0,
                    ingress_sealed=True,
                    rpc_thread_stopped=active == 0,
                    active_requests=active,
                    had_inflight_at_seal=had_parent_inflight or remote_inflight,
                    commit_forbidden=commit_forbidden,
                )
                with self._state_lock:
                    self._commit_forbidden = not proof.committable
                    self._phase = BrokerPhase.SETTLED
                    self._settlement_proof = proof
                return proof
            except BaseException as exc:
                with self._state_lock:
                    self._commit_forbidden = True
                cleanup_error = self._finish_terminal(force=True, expected_exit=False)
                if cleanup_error is not None:
                    raise cleanup_error from exc
                raise BrokerSettlementError("database broker could not seal") from exc

    def _send_bootstrap(self) -> None:
        channel = self._require_control()
        channel.settimeout(_remaining(self._work_deadline))
        message = {
            "op": "bootstrap",
            "broker_id": self.broker_id,
            "application_name": self.application_name,
            "parent_token": self._parent_token,
            "package_token": self._package_token,
            "rpc_bytes": self._rpc_bytes,
            "wall_seconds": self._wall_seconds,
            "cleanup_seconds": self._cleanup_seconds,
            "connection": self._connection_spec.as_wire(),
            "data_transaction_fence": self._data_transaction_fence.as_wire(),
        }
        payload = _frame_bytes(message)
        channel.sendall(_FRAME_HEADER.pack(len(payload)) + payload)

    def _accept_ready(self, frame: object) -> None:
        if not isinstance(frame, dict) or frame.get("ok") is not True:
            raise BrokerSettlementError("database broker failed during startup")
        if (
            frame.get("id") != 0
            or frame.get("token") != self._parent_token
            or frame.get("kind") != "ready"
            or frame.get("broker_id") != self.broker_id
            or frame.get("application_name") != self.application_name
        ):
            raise BrokerSettlementError("database broker ready proof is invalid")
        pid = frame.get("backend_pid")
        backend_start = _decode_value(frame.get("backend_start"))
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise BrokerSettlementError("database broker backend PID is invalid")
        if backend_start is None:
            raise BrokerSettlementError("database broker start identity is invalid")
        self._identity = BackendIdentity(
            application_name=self.application_name,
            backend_pid=pid,
            backend_start=backend_start,
        )

    def _authored_request(
        self,
        operation: str,
        *,
        deadline: float,
        **values: object,
    ) -> dict[str, object]:
        request_id = self._next_request_id()
        message = {
            "op": operation,
            "id": request_id,
            "token": self._parent_token,
            **values,
        }
        frame = self._exchange(
            message,
            deadline=deadline,
            max_frame_bytes=self._rpc_bytes,
        )
        self._validate_response(frame, request_id=request_id)
        return frame

    def _request(
        self,
        operation: str,
        *,
        deadline: float,
        **values: object,
    ) -> dict[str, object]:
        request_id = self._next_request_id()
        message = {
            "op": operation,
            "id": request_id,
            "token": self._parent_token,
            **values,
        }
        frame = self._exchange(message, deadline=deadline)
        self._validate_response(frame, request_id=request_id)
        return frame

    def _exchange(
        self,
        message: dict[str, object],
        *,
        deadline: float,
        max_frame_bytes: int | None = None,
    ) -> dict[str, object]:
        channel = self._require_control()
        channel.settimeout(_remaining(deadline))
        _send_frame(channel, message, self._transport_budget)
        frame = self._receive_control(
            deadline=deadline,
            max_frame_bytes=max_frame_bytes,
        )
        if not isinstance(frame, dict):
            raise BrokerSettlementError("database broker response is malformed")
        return frame

    def _receive_control(
        self,
        *,
        deadline: float,
        max_frame_bytes: int | None = None,
    ) -> object:
        channel = self._require_control()
        channel.settimeout(_remaining(deadline))
        if max_frame_bytes is None:
            frame = _recv_frame(channel, self._transport_budget, allow_eof=True)
        else:
            header = _recv_exact(channel, _FRAME_HEADER.size, allow_eof=True)
            if header is None:
                frame = None
            else:
                (size,) = _FRAME_HEADER.unpack(header)
                if size > max_frame_bytes:
                    raise BrokerSettlementError(
                        "trusted database result exceeds rpc_bytes"
                    )
                payload = _recv_exact(channel, size)
                assert payload is not None
                try:
                    frame = json.loads(payload)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise BrokerSettlementError(
                        "database broker response is invalid JSON"
                    ) from exc
        if frame is None:
            raise BrokerSettlementError("database broker control channel ended")
        return frame

    def _receive_urgent(self, *, deadline: float) -> object:
        channel = self._require_urgent()
        channel.settimeout(_remaining(deadline))
        frame = _recv_frame(channel, self._transport_budget, allow_eof=True)
        if frame is None:
            raise BrokerSettlementError("database broker urgent channel ended")
        return frame

    def _validate_response(self, frame: object, *, request_id: int) -> None:
        if (
            not isinstance(frame, dict)
            or frame.get("id") != request_id
            or frame.get("token") != self._parent_token
        ):
            raise BrokerSettlementError(
                "database broker response capability is invalid"
            )
        if frame.get("ok") is not True:
            message = frame.get("message")
            raise DatabaseBrokerError(
                message
                if isinstance(message, str)
                else "database broker request failed"
            )

    @staticmethod
    def _expect_kind(frame: object, expected: str) -> None:
        if not isinstance(frame, dict) or frame.get("kind") != expected:
            raise BrokerSettlementError(
                f"database broker did not acknowledge {expected}"
            )

    @staticmethod
    def _platform_result(frame: dict[str, object]) -> PlatformResult:
        if frame.get("kind") != "control_result":
            raise BrokerSettlementError(
                "database broker returned the wrong result kind"
            )
        raw_columns = frame.get("columns")
        decoded_rows = _decode_value(frame.get("rows"))
        if not isinstance(raw_columns, list) or not all(
            isinstance(item, str) for item in raw_columns
        ):
            raise BrokerSettlementError("database broker returned invalid columns")
        if not isinstance(decoded_rows, list):
            raise BrokerSettlementError("database broker returned invalid rows")
        rows: list[tuple[object, ...]] = []
        for row in decoded_rows:
            if not isinstance(row, (list, tuple)) or len(row) != len(raw_columns):
                raise BrokerSettlementError("database broker returned malformed rows")
            rows.append(tuple(row))
        rowcount = frame.get("rowcount")
        if isinstance(rowcount, bool) or not isinstance(rowcount, int) or rowcount < 0:
            rowcount = None
        return PlatformResult(tuple(raw_columns), tuple(rows), rowcount)

    def _begin_parent_request(self, phase: BrokerPhase) -> None:
        with self._state_lock:
            self._require_open_locked()
            if self._phase is not phase or self._commit_forbidden:
                raise BrokerClosed(f"database broker is not in {phase.value} phase")
            self._active_parent_requests += 1

    def _end_parent_request(self) -> None:
        with self._state_lock:
            self._active_parent_requests -= 1

    def _require_committable_settlement(self) -> None:
        with self._state_lock:
            self._require_open_locked()
            proof = self._settlement_proof
            if (
                self._phase is not BrokerPhase.SETTLED
                or proof is None
                or not proof.committable
                or self._commit_forbidden
            ):
                raise TransactionNotCommittable(
                    "database transaction is not committable"
                )

    def _require_open_locked(self) -> None:
        if self._state is not TransactionState.OPEN:
            raise RuntimeError("platform database transaction is not open")
        if self._phase is BrokerPhase.MAINTENANCE:
            raise ExecutionBoundaryUnknown("database execution boundary is quarantined")

    def _finish_terminal(
        self,
        *,
        force: bool,
        expected_exit: bool,
    ) -> BaseException | None:
        deadline = _deadline(self._cleanup_seconds)
        failures: list[BaseException] = []
        try:
            self._unlink_endpoint()
        except BaseException as exc:
            self._record_cleanup_debt("broker endpoint removal", exc)
        process = self._process
        lease = self._lease
        process_gone = process is None
        process_diagnostics: list[BaseException] = []
        if force and lease is not None:
            try:
                lease.kill()
            except BaseException as exc:
                process_diagnostics.append(exc)
        if process is not None:
            try:
                preexisting_exit = bool(
                    not process.is_alive()
                    and process.exitcode not in {None, 0}
                )
                process.join(
                    min(0.05, max(0.0, _remaining(deadline)))
                    if not force
                    else max(0.0, _remaining(deadline))
                )
                if process.is_alive():
                    if lease is not None:
                        try:
                            lease.kill()
                        except BaseException:
                            pass
                    process.kill()
                    process.join(max(0.0, _remaining(deadline)))
                if process.is_alive() or process.exitcode is None:
                    raise BrokerProcessTerminationUnknown(
                        "broker worker process could not be reaped"
                    )
                process_gone = True
                if expected_exit and process.exitcode != 0:
                    process_diagnostics.append(
                        RuntimeError(
                            f"broker worker exited unexpectedly: {process.exitcode}"
                        )
                    )
                elif preexisting_exit:
                    process_diagnostics.append(
                        RuntimeError(
                            f"broker worker crashed before cleanup: {process.exitcode}"
                        )
                    )
            except BaseException as exc:
                process_diagnostics.append(exc)
        lease_empty = self._resource_empty or (lease is None and process is None)
        if lease is not None:
            try:
                lease.wait_empty(deadline=deadline)
            except BaseException as exc:
                failure = BrokerProcessTerminationUnknown(
                    "broker resource lease did not become empty"
                )
                failure.__cause__ = exc
                failures.append(failure)
                _append_unique(failures, self._mark_maintenance(failure))
            else:
                lease_empty = True
                self._resource_empty = True
                try:
                    lease.close()
                except BaseException as exc:
                    self._record_cleanup_debt("empty broker cgroup removal", exc)
                self._lease = None
        worker_gone = process_gone or lease_empty
        if worker_gone:
            for diagnostic in process_diagnostics:
                self._record_cleanup_debt("dead broker worker cleanup", diagnostic)
        else:
            failure = BrokerProcessTerminationUnknown(
                "broker worker execution could not be proved absent"
            )
            if process_diagnostics:
                failure.__cause__ = _group_failures(
                    "broker worker diagnostics",
                    process_diagnostics,
                )
            failures.append(failure)
            _append_unique(failures, self._mark_maintenance(failure))
        backend_gone = False
        try:
            backend_gone = self._terminate_backend(deadline=deadline).backend_absent
        except BaseException as exc:
            failure = (
                exc
                if isinstance(exc, BackendTerminationUnknown)
                else BackendTerminationUnknown(
                    "database backend termination could not be proved"
                )
            )
            failures.append(failure)
            _append_unique(failures, self._mark_maintenance(failure))
        channel_error = self._close_channels(deadline=deadline)
        if channel_error is not None:
            if worker_gone and backend_gone:
                self._record_cleanup_debt("dead broker channel cleanup", channel_error)
            else:
                failures.append(channel_error)
                _append_unique(failures, self._mark_maintenance(channel_error))
        if worker_gone:
            self._process = None
        return _group_failures("database broker terminal cleanup failed", failures)

    def _abort_startup(self, *, bootstrap_sent: bool) -> BaseException | None:
        if not bootstrap_sent:
            deadline = _deadline(self._cleanup_seconds)
            process = self._process
            lease = self._lease
            failures: list[BaseException] = []
            diagnostics: list[BaseException] = []
            if lease is not None:
                try:
                    lease.kill()
                except BaseException as exc:
                    diagnostics.append(exc)
            if process is not None:
                try:
                    pid = process.pid
                except BaseException as exc:
                    diagnostics.append(exc)
                    pid = None
                if pid is not None:
                    try:
                        process.kill()
                    except BaseException as exc:
                        diagnostics.append(exc)
                    try:
                        process.join(max(0.0, _remaining(deadline)))
                        if process.is_alive() or process.exitcode is None:
                            raise BrokerProcessTerminationUnknown(
                                "unbootstrapped broker worker could not be reaped"
                            )
                    except BaseException as exc:
                        diagnostics.append(exc)
            lease_empty = self._resource_empty or (lease is None and process is None)
            if lease is not None:
                try:
                    lease.wait_empty(deadline=deadline)
                except BaseException as exc:
                    failures.append(exc)
                else:
                    lease_empty = True
                    self._resource_empty = True
                    try:
                        lease.close()
                    except BaseException as exc:
                        self._record_cleanup_debt(
                            "empty unbootstrapped broker cgroup removal",
                            exc,
                        )
                    self._lease = None
            channel_error = self._close_channels(deadline=deadline)
            if channel_error is not None:
                if lease_empty:
                    diagnostics.append(channel_error)
                else:
                    failures.append(channel_error)
            if lease_empty:
                self._process = None
                for diagnostic in diagnostics:
                    self._record_cleanup_debt(
                        "dead unbootstrapped broker cleanup",
                        diagnostic,
                    )
            elif diagnostics:
                failures.extend(diagnostics)
            if failures:
                failure = BrokerProcessTerminationUnknown(
                    "unbootstrapped broker resources could not be reclaimed"
                )
                callback_failure = self._mark_maintenance(failure)
                return _group_failures(
                    "unbootstrapped broker quarantine could not be confirmed",
                    [
                        failure,
                        *(() if callback_failure is None else (callback_failure,)),
                    ],
                )
            return None
        return self._finish_terminal(force=True, expected_exit=False)

    def _cancel_backend(self, *, deadline: float) -> None:
        identity = self._identity
        if identity is None:
            return
        control, cursor = self._open_backend_control()
        try:
            cursor.execute(
                "SELECT backend_start, state FROM pg_stat_activity "
                "WHERE pid = %s",
                (identity.backend_pid,),
            )
            row = cursor.fetchone()
            if row is None:
                return
            if row[0] != identity.backend_start:
                if row[0] is None:
                    raise BackendTerminationUnknown(
                        "backend control cannot observe the broker identity"
                    )
                return
            if len(row) != 2 or row[1] != "active":
                # An idle worker can consume the urgent frame directly.  Sending
                # SIGINT to an idle backend risks leaking a pending cancellation
                # into the trusted SQL that follows a clean seal.
                return
            cursor.execute(
                "SELECT pg_cancel_backend(pid) FROM pg_stat_activity "
                "WHERE pid = %s AND backend_start = %s",
                (identity.backend_pid, identity.backend_start),
            )
            cursor.fetchone()
            _remaining(deadline)
        finally:
            _close_control(control, cursor)

    def _terminate_backend(self, *, deadline: float) -> BackendEndProof:
        if self._backend_end_proof is not None:
            return self._backend_end_proof
        control, cursor = self._open_backend_control()
        terminate_requested = False
        try:
            identity = self._identity
            if identity is None:
                cursor.execute(
                    "SELECT pid, backend_start FROM pg_stat_activity "
                    "WHERE application_name = %s",
                    (self.application_name,),
                )
                rows = list(cursor.fetchall())
            else:
                cursor.execute(
                    "SELECT pid, backend_start "
                    "FROM pg_stat_activity WHERE pid = %s",
                    (identity.backend_pid,),
                )
                observed = cursor.fetchone()
                if observed is None:
                    rows = []
                elif observed[1] == identity.backend_start:
                    rows = [(observed[0], observed[1])]
                elif observed[1] is None:
                    raise BackendTerminationUnknown(
                        "backend control cannot observe the broker identity"
                    )
                else:
                    rows = []
            for pid, backend_start in rows:
                cursor.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE pid = %s AND backend_start = %s",
                    (pid, backend_start),
                )
                row = cursor.fetchone()
                terminate_requested = terminate_requested or bool(
                    row is not None and row[0] is True
                )
            while True:
                if identity is None:
                    cursor.execute(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE application_name = %s",
                        (self.application_name,),
                    )
                    row = cursor.fetchone()
                    absent = row is not None and row[0] == 0
                else:
                    cursor.execute(
                        "SELECT backend_start "
                        "FROM pg_stat_activity WHERE pid = %s",
                        (identity.backend_pid,),
                    )
                    row = cursor.fetchone()
                    absent = row is None or (
                        row[0] is not None and row[0] != identity.backend_start
                    )
                if absent:
                    if identity is None:
                        raise BackendTerminationUnknown(
                            "database backend identity was never durably observed"
                        )
                    proof = BackendEndProof(
                        backend_pid=None if identity is None else identity.backend_pid,
                        terminate_requested=terminate_requested,
                        backend_absent=True,
                        application_name=self.application_name,
                        backend_start=(
                            None if identity is None else identity.backend_start
                        ),
                    )
                    self._backend_end_proof = proof
                    return proof
                remaining = _remaining(deadline)
                time.sleep(min(0.01, remaining))
        except BaseException as exc:
            if isinstance(exc, BackendTerminationUnknown):
                raise
            raise BackendTerminationUnknown(
                "database backend termination could not be proved"
            ) from exc
        finally:
            _close_control(control, cursor)

    def _open_backend_control(self) -> tuple[object, object]:
        control = self._backend_control_connect()
        if control is None:
            raise BackendTerminationUnknown(
                "backend control connection factory returned None"
            )
        cursor: object | None = None
        try:
            setattr(control, "autocommit", True)
            cursor = control.cursor()
            cursor.execute(
                "SELECT r.rolsuper OR ((pg_has_role(r.oid, 'pg_read_all_stats', "
                "'MEMBER') OR pg_has_role(r.oid, 'pg_monitor', 'MEMBER')) "
                "AND pg_has_role(r.oid, 'pg_signal_backend', 'MEMBER')) "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
            row = cursor.fetchone()
            if row is None or row[0] is not True:
                raise BackendTerminationUnknown(
                    "backend control role cannot prove backend identity"
                )
            return control, cursor
        except BaseException:
            _close_control(control, cursor)
            raise

    def _mark_maintenance(self, cause: BaseException) -> BaseException | None:
        callback: MaintenanceCallback | None = None
        with self._maintenance_lock:
            if self._maintenance_required:
                return self._maintenance_callback_failure
            self._maintenance_required = True
            self._maintenance_cause = cause
            callback = self._maintenance_callback
        with self._state_lock:
            self._phase = BrokerPhase.MAINTENANCE
        if callback is not None:
            try:
                callback(cause)
            except BaseException as exc:
                failure = ExecutionBoundaryUnknown(
                    "durable execution quarantine could not be confirmed"
                )
                failure.__cause__ = exc
                with self._maintenance_lock:
                    self._maintenance_callback_failure = failure
                return failure
        return None

    def _record_cleanup_debt(self, operation: str, error: BaseException) -> None:
        error_kind = type(error).__name__
        self._cleanup_debt.append(f"{operation}: {error_kind}")
        _LOGGER.warning(
            "Site-AI broker cleanup debt; broker_id=%s operation=%s error_kind=%s",
            self.broker_id,
            operation,
            error_kind,
        )

    def _unlink_endpoint(self) -> None:
        path = self._endpoint_path
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise BrokerSettlementError("ctx.db socket could not be sealed") from exc

    def _close_channels(self, *, deadline: float) -> BaseException | None:
        for name in ("_control", "_urgent"):
            channel = getattr(self, name)
            setattr(self, name, None)
            if channel is not None:
                try:
                    channel.close()
                except OSError:
                    pass
        authority, self._budget_authority = self._budget_authority, None
        if authority is not None:
            try:
                authority.close(deadline=deadline)
            except BrokerProcessTerminationUnknown as exc:
                return exc
        return None

    def _require_control(self) -> socket.socket:
        if self._control is None:
            raise BrokerSettlementError(
                "database broker control channel is unavailable"
            )
        return self._control

    def _require_urgent(self) -> socket.socket:
        if self._urgent is None:
            raise BrokerSettlementError("database broker urgent channel is unavailable")
        return self._urgent

    def _next_request_id(self) -> int:
        with self._request_id_lock:
            self._request_id += 1
            return self._request_id


def _close_control(control: object | None, cursor: object | None) -> None:
    if cursor is not None:
        try:
            cursor.close()
        except BaseException:
            pass
    if control is not None:
        try:
            control.close()
        except BaseException:
            pass


def _group_failures(
    message: str,
    failures: list[BaseException],
) -> BaseException | None:
    if not failures:
        return None
    if len(failures) == 1:
        return failures[0]
    return BaseExceptionGroup(message, failures)


def _append_unique(
    failures: list[BaseException],
    failure: BaseException | None,
) -> None:
    if failure is not None and all(existing is not failure for existing in failures):
        failures.append(failure)


def _socket_exact(channel: socket.socket, size: int) -> bytes | None:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = channel.recv(remaining)
        if not chunk:
            return None if not chunks else b""
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _close_socket_quiet(channel: socket.socket | None) -> None:
    if channel is None:
        return
    try:
        channel.close()
    except OSError:
        pass


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _positive_number(value: object, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{label} must be finite and positive")
    return float(value)


def _deadline(seconds: float) -> float:
    return time.monotonic() + seconds


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("database broker deadline expired")
    return remaining


__all__ = [
    "BackendIdentity",
    "BrokerPhase",
    "BrokeredTransaction",
    "PsycopgConnectionSpec",
]
