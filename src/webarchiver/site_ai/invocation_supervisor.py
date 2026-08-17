"""Fail-closed Linux supervisor for Site-AI package invocations.

There is deliberately no host-process or process-group fallback.  Production
execution requires a delegated cgroup-v2 subtree and bubblewrap namespaces;
if either boundary cannot be proved, package execution is unavailable.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath
import secrets
import shutil
import signal
import socket
import stat
import struct
import sys
from threading import Lock, Thread, current_thread
import time
from typing import Any
from uuid import uuid4

from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.site_ai.db_broker import (
    BrokerEndpoint,
    BrokerSettlementError,
    ExecutionBoundaryUnknown,
    SQL_POLICY_REASON_CODES,
    TransactionNotCommittable,
    _decode_value,
    _encode_value,
)
from webarchiver.site_ai.db_broker_transaction import BrokeredTransaction
from webarchiver.site_ai.db_broker_resources import (
    BrokerProcessResourceLease,
    current_invocation_resources,
)
from webarchiver.site_ai.errors import SiteAiPlatformExecutionError
from webarchiver.site_ai.helper_rpc import (
    HelperEndpoint,
    HelperPhaseEvidence,
    HelperSettlementError,
    InvocationHelperBroker,
    InvocationRpcBudget,
    PlanInvocationBudget,
    PlanInvocationBudgetExhausted,
    TransactionHelperFactory,
)
from webarchiver.site_ai.lifecycle_contract import ResolvedPackageContract
from webarchiver.site_ai.lifecycle_executor import InvocationContext
from webarchiver.site_ai.package_tree import PackageTree

_HEADER = struct.Struct("!Q")
_PEER_CREDENTIALS = struct.Struct("3i")
_CAPABILITY_KEYS = (
    "CapInh",
    "CapPrm",
    "CapEff",
    "CapBnd",
    "CapAmb",
)
_REQUIRED_LIMIT_KEYS = frozenset(
    {
        "wall_seconds",
        "memory_bytes",
        "pids",
        "scratch_bytes",
        "result_bytes",
        "log_bytes",
        "rpc_bytes",
    }
)
_MOUNTED_SYSTEM_ROOT = Path("/usr")
_LOGGER = logging.getLogger(__name__)
_LOCATION_PATH_BYTES = 1024
_LOCATION_FUNCTION_BYTES = 256
_LOCATION_FUNCTION_NAMES = frozenset(
    {
        "<module>",
        "<lambda>",
        "<listcomp>",
        "<dictcomp>",
        "<setcomp>",
        "<genexpr>",
    }
)
_FAILURE_FRAME_ROLES = frozenset({"upstream", "caller", "symptom"})
_FAILURE_FRAME_ROLE_SEQUENCES = frozenset(
    {
        (),
        ("symptom",),
        ("caller", "symptom"),
        ("upstream", "caller", "symptom"),
    }
)
_INVOCATION_STAGES = frozenset({"prepare", "trial", "run"})
_DATABASE_ERROR_CODES = frozenset({"database_error", "sql_rejected"})
_DATABASE_ERROR_MESSAGES = {
    "database_error": "database operation failed",
    "sql_rejected": "database statement is not permitted",
}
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
_PLATFORM_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_MASK_PATHS = (
    (_PLATFORM_PACKAGE_ROOT,)
    if _PLATFORM_PACKAGE_ROOT != _MOUNTED_SYSTEM_ROOT
    and _PLATFORM_PACKAGE_ROOT.is_relative_to(_MOUNTED_SYSTEM_ROOT)
    else ()
)
_INVOCATION_FEEDBACK_SEAL = object()


class IsolationUnavailable(SiteAiPlatformExecutionError):
    """The configured host cannot establish the promised Linux boundary."""


class InvocationStartupUnavailable(SiteAiPlatformExecutionError):
    """The isolated child failed before it could receive candidate source."""


@dataclass(frozen=True, slots=True)
class InvocationFailureFrame:
    """One bounded candidate-relative traceback hint."""

    role: str
    path: str
    line: int
    function: str

    def __post_init__(self) -> None:
        if (
            type(self.role) is not str
            or self.role not in _FAILURE_FRAME_ROLES
            or _canonical_location_path(self.path) is None
            or type(self.line) is not int
            or not 1 <= self.line <= 2_147_483_647
            or not _safe_location_function(self.function)
        ):
            raise ValueError("invocation failure frame is invalid")


_CANDIDATE_ERROR_LIMIT = 3
_CANDIDATE_ERROR_TYPE_CHARS = 64
_CANDIDATE_ERROR_MESSAGE_CHARS = 600


@dataclass(frozen=True, slots=True)
class InvocationCandidateError:
    """One bounded entry from this invocation's own exception chain.

    The text is the candidate run's single-round symptom, allowed to cross to
    repair feedback after the feedback builder scrubs infrastructure
    coordinates; it never carries prior-round or host-secret material because
    the sandboxed child cannot observe any.
    """

    type: str
    message: str = ""

    def __post_init__(self) -> None:
        if (
            type(self.type) is not str
            or not self.type.isidentifier()
            or len(self.type) > _CANDIDATE_ERROR_TYPE_CHARS
            or type(self.message) is not str
            or len(self.message) > _CANDIDATE_ERROR_MESSAGE_CHARS
            or any(
                not character.isprintable() for character in self.message
            )
        ):
            raise ValueError("invocation candidate error is invalid")


@dataclass(frozen=True, slots=True)
class InvocationDatabaseErrorContext:
    """One fixed-schema, value-free ctx.db failure locator."""

    origin: str
    error_kind: str
    sqlstate: str
    call_index: int
    server_statement_position: int | None = None

    def __post_init__(self) -> None:
        if (
            self.origin != _DATABASE_ERROR_ORIGIN
            or not _safe_database_error_kind(self.error_kind)
            or not _safe_database_sqlstate(self.sqlstate)
            or not _safe_database_diagnostic_integer(self.call_index)
            or (
                self.server_statement_position is not None
                and not _safe_database_diagnostic_integer(
                    self.server_statement_position
                )
            )
        ):
            raise ValueError("invocation database error context is invalid")


@dataclass(frozen=True, slots=True)
class InvocationFeedbackProjection:
    """Supervisor-sealed model feedback containing only the host phase."""

    stage: str | None
    _seal: object

    def __post_init__(self) -> None:
        if (
            self.stage is not None
            and (type(self.stage) is not str or self.stage not in _INVOCATION_STAGES)
        ) or self._seal is not _INVOCATION_FEEDBACK_SEAL:
            raise ValueError("invocation feedback projection is invalid")


class InvocationFailed(RuntimeError):
    """Package import, execution, output, or cleanup failed."""

    def __init__(
        self,
        message: str,
        *,
        frames: tuple[InvocationFailureFrame, ...] = (),
        candidate_errors: tuple[InvocationCandidateError, ...] = (),
        stage: str | None = None,
        error_code: str | None = None,
        reason_code: str | None = None,
        database_context: InvocationDatabaseErrorContext | None = None,
        _feedback_projection: InvocationFeedbackProjection | None = None,
        _feedback_seal: object | None = None,
    ) -> None:
        if type(frames) is not tuple or not all(
            isinstance(frame, InvocationFailureFrame) for frame in frames
        ):
            raise TypeError("invocation failure frames are invalid")
        if (
            type(candidate_errors) is not tuple
            or len(candidate_errors) > _CANDIDATE_ERROR_LIMIT
            or not all(
                isinstance(entry, InvocationCandidateError)
                for entry in candidate_errors
            )
        ):
            raise TypeError("invocation candidate errors are invalid")
        roles = tuple(frame.role for frame in frames)
        if roles not in _FAILURE_FRAME_ROLE_SEQUENCES:
            raise ValueError("invocation failure frame order is invalid")
        identities = tuple((frame.path, frame.line, frame.function) for frame in frames)
        if len(identities) != len(set(identities)):
            raise ValueError("invocation failure frames contain a duplicate")
        if stage is not None and (
            type(stage) is not str or stage not in _INVOCATION_STAGES
        ):
            raise ValueError("invocation failure stage is invalid")
        if error_code is not None and (
            type(error_code) is not str or error_code not in _DATABASE_ERROR_CODES
        ):
            raise ValueError("invocation failure error code is invalid")
        if reason_code is not None and (
            type(reason_code) is not str
            or reason_code not in SQL_POLICY_REASON_CODES
            or error_code != "sql_rejected"
        ):
            raise ValueError("invocation failure reason code is invalid")
        if database_context is not None and (
            not isinstance(database_context, InvocationDatabaseErrorContext)
            or error_code != "database_error"
        ):
            raise ValueError("invocation failure database context is invalid")
        if _feedback_projection is not None and not isinstance(
            _feedback_projection,
            InvocationFeedbackProjection,
        ):
            raise TypeError("invocation feedback projection is invalid")
        if (
            _feedback_projection is not None
            and _feedback_seal is not _INVOCATION_FEEDBACK_SEAL
        ):
            raise ValueError("invocation feedback projection is not supervisor sealed")
        if error_code is not None:
            message = f"DatabaseRpcError: {_DATABASE_ERROR_MESSAGES[error_code]}"
        super().__init__(message)
        self.frames = frames
        self.candidate_errors = candidate_errors
        self.stage = stage
        self.error_code = error_code
        self.reason_code = reason_code
        self.database_context = database_context
        self.__feedback_projection = _feedback_projection

    def _model_feedback_projection(self) -> InvocationFeedbackProjection | None:
        """Return only the immutable projection sealed by the supervisor."""

        return self.__feedback_projection


def invocation_feedback_projection(
    error: BaseException,
) -> InvocationFeedbackProjection | None:
    """Read the base-class private seal without invoking subclass hooks."""

    if not isinstance(error, InvocationFailed):
        return None
    try:
        projection = object.__getattribute__(
            error,
            "_InvocationFailed__feedback_projection",
        )
    except (AttributeError, TypeError):
        return None
    return (
        projection
        if type(projection) is InvocationFeedbackProjection
        and projection._seal is _INVOCATION_FEEDBACK_SEAL
        else None
    )


class InvocationDeadlineExceeded(InvocationFailed):
    """The single monotonic invocation deadline expired."""


def _with_feedback_stage(
    projection: InvocationFeedbackProjection | None,
    stage: str | None,
) -> InvocationFeedbackProjection | None:
    if stage is None or (projection is not None and projection.stage == stage):
        return projection
    if projection is not None and projection.stage is not None:
        return projection
    return InvocationFeedbackProjection(
        stage=stage,
        _seal=_INVOCATION_FEEDBACK_SEAL,
    )


def _host_feedback_projection(stage: str | None) -> InvocationFeedbackProjection | None:
    """Seal only a stage supplied by the host command dispatcher."""

    if stage is None:
        return None
    return InvocationFeedbackProjection(
        stage=stage,
        _seal=_INVOCATION_FEEDBACK_SEAL,
    )


@dataclass(frozen=True, slots=True)
class InvocationLimits:
    wall_seconds: float
    memory_bytes: int
    pids: int
    scratch_bytes: int
    result_bytes: int
    log_bytes: int
    rpc_bytes: int

    @classmethod
    def parse(cls, values: Mapping[str, object]) -> InvocationLimits:
        if not isinstance(values, Mapping):
            raise TypeError("effective invocation limits must be a mapping")
        if set(values) != _REQUIRED_LIMIT_KEYS:
            missing = _REQUIRED_LIMIT_KEYS - set(values)
            unknown = set(values) - _REQUIRED_LIMIT_KEYS
            detail = []
            if missing:
                detail.append(f"missing={','.join(sorted(missing))}")
            if unknown:
                detail.append(f"unknown={','.join(sorted(map(str, unknown)))}")
            raise IsolationUnavailable(
                "effective invocation limits are incomplete: " + " ".join(detail)
            )
        wall = values["wall_seconds"]
        if (
            isinstance(wall, bool)
            or not isinstance(wall, (int, float))
            or not math.isfinite(wall)
            or wall <= 0
        ):
            raise IsolationUnavailable("wall_seconds must be finite and positive")
        integers: dict[str, int] = {}
        for key in _REQUIRED_LIMIT_KEYS - {"wall_seconds"}:
            value = values[key]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise IsolationUnavailable(f"{key} must be a positive integer")
            integers[key] = value
        return cls(float(wall), **integers)

    def as_dict(self) -> dict[str, int | float]:
        return {
            "wall_seconds": self.wall_seconds,
            "memory_bytes": self.memory_bytes,
            "pids": self.pids,
            "scratch_bytes": self.scratch_bytes,
            "result_bytes": self.result_bytes,
            "log_bytes": self.log_bytes,
            "rpc_bytes": self.rpc_bytes,
        }


@dataclass(frozen=True, slots=True)
class LinuxIsolationConfig:
    delegated_cgroup_root: Path
    invocation_state_root: Path
    runtime_uid: int
    runtime_gid: int
    bubblewrap: Path = Path("/usr/bin/bwrap")
    privilege_launcher: Path = Path("/usr/bin/setpriv")
    python: Path = Path(sys.executable)
    cleanup_seconds: float = 10.0
    mask_paths: tuple[Path, ...] = _DEFAULT_MASK_PATHS

    def __post_init__(self) -> None:
        for name in ("runtime_uid", "runtime_gid"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.runtime_uid == os.geteuid() or self.runtime_gid == os.getegid():
            raise IsolationUnavailable(
                "package runtime must use an identity distinct from the platform"
            )
        if (
            isinstance(self.cleanup_seconds, bool)
            or not isinstance(self.cleanup_seconds, (int, float))
            or not math.isfinite(self.cleanup_seconds)
            or self.cleanup_seconds <= 0
        ):
            raise ValueError("cleanup_seconds must be finite and positive")
        if not isinstance(self.mask_paths, tuple) or not all(
            isinstance(path, Path) for path in self.mask_paths
        ):
            raise TypeError("mask_paths must be a tuple of Paths")
        if len(self.mask_paths) != len(set(self.mask_paths)):
            raise ValueError("mask_paths cannot contain duplicates")


@dataclass(frozen=True, slots=True)
class InvocationSettlementProof:
    cgroup_empty: bool
    child_reaped: bool
    broker_id: str
    db_backend_pid: int
    helper_broker_id: str
    helper_backend_id: str
    plan_budget_exhausted: bool = False
    cleanup_debt: tuple[str, ...] = ()


class _OutputDrain:
    def __init__(self, descriptors: tuple[int, int], limit: int) -> None:
        self._limit = limit
        self._used = 0
        self._overflow = False
        self._diagnostic_categories: set[str] = set()
        self._lock = Lock()
        self._threads = tuple(
            Thread(target=self._drain, args=(descriptor,), daemon=True)
            for descriptor in descriptors
        )
        for thread in self._threads:
            thread.start()

    @property
    def overflow(self) -> bool:
        with self._lock:
            return self._overflow

    @property
    def diagnostic_categories(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._diagnostic_categories))

    def join(self, deadline: float) -> None:
        for thread in self._threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in self._threads):
            raise InvocationDeadlineExceeded("package output pipes did not drain")

    def _drain(self, descriptor: int) -> None:
        try:
            while True:
                chunk = os.read(descriptor, 64 * 1024)
                if not chunk:
                    return
                with self._lock:
                    self._used += len(chunk)
                    if self._used > self._limit:
                        self._overflow = True
                    self._diagnostic_categories.update(
                        _output_diagnostic_categories(chunk)
                    )
        finally:
            os.close(descriptor)


class LinuxInvocationSupervisor:
    def __init__(
        self,
        config: LinuxIsolationConfig,
        *,
        helper_factory: TransactionHelperFactory,
    ) -> None:
        if not isinstance(config, LinuxIsolationConfig):
            raise TypeError("Linux isolation config is required")
        if not callable(helper_factory):
            raise TypeError("production helper_factory must be callable")
        if sys.platform != "linux":
            raise IsolationUnavailable("Site-AI package execution requires Linux")
        for executable in (
            config.bubblewrap,
            config.privilege_launcher,
            config.python,
        ):
            if not executable.is_absolute() or not executable.is_file():
                raise IsolationUnavailable(
                    f"execution binary is unavailable: {executable}"
                )
            if not os.access(executable, os.X_OK):
                raise IsolationUnavailable(
                    f"execution binary is not executable: {executable}"
                )
        try:
            launcher_mode = config.privilege_launcher.lstat().st_mode
        except OSError as exc:
            raise IsolationUnavailable("privilege launcher is unavailable") from exc
        if not stat.S_ISREG(launcher_mode):
            raise IsolationUnavailable("privilege launcher must be a regular file")
        for path in config.mask_paths:
            _validate_mask_path(path)
        state_root = Path(
            os.path.abspath(os.fspath(config.invocation_state_root.expanduser()))
        )
        state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if state_root.is_symlink() or not state_root.is_dir():
            raise IsolationUnavailable("invocation state root is not a plain directory")
        self.config = config
        self.helper_factory = helper_factory
        self.state_root = state_root

    def start(
        self,
        *,
        contract: ResolvedPackageContract,
        limits: Mapping[str, object],
        authorization: ExecutionFence,
        source: Path | None = None,
        plan_budget: PlanInvocationBudget | None = None,
    ) -> LinuxInvocation:
        if not isinstance(contract, ResolvedPackageContract):
            raise TypeError("resolved package contract is required")
        if not callable(getattr(authorization, "assert_active", None)) or not callable(
            getattr(authorization, "quarantine", None)
        ):
            raise TypeError("invocation requires an ExecutionFence")
        if plan_budget is not None and type(plan_budget) is not PlanInvocationBudget:
            raise TypeError("invocation plan budget must be host-created")
        authorization.assert_active()
        if source is not None:
            PackageTree.capture(source).require_digest(contract.digest)
        parsed_limits = InvocationLimits.parse(limits)
        authorization.assert_active()
        return LinuxInvocation(
            supervisor=self,
            contract=contract,
            limits=parsed_limits,
            authorization=authorization,
            plan_budget=plan_budget,
        )


class LinuxInvocation:
    """One child/cgroup/control lane; transaction binding starts the child."""

    def __init__(
        self,
        *,
        supervisor: LinuxInvocationSupervisor,
        contract: ResolvedPackageContract,
        limits: InvocationLimits,
        authorization: ExecutionFence,
        plan_budget: PlanInvocationBudget | None = None,
    ) -> None:
        self._supervisor = supervisor
        self._owner_pid = os.getpid()
        self._owner_thread = current_thread()
        self._contract = contract
        self._limits = limits
        self._authorization = authorization
        self._plan_budget = plan_budget
        authorization.assert_active()
        self._id = uuid4().hex
        runtime_deadline = time.monotonic() + limits.wall_seconds
        self._deadline = (
            runtime_deadline
            if plan_budget is None
            else min(runtime_deadline, plan_budget.deadline)
        )
        self._host_command_deadline: float | None = None
        self._root = supervisor.state_root / self._id
        self._cleanup_debt: list[str] = []
        self._listener: socket.socket | None = None
        self._root.mkdir(mode=0o700)
        try:
            self._package = self._root / "package"
            _materialize_tree(contract.tree, self._package)
            self._ipc = self._root / "ipc"
            self._ipc.mkdir(mode=0o755)
            self._control_path = self._ipc / "control.sock"
            self._control_token = secrets.token_urlsafe(32)
            self._listener = _bind_unix_listener(self._control_path)
            os.chmod(self._control_path, 0o666)
            self._listener.listen(1)
            self._listener.settimeout(self._remaining())
        except BaseException as exc:
            failures: list[BaseException] = [exc]
            _close_socket(self._listener)
            _capture_failure(
                failures,
                lambda: _remove_invocation_root(
                    self._root,
                    expected_parent=supervisor.state_root,
                ),
            )
            _raise_failures("Site-AI invocation setup failed", failures)
        self._control: socket.socket | None = None
        self._transaction: BrokeredTransaction | None = None
        self._endpoint: BrokerEndpoint | None = None
        self._helper: InvocationHelperBroker | None = None
        self._helper_endpoint: HelperEndpoint | None = None
        self._cgroup: BrokerProcessResourceLease | None = None
        self._pid: int | None = None
        self._output: _OutputDrain | None = None
        self._sealed = False
        self._terminated = False
        self._cgroup_empty = True
        self._child_reaped = True
        self._settlement: InvocationSettlementProof | None = None
        self._settlement_failure: BaseException | None = None
        self._lock = Lock()
        self._cleanup_lock = Lock()
        self._rpc_budget: InvocationRpcBudget | None = None
        self._result_used = 0
        self._apex_domain_id: int | None = None
        self._apex_hostname: str | None = None

    def bind_transaction(
        self,
        transaction: BrokeredTransaction,
        *,
        apex_domain_id: int | None = None,
        apex_hostname: str | None = None,
    ) -> None:
        if not isinstance(transaction, BrokeredTransaction):
            raise TypeError("Linux invocation requires a BrokeredTransaction")
        apex_domain_id, apex_hostname = _validate_apex_identity(
            apex_domain_id,
            apex_hostname,
        )
        self._authorization.assert_active()
        with self._lock:
            if self._transaction is not None:
                raise RuntimeError("invocation transaction is already bound")
            self._transaction = transaction
            self._rpc_budget = transaction.rpc_budget
            self._apex_domain_id = apex_domain_id
            self._apex_hostname = apex_hostname
        try:
            helper_backend = self._supervisor.helper_factory(
                transaction,
                self._limits.as_dict(),
                self._authorization,
                apex_domain_id,
            )
            helper = InvocationHelperBroker(
                helper_backend,
                deadline=self._deadline,
                budget=transaction.rpc_budget,
                apex_hostname=apex_hostname,
                plan_budget=self._plan_budget,
                on_plan_budget_exhausted=(
                    None if self._plan_budget is None else transaction.seal
                ),
            )
            self._helper = helper
            helper_endpoint = helper.listen(self._ipc / "helper")
            self._helper_endpoint = helper_endpoint
            endpoint = transaction.open_endpoint(self._ipc / "db")
            self._endpoint = endpoint
            self._authorization.assert_active()
            self._spawn()
            self._authorization.assert_active()
            listener = self._listener
            if listener is None:
                raise InvocationFailed("child control listener is unavailable")
            control = self._accept_child_control(listener)
            control.settimeout(self._remaining())
            hello = self._receive_rpc(control)
            if not self._valid_child_hello(hello, control):
                raise InvocationFailed("child control capability is invalid")
            self._control = control
            self._authorization.assert_active()
            self._send(
                control,
                {
                    "ok": True,
                    "db_path": "/run/webarchiver/db/db.sock",
                    "db_token": endpoint.token,
                    "helper_path": "/run/webarchiver/helper/helper.sock",
                    "helper_token": helper_endpoint.token,
                    "apex_domain_id": self._apex_domain_id,
                    "apex_hostname": self._apex_hostname,
                },
            )
            self._authorization.assert_active()
        except BaseException as exc:
            failures: list[BaseException] = [exc]
            cleanup_failures: list[BaseException] = []
            _capture_failure(cleanup_failures, self.close_ingress)
            _capture_failure(cleanup_failures, self.terminate_and_wait)
            failures.extend(cleanup_failures)
            _raise_failures("Site-AI invocation startup failed", failures)

    def load(self) -> object:
        self._command({"op": "load"})
        return self

    def invoke(self, loaded: object, hook: str, ctx: object) -> object:
        if loaded is not self or hook not in {"prepare", "trial"}:
            raise TypeError("invalid lifecycle invocation")
        return self._command(
            {"op": "invoke", "entry": hook, "request": None},
            stage=hook,
        )

    def invoke_router(self, request: Mapping[str, object]) -> object:
        if not isinstance(request, Mapping):
            raise TypeError("router request must be a mapping")
        return self._command(
            {"op": "invoke", "entry": "run", "request": _encode_value(dict(request))},
            stage="run",
        )

    @property
    def network_urls(self) -> tuple[str, ...]:
        """Host-only successful helper URLs observed in the current phase."""

        helper = self._helper
        return () if helper is None else helper.network_urls

    def reset_network_urls(self) -> None:
        helper = self._helper
        if helper is not None:
            helper.reset_network_urls()

    @property
    def diagnostic_trace(self) -> tuple[dict[str, object], ...]:
        """Host-only helper diagnostics; never sent over child control RPC."""

        helper = self._helper
        return () if helper is None else helper.diagnostic_trace

    def set_diagnostic_phase(self, phase: str) -> None:
        helper = self._helper
        if helper is not None:
            helper.set_diagnostic_phase(phase)

    def phase_evidence(self, phase: str) -> HelperPhaseEvidence:
        """Expose only value-free helper counters to host validation."""

        helper = self._helper
        if helper is None:
            raise InvocationFailed("helper phase evidence is unavailable")
        return helper.phase_evidence(phase)

    @property
    def requires_plan_route_evidence(self) -> bool:
        """Production invocations always require helper-owned route proof."""

        return True

    def close_ingress(self) -> None:
        with self._lock:
            self._sealed = True
            transaction = self._transaction
            control, self._control = self._control, None
            listener, self._listener = self._listener, None  # type: ignore[assignment]
        # Helper admission is sealed before DB admission: durable helper
        # effects are transaction-bound and must not start while ctx.db is
        # being closed underneath them.
        failures: list[BaseException] = []
        helper = getattr(self, "_helper", None)
        if helper is not None:
            _capture_failure(failures, helper.seal)
        if transaction is not None:
            _capture_failure(failures, transaction.seal)
        _close_socket(listener)
        if control is not None:
            try:
                control.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            _close_socket(control)
        _raise_failures("Site-AI ingress sealing failed", failures)

    def terminate_and_wait(self) -> None:
        with self._cleanup_lock:
            if self._terminated:
                return
            cleanup_deadline = self._cleanup_deadline()
            failures: list[BaseException] = []
            _capture_failure(failures, self.close_ingress)

            cgroup = self._cgroup
            if cgroup is not None:
                try:
                    cgroup.kill()
                except BaseException as exc:
                    self._record_cleanup_debt("cgroup kill", exc)
                try:
                    cgroup.wait_empty(deadline=cleanup_deadline)
                    self._cgroup_empty = True
                except BaseException as exc:
                    failures.append(exc)

            pid = self._pid
            if pid is not None:
                try:
                    _wait_pid(pid, cleanup_deadline)
                    self._pid = None
                    self._child_reaped = True
                except BaseException as exc:
                    if self._cgroup_empty:
                        self._record_cleanup_debt("dead child reap", exc)
                        self._pid = None
                    else:
                        failures.append(exc)

            output = self._output
            if output is not None:
                try:
                    output.join(cleanup_deadline)
                    self._output = None
                    if output.overflow:
                        failures.append(
                            InvocationFailed("package output exceeds log_bytes")
                        )
                except BaseException as exc:
                    if self._cgroup_empty:
                        self._record_cleanup_debt("dead output drain", exc)
                        self._output = None
                    else:
                        failures.append(exc)

            cgroup = self._cgroup
            if cgroup is not None and self._cgroup_empty:
                try:
                    cgroup.close()
                except BaseException as exc:
                    # An empty cgroup directory is no longer an execution
                    # capability.  Failure to remove its host-side inode is
                    # observable cleanup debt, not an unknown boundary.
                    self._record_cleanup_debt("empty cgroup removal", exc)
                self._cgroup = None

            # An empty invocation cgroup is the execution proof.  Reaping a
            # zombie leader and closing its dead host handles are hygiene, not
            # evidence that authored code can still run.
            self._terminated = self._cgroup_empty
            if not self._terminated and not failures:
                failures.append(InvocationFailed("package child cleanup is incomplete"))
            if failures and not self._terminated:
                self._quarantine(
                    _failure_cause("Site-AI child cleanup failed", failures),
                    failures,
                )
            _raise_failures("Site-AI child cleanup failed", failures)

    def assert_settled(self) -> None:
        with self._cleanup_lock:
            if self._settlement is not None:
                if self._settlement_failure is not None:
                    raise self._settlement_failure
                return
            if not self._terminated or not self._cgroup_empty:
                raise BrokerSettlementError(
                    "child/cgroup cleanup must be proved before settlement"
                )
            transaction = self._transaction
            if transaction is None:
                raise BrokerSettlementError("invocation transaction was never bound")
            cleanup_deadline = self._cleanup_deadline()
            helper = self._helper
            if helper is None:
                raise BrokerSettlementError("invocation helper broker was never bound")
            failures: list[BaseException] = []
            helper_proof = None
            broker_proof = None
            try:
                helper_proof = helper.prove_settled(
                    timeout=_remaining_until(cleanup_deadline)
                )
            except BaseException as exc:
                failures.append(exc)
            try:
                broker_proof = transaction.assert_settled()
            except BaseException as exc:
                failures.append(exc)
            if helper_proof is not None:
                try:
                    helper.close()
                except BaseException as exc:
                    # Settlement proof already establishes that no helper RPC
                    # or worker remains live.  Closing dead host handles can be
                    # retried by operations tooling without poisoning data.
                    self._record_cleanup_debt("settled helper close", exc)
            else:
                _capture_failure(failures, helper.close)
            if failures and any(
                _contains_failure(failure, ExecutionBoundaryUnknown)
                for failure in failures
            ):
                self._quarantine(
                    _failure_cause(
                        "Site-AI helper/broker settlement failed",
                        failures,
                    ),
                    failures,
                )
            _raise_failures("Site-AI helper/broker settlement failed", failures)
            assert helper_proof is not None and broker_proof is not None
            invocation_failures: list[BaseException] = []
            if not helper_proof.committable:
                if helper_proof.clean_budget_terminal:
                    invocation_failures.append(
                        PlanInvocationBudgetExhausted(
                            "plan invocation budget is exhausted"
                        )
                    )
                else:
                    invocation_failures.append(
                        HelperSettlementError(
                            "helper work completed without a committable boundary"
                        )
                    )
            if not broker_proof.committable:
                invocation_failures.append(
                    TransactionNotCommittable(
                        "database work completed without a committable boundary"
                    )
                )
            try:
                _remove_invocation_root(
                    self._root,
                    expected_parent=self._supervisor.state_root,
                )
            except BaseException as exc:
                # The child, helper RPC, broker ingress and DB backend have all
                # been proved gone at this point.  A stale private directory is
                # cleanup debt, not a live execution boundary.
                self._record_cleanup_debt("invocation root removal", exc)
            self._settlement = InvocationSettlementProof(
                cgroup_empty=self._cgroup_empty,
                child_reaped=self._child_reaped,
                broker_id=broker_proof.broker_id,
                db_backend_pid=broker_proof.db_backend_pid,
                helper_broker_id=helper_proof.broker_id,
                helper_backend_id=helper_proof.backend_id,
                plan_budget_exhausted=helper_proof.clean_budget_terminal,
                cleanup_debt=self.cleanup_debt,
            )
            if invocation_failures:
                self._settlement_failure = _failure_cause(
                    "Site-AI invocation must roll back",
                    invocation_failures,
                )
            _raise_failures(
                "Site-AI invocation must roll back",
                invocation_failures,
            )

    @property
    def settlement_proof(self) -> InvocationSettlementProof | None:
        return self._settlement

    @property
    def cleanup_debt(self) -> tuple[str, ...]:
        return tuple(getattr(self, "_cleanup_debt", ()))

    def _spawn(self) -> None:
        self._authorization.assert_active()
        limits = self._limits
        cgroup = (
            current_invocation_resources()
            .controller("package-")
            .create(
                self._id,
                memory_bytes=limits.memory_bytes,
                pids=limits.pids,
            )
        )
        self._cgroup = cgroup
        self._cgroup_empty = False
        descriptors: set[int] = set()
        try:
            stdout_read, stdout_write = os.pipe()
            descriptors.update((stdout_read, stdout_write))
            stderr_read, stderr_write = os.pipe()
            descriptors.update((stderr_read, stderr_write))
            gate_read, gate_write = os.pipe()
            descriptors.update((gate_read, gate_write))

            self._output = _OutputDrain(
                (stdout_read, stderr_read),
                limits.log_bytes,
            )
            descriptors.difference_update((stdout_read, stderr_read))

            gate_descriptor = _shell_gate_descriptor(
                stdout_read,
                stdout_write,
                stderr_read,
                stderr_write,
                gate_read,
                gate_write,
            )
            argv = self._sandbox_argv()
            shell_argv = (
                "/bin/sh",
                "-c",
                _shell_gate_command(gate_descriptor),
                "site-ai-launcher",
                *argv,
            )
            file_actions = (
                (os.POSIX_SPAWN_DUP2, gate_read, gate_descriptor),
                (os.POSIX_SPAWN_DUP2, stdout_write, 1),
                (os.POSIX_SPAWN_DUP2, stderr_write, 2),
                (os.POSIX_SPAWN_CLOSE, gate_read),
                (os.POSIX_SPAWN_CLOSE, gate_write),
                (os.POSIX_SPAWN_CLOSE, stdout_read),
                (os.POSIX_SPAWN_CLOSE, stdout_write),
                (os.POSIX_SPAWN_CLOSE, stderr_read),
                (os.POSIX_SPAWN_CLOSE, stderr_write),
            )
            pid = os.posix_spawn(
                "/bin/sh",
                shell_argv,
                {},
                file_actions=file_actions,
            )
            self._pid = pid
            self._child_reaped = False
            cgroup.attach(pid)
            self._authorization.assert_active()
            os.write(gate_write, b"go\n")
        except BaseException:
            if self._pid is not None:
                try:
                    os.kill(self._pid, 9)
                except OSError:
                    pass
            raise
        finally:
            for descriptor in descriptors:
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    def _sandbox_argv(self) -> tuple[str, ...]:
        config = self._supervisor.config
        runner = Path(__file__).with_name("invocation_child.py").resolve(strict=True)
        arguments: list[str] = [
            os.fspath(config.bubblewrap),
            "--unshare-ipc",
            "--unshare-pid",
            "--unshare-uts",
            "--unshare-cgroup-try",
            "--unshare-net",
            "--die-with-parent",
            "--new-session",
            "--clearenv",
            "--hostname",
            "site-ai",
            "--ro-bind",
            "/usr",
            "/usr",
        ]
        for path in config.mask_paths:
            target = os.fspath(path)
            arguments.extend(
                (
                    "--size",
                    "4096",
                    "--tmpfs",
                    target,
                    "--chmod",
                    "0555",
                    target,
                    "--remount-ro",
                    target,
                )
            )
        arguments.extend(
            (
                "--symlink",
                "usr/bin",
                "/bin",
                "--symlink",
                "usr/lib",
                "/lib",
                "--symlink",
                "usr/lib64",
                "/lib64",
                "--dir",
                "/etc",
                "--dir",
                "/run",
                "--dev",
                "/dev",
                "--proc",
                "/proc",
                "--ro-bind",
                os.fspath(self._package),
                "/package",
                "--ro-bind",
                os.fspath(self._ipc),
                "/run/webarchiver",
                "--ro-bind",
                os.fspath(runner),
                "/runner.py",
                "--ro-bind",
                os.fspath(config.privilege_launcher),
                "/privilege-launcher",
                "--size",
                str(self._limits.scratch_bytes),
                "--tmpfs",
                "/scratch",
                "--chmod",
                "1777",
                "/scratch",
                "--chdir",
                "/scratch",
                "--setenv",
                "HOME",
                "/scratch",
                "--setenv",
                "TMPDIR",
                "/scratch",
                "--setenv",
                "PATH",
                "/usr/local/bin:/usr/bin:/bin",
                "--setenv",
                "LANG",
                "C.UTF-8",
                "--setenv",
                "PYTHONDONTWRITEBYTECODE",
                "1",
                "--setenv",
                "PWD",
                "/scratch",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "CAP_SETUID",
                "--cap-add",
                "CAP_SETGID",
                "--cap-add",
                "CAP_SETPCAP",
            )
        )
        # Bind only the small files needed for DNS/TLS; no project, home,
        # credentials, database socket, candidate store, or Git directory.
        for source, destination in (
            ("/etc/hosts", "/etc/hosts"),
            ("/etc/nsswitch.conf", "/etc/nsswitch.conf"),
            ("/etc/resolv.conf", "/etc/resolv.conf"),
            ("/etc/ssl/certs", "/etc/ssl/certs"),
            ("/etc/ld.so.cache", "/etc/ld.so.cache"),
        ):
            path = Path(source)
            if path.exists():
                arguments.extend(
                    [
                        "--ro-bind",
                        os.fspath(path.resolve()),
                        destination,
                    ]
                )
        arguments.extend(
            (
                "/privilege-launcher",
                "--reuid",
                str(config.runtime_uid),
                "--regid",
                str(config.runtime_gid),
                "--clear-groups",
                "--bounding-set=-all",
                "--inh-caps=-all",
                "--ambient-caps=-all",
                "--no-new-privs",
                os.fspath(config.python),
                "-I",
                "/runner.py",
                "--control",
                "/run/webarchiver/control.sock",
                "--token",
                self._control_token,
                "--result-bytes",
                str(self._limits.result_bytes),
                "--rpc-bytes",
                str(self._limits.rpc_bytes),
                "--scratch-bytes",
                str(self._limits.scratch_bytes),
                "--runtime-uid",
                str(config.runtime_uid),
                "--runtime-gid",
                str(config.runtime_gid),
            )
        )
        for path in config.mask_paths:
            arguments.extend(("--masked-path", os.fspath(path)))
        return tuple(arguments)

    def _accept_child_control(self, listener: socket.socket) -> socket.socket:
        while True:
            listener.settimeout(min(0.05, self._remaining()))
            try:
                control, _address = listener.accept()
                return control
            except TimeoutError:
                pid = self._pid
                if pid is None:
                    failure = InvocationStartupUnavailable(
                        "package child disappeared before control handshake"
                    )
                else:
                    try:
                        observed, status = os.waitpid(pid, os.WNOHANG)
                    except ChildProcessError:
                        observed, status = pid, None
                    except InterruptedError:
                        continue
                    if observed != pid:
                        continue
                    self._pid = None
                    self._child_reaped = True
                    output = self._output
                    if output is not None:
                        try:
                            output.join(time.monotonic() + 0.2)
                        except InvocationDeadlineExceeded:
                            pass
                    categories = () if output is None else output.diagnostic_categories
                    suffix = "; child_exit=" + _handshake_exit_category(status)
                    if categories:
                        suffix += "; stderr_categories=" + ",".join(categories)
                    failure = InvocationStartupUnavailable(
                        "package child exited before control handshake" + suffix
                    )
            # Raise outside the polling ``except`` suite so its expected
            # TimeoutError cannot become a misleading diagnostic context.
            raise failure

    def _valid_child_hello(self, value: object, control: socket.socket) -> bool:
        if (
            not isinstance(value, dict)
            or set(value) != {"op", "token", "boundary"}
            or value.get("op") != "hello"
        ):
            return False
        if value.get("token") != self._control_token:
            return False
        boundary = value.get("boundary")
        if not _valid_child_boundary_claim(boundary):
            return False
        try:
            peer = _trusted_child_boundary(control)
            host_network_namespace = _network_namespace_identity(
                Path("/proc/self/ns/net")
            )
        except (OSError, RuntimeError, ValueError):
            return False
        if (
            peer["uid"] != self._supervisor.config.runtime_uid
            or peer["gid"] != self._supervisor.config.runtime_gid
            or peer["network_namespace"] == host_network_namespace
            or any(peer["capabilities"].values())
        ):
            return False
        expected = {
            "uid": self._supervisor.config.runtime_uid,
            "gid": self._supervisor.config.runtime_gid,
            "host_identity": True,
            "system_masks": [
                os.fspath(path) for path in self._supervisor.config.mask_paths
            ],
            "pid_namespace": True,
            "package_read_only": True,
            "scratch_bounded": True,
            "clean_environment": True,
            "clean_fds": True,
            "no_new_privileges": True,
            "network_namespace": peer["network_namespace"],
            "capabilities": peer["capabilities"],
        }
        return boundary == expected

    def _command(self, message: object, *, stage: str | None = None) -> object:
        if stage is not None and (
            type(stage) is not str or stage not in _INVOCATION_STAGES
        ):
            raise ValueError("invocation stage is invalid")
        self._authorization.assert_active()
        control = self._control
        if control is None or self._sealed:
            raise InvocationFailed("package invocation ingress is closed")
        control.settimeout(self._remaining())
        self._send(control, message)
        try:
            response = self._receive_result(control)
        except InvocationFailed as exc:
            budget = getattr(self, "_plan_budget", None)
            if (
                isinstance(exc, InvocationDeadlineExceeded)
                and budget is not None
                and (budget.exhausted or budget.latch_elapsed_if_due())
            ):
                raise PlanInvocationBudgetExhausted(
                    "plan invocation budget is exhausted"
                ) from exc
            output = self._output
            if output is not None:
                try:
                    output.join(time.monotonic() + 0.2)
                except InvocationDeadlineExceeded:
                    pass
                categories = output.diagnostic_categories
            else:
                categories = ()
            inherited_stage = exc.stage if exc.stage is not None else stage
            if categories or inherited_stage is not None:
                suffix = (
                    ""
                    if not categories
                    else f"; stderr_categories={','.join(categories)}"
                )
                raise InvocationFailed(
                    f"{exc}{suffix}",
                    frames=exc.frames,
                    candidate_errors=getattr(exc, "candidate_errors", ()),
                    stage=inherited_stage,
                    error_code=exc.error_code,
                    reason_code=exc.reason_code,
                    database_context=exc.database_context,
                    _feedback_projection=(
                        _with_feedback_stage(
                            exc._model_feedback_projection(),
                            inherited_stage,
                        )
                    ),
                    _feedback_seal=_INVOCATION_FEEDBACK_SEAL,
                ) from exc
            raise
        budget = getattr(self, "_plan_budget", None)
        if budget is not None and (budget.exhausted or budget.latch_elapsed_if_due()):
            # The child response is candidate-controlled.  Once the separate
            # host authority has latched, neither a success nor a fabricated
            # candidate failure can choose the terminal classification.
            raise PlanInvocationBudgetExhausted("plan invocation budget is exhausted")
        self._authorization.assert_active()
        if not isinstance(response, dict) or response.get("ok") is not True:
            error_code, reason_code = _parse_failure_codes(response)
            database_context = _parse_failure_database_context(
                response,
                error_code=error_code,
            )
            if error_code is not None:
                label = "DatabaseRpcError"
                detail = _DATABASE_ERROR_MESSAGES[error_code]
            else:
                # The fixed label/detail stays host-owned for classification.
                # The invocation's own bounded exception chain is validated
                # below and carried separately for repair feedback; the
                # feedback builder scrubs infrastructure coordinates before
                # any of it becomes model-visible.
                label = "PackageError"
                detail = "candidate execution failed"
            frames = _parse_failure_frames(
                response.get("frames") if isinstance(response, dict) else None,
                package_root=self._package,
                package_tree=self._contract.tree,
            )
            candidate_errors = (
                _parse_candidate_exception_chain(
                    response.get("exception_chain")
                    if isinstance(response, dict)
                    else None
                )
                if error_code is None
                else ()
            )
            raise InvocationFailed(
                f"{label}: {detail}",
                frames=frames,
                candidate_errors=candidate_errors,
                stage=stage,
                error_code=error_code,
                reason_code=reason_code,
                database_context=database_context,
                _feedback_projection=_host_feedback_projection(stage),
                _feedback_seal=_INVOCATION_FEEDBACK_SEAL,
            )
        return _decode_value(response.get("value"))

    def _send(self, channel: socket.socket, message: object) -> None:
        payload = json.dumps(
            message,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        budget = self._require_rpc_budget()
        budget.consume(len(payload))
        channel.sendall(_HEADER.pack(len(payload)) + payload)

    def _receive_rpc(self, channel: socket.socket) -> object:
        header = _recv_exact(channel, _HEADER.size)
        (size,) = _HEADER.unpack(header)
        budget = self._require_rpc_budget()
        budget.consume(size)
        payload = _recv_exact(channel, size)
        try:
            return json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvocationFailed("package returned invalid JSON") from exc

    def _receive_result(self, channel: socket.socket) -> object:
        header = _recv_exact(channel, _HEADER.size)
        (size,) = _HEADER.unpack(header)
        self._consume_result_bytes(size)
        payload = _recv_exact(channel, size)
        try:
            return json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvocationFailed("package returned invalid JSON") from exc

    def _consume_result_bytes(self, size: int) -> None:
        self._result_used += size
        if self._result_used > self._limits.result_bytes:
            raise InvocationFailed("package result exceeds result_bytes")

    def _require_rpc_budget(self) -> InvocationRpcBudget:
        budget = self._rpc_budget
        if budget is None:
            raise InvocationFailed("invocation transaction is not bound")
        return budget

    def _remaining(self) -> float:
        effective_deadline = self._deadline
        host_command_deadline = self._host_command_deadline
        if host_command_deadline is not None:
            effective_deadline = min(effective_deadline, host_command_deadline)
        remaining = effective_deadline - time.monotonic()
        if remaining <= 0:
            budget = getattr(self, "_plan_budget", None)
            if budget is not None and (
                budget.exhausted or budget.latch_elapsed_if_due()
            ):
                raise PlanInvocationBudgetExhausted(
                    "plan invocation max_seconds is exhausted"
                )
            raise InvocationDeadlineExceeded("package invocation deadline expired")
        return remaining

    def _cleanup_deadline(self) -> float:
        return time.monotonic() + float(self._supervisor.config.cleanup_seconds)

    def _quarantine(
        self,
        cause: BaseException,
        failures: list[BaseException],
    ) -> None:
        _capture_failure(
            failures,
            lambda: self._authorization.quarantine(cause),
        )

    def _record_cleanup_debt(self, operation: str, error: BaseException) -> None:
        debt = getattr(self, "_cleanup_debt", None)
        if debt is None:
            debt = []
            self._cleanup_debt = debt
        error_kind = type(error).__name__
        debt.append(f"{operation}: {error_kind}")
        _LOGGER.warning(
            "Site-AI cleanup debt; invocation_id=%s operation=%s error_kind=%s",
            getattr(self, "_id", "unknown"),
            operation,
            error_kind,
        )


class BrokerInvocationContextFactory:
    """Bind the broker transaction before any candidate byte is imported."""

    def __call__(
        self,
        *,
        transaction: object,
        invocation: object,
        limits: Mapping[str, object],
        apex_domain_id: int | None = None,
    ) -> InvocationContext:
        if not isinstance(transaction, BrokeredTransaction):
            raise TypeError("production context requires BrokeredTransaction")
        if not isinstance(invocation, LinuxInvocation):
            raise TypeError("production context requires LinuxInvocation")
        del limits
        apex_domain_id, apex_hostname = _resolve_apex_identity(
            transaction,
            apex_domain_id,
        )
        invocation.bind_transaction(
            transaction,
            apex_domain_id=apex_domain_id,
            apex_hostname=apex_hostname,
        )
        # The real ctx exists only in the child.  The parent value is an opaque
        # token retained solely for the lifecycle executor Protocol.
        return InvocationContext(
            value=invocation,
            close=invocation.close_ingress,
            apex_domain_id=apex_domain_id,
            apex_hostname=apex_hostname,
        )


def _validate_apex_identity(
    apex_domain_id: object,
    apex_hostname: object,
) -> tuple[int | None, str | None]:
    """Validate a platform-authenticated apex identity pair."""

    if apex_domain_id is None and apex_hostname is None:
        return None, None
    apex_id = _validate_apex_domain_id(apex_domain_id)
    if (
        not isinstance(apex_hostname, str)
        or not apex_hostname
        or apex_hostname != apex_hostname.strip()
        or len(apex_hostname) > 255
        or any(
            ord(character) < 32 or ord(character) == 127 for character in apex_hostname
        )
    ):
        raise ValueError("apex_hostname must be a bounded non-empty hostname")
    return apex_id, apex_hostname


def _validate_apex_domain_id(value: object) -> int:
    if type(value) is not int or not -(1 << 31) <= value <= (1 << 31) - 1:
        raise ValueError("apex_domain_id must be a PostgreSQL INTEGER")
    return value


def _parse_failure_codes(value: object) -> tuple[str | None, str | None]:
    """Accept only fixed value-free database diagnostic categories."""

    if type(value) is not dict:
        return None, None
    error_code = value.get("error_code")
    if type(error_code) is not str or error_code not in _DATABASE_ERROR_CODES:
        return None, None
    reason_code = value.get("reason_code")
    if (
        error_code != "sql_rejected"
        or type(reason_code) is not str
        or reason_code not in SQL_POLICY_REASON_CODES
    ):
        reason_code = None
    return error_code, reason_code


def _safe_database_error_kind(value: object) -> bool:
    return bool(type(value) is str and value in _DATABASE_ERROR_KINDS)


def _safe_database_sqlstate(value: object) -> bool:
    return bool(
        type(value) is str
        and (
            value == "unknown"
            or (
                len(value) == 5
                and value.isascii()
                and value.isalnum()
                and value.upper() == value
            )
        )
    )


def _safe_database_diagnostic_integer(value: object) -> bool:
    return bool(type(value) is int and 1 <= value <= _DATABASE_DIAGNOSTIC_INTEGER_MAX)


def _parse_failure_database_context(
    value: object,
    *,
    error_code: str | None,
) -> InvocationDatabaseErrorContext | None:
    """Accept only the broker's fixed database locator from an untrusted child."""

    if type(value) is not dict or error_code != "database_error":
        return None
    raw = value.get("database")
    if type(raw) is not dict:
        return None
    required = {"origin", "error_kind", "sqlstate", "call_index"}
    if set(raw) not in (required, required | {"server_statement_position"}):
        return None
    try:
        return InvocationDatabaseErrorContext(
            origin=raw["origin"],
            error_kind=raw["error_kind"],
            sqlstate=raw["sqlstate"],
            call_index=raw["call_index"],
            server_statement_position=raw.get("server_statement_position"),
        )
    except (TypeError, ValueError):
        return None


def _parse_failure_frames(
    value: object,
    *,
    package_root: Path,
    package_tree: PackageTree,
) -> tuple[InvocationFailureFrame, ...]:
    """Validate the untrusted child frames against the frozen package tree."""

    try:
        if type(value) is not list or not 1 <= len(value) <= 3:
            return ()
        frames: list[InvocationFailureFrame] = []
        for raw in value:
            if type(raw) is not dict or set(raw) != {
                "role",
                "path",
                "line",
                "function",
            }:
                return ()
            relative = _supervisor_package_python_path(
                raw["path"],
                package_root=package_root,
                package_tree=package_tree,
            )
            line = raw["line"]
            function = raw["function"]
            role = raw["role"]
            if (
                relative is None
                or type(line) is not int
                or not 1 <= line <= 2_147_483_647
                or not _safe_location_function(function)
                or role not in _FAILURE_FRAME_ROLES
            ):
                return ()
            frames.append(InvocationFailureFrame(role, relative, line, function))
        result = tuple(frames)
        roles = tuple(frame.role for frame in result)
        if roles not in _FAILURE_FRAME_ROLE_SEQUENCES - {()}:
            return ()
        identities = {(frame.path, frame.line, frame.function) for frame in result}
        return result if len(identities) == len(result) else ()
    except (OSError, TypeError, ValueError, UnicodeError):
        return ()


def _parse_candidate_exception_chain(
    value: object,
) -> tuple[InvocationCandidateError, ...]:
    """Validate the untrusted child exception chain into bounded entries."""

    try:
        if type(value) is not list or not 1 <= len(value) <= _CANDIDATE_ERROR_LIMIT:
            return ()
        entries: list[InvocationCandidateError] = []
        for raw in value:
            if type(raw) is not dict or not {"type"} <= set(raw) <= {
                "type",
                "message",
            }:
                return ()
            entries.append(
                InvocationCandidateError(
                    raw["type"],
                    raw.get("message", ""),
                )
            )
        return tuple(entries)
    except (TypeError, ValueError):
        return ()


def _supervisor_package_python_path(
    value: object,
    *,
    package_root: Path,
    package_tree: PackageTree,
) -> str | None:
    relative = _canonical_location_path(value)
    if relative is None or package_tree.get(relative) is None:
        return None
    path = PurePosixPath(relative)
    root = Path(package_root)
    if not root.is_absolute():
        return None
    if not _plain_package_python_file(root, path):
        return None
    return relative


def _canonical_location_path(value: object) -> str | None:
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or not _bounded_printable_utf8(value, _LOCATION_PATH_BYTES)
    ):
        return None
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
        or path.suffix != ".py"
    ):
        return None
    return value


def _plain_package_python_file(root: Path, path: PurePosixPath) -> bool:
    metadata = os.lstat(root)
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        return False
    current = root
    for part in path.parts[:-1]:
        current = current / part
        metadata = os.lstat(current)
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            return False
    metadata = os.lstat(current / path.parts[-1])
    return not stat.S_ISLNK(metadata.st_mode) and stat.S_ISREG(metadata.st_mode)


def _safe_location_function(value: object) -> bool:
    return (
        isinstance(value, str)
        and _bounded_printable_utf8(value, _LOCATION_FUNCTION_BYTES)
        and (value.isidentifier() or value in _LOCATION_FUNCTION_NAMES)
    )


def _bounded_printable_utf8(value: str, limit: int) -> bool:
    if not value or not all(character.isprintable() for character in value):
        return False
    try:
        return len(value.encode("utf-8")) <= limit
    except UnicodeEncodeError:
        return False


def _resolve_apex_identity(
    transaction: BrokeredTransaction,
    apex_domain_id: int | None,
) -> tuple[int | None, str | None]:
    """Resolve hostname from the fenced project row, never from candidate input."""

    if apex_domain_id is None:
        return None, None
    apex_id = _validate_apex_domain_id(apex_domain_id)
    result = transaction.control_execute(
        "SELECT apex_hostname FROM ONLY public.apex_domains "
        "WHERE id = %s",
        (apex_id,),
        max_rows=1,
    )
    rows = getattr(result, "rows", None)
    if not isinstance(rows, tuple) or len(rows) != 1:
        raise InvocationFailed("apex identity is unavailable")
    row = rows[0]
    if not isinstance(row, tuple) or len(row) != 1:
        raise InvocationFailed("apex identity is invalid")
    _apex_id, hostname = _validate_apex_identity(apex_id, row[0])
    return _apex_id, hostname


def _validate_mask_path(path: Path) -> None:
    requested = Path(os.path.abspath(os.fspath(path.expanduser())))
    if requested != path:
        raise IsolationUnavailable("sandbox mask path must be canonical and absolute")
    try:
        resolved = requested.resolve(strict=True)
    except OSError as exc:
        raise IsolationUnavailable(f"sandbox mask path is unavailable: {path}") from exc
    if resolved != requested or requested.is_symlink():
        raise IsolationUnavailable("sandbox mask path must be symlink-free")
    if not requested.is_dir():
        raise IsolationUnavailable("sandbox mask path must be a directory")
    if requested == _MOUNTED_SYSTEM_ROOT or not requested.is_relative_to(
        _MOUNTED_SYSTEM_ROOT
    ):
        raise IsolationUnavailable(
            "sandbox mask path must be below the mounted /usr tree"
        )


def _materialize_tree(tree: PackageTree, root: Path) -> None:
    root.mkdir(mode=0o700)
    for entry in tree.entries:
        target = root.joinpath(*entry.path.split("/"))
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0),
            0o555 if entry.executable else 0o444,
        )
        try:
            view = memoryview(entry.data)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short package snapshot write")
                view = view[written:]
            os.fchmod(descriptor, 0o555 if entry.executable else 0o444)
        finally:
            os.close(descriptor)
    directories = [path for path in root.rglob("*") if path.is_dir()]
    for directory in sorted(
        directories, key=lambda value: len(value.parts), reverse=True
    ):
        directory.chmod(0o555)
    root.chmod(0o555)


def _recv_exact(channel: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        try:
            chunk = channel.recv(remaining)
        except TimeoutError as exc:
            raise InvocationDeadlineExceeded(
                "package control response timed out"
            ) from exc
        if not chunk:
            raise InvocationFailed("package control channel closed unexpectedly")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _wait_pid(pid: int, deadline: float) -> None:
    while True:
        try:
            observed, _status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return
        except InterruptedError:
            continue
        if observed == pid:
            return
        if time.monotonic() >= deadline:
            raise InvocationDeadlineExceeded("package launcher was not reaped")
        time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))


def _capture_failure(
    failures: list[BaseException],
    operation: Any,
) -> None:
    try:
        operation()
    except BaseException as exc:
        failures.append(exc)


def _raise_failures(message: str, failures: list[BaseException]) -> None:
    if not failures:
        return
    if len(failures) == 1:
        failure = failures[0]
        raise failure.with_traceback(failure.__traceback__)
    if all(isinstance(failure, Exception) for failure in failures):
        raise ExceptionGroup(
            message,
            [failure for failure in failures if isinstance(failure, Exception)],
        )
    raise BaseExceptionGroup(message, failures)


def _failure_cause(
    message: str,
    failures: list[BaseException],
) -> BaseException:
    if len(failures) == 1:
        return failures[0]
    if all(isinstance(failure, Exception) for failure in failures):
        return ExceptionGroup(
            message,
            [failure for failure in failures if isinstance(failure, Exception)],
        )
    return BaseExceptionGroup(message, list(failures))


def _contains_failure(
    failure: BaseException,
    expected: type[BaseException],
) -> bool:
    pending = [failure]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, expected):
            return True
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        elif not current.__suppress_context__ and current.__context__ is not None:
            pending.append(current.__context__)
    return False


def _remaining_until(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())


def _shell_gate_descriptor(*occupied: int) -> int:
    """Choose a single-digit fd accepted by every supported ``/bin/sh``."""

    unavailable = set(occupied)
    for descriptor in range(3, 10):
        if descriptor not in unavailable:
            return descriptor
    raise IsolationUnavailable("package shell gate has no safe descriptor")


def _shell_gate_command(descriptor: int) -> str:
    if descriptor not in range(3, 10):
        raise IsolationUnavailable("package shell gate descriptor is invalid")
    return (
        f"IFS= read -r _site_ai_gate <&{descriptor} || exit 125; "
        '[ "$_site_ai_gate" = go ] || exit 125; '
        f'exec {descriptor}<&-; exec "$@"'
    )


def _handshake_exit_category(status: int | None) -> str:
    """Reduce waitpid status to a bounded, non-sensitive startup category."""

    if status is None:
        return "status_unavailable"
    if os.WIFEXITED(status):
        code = os.WEXITSTATUS(status)
        if code == 125:
            return "gate_rejected"
        return "exit_zero" if code == 0 else "exit_nonzero"
    if os.WIFSIGNALED(status):
        return "sigkill" if os.WTERMSIG(status) == signal.SIGKILL else "signaled"
    return "status_unavailable"


def _trusted_child_boundary(control: socket.socket) -> dict[str, object]:
    """Read kernel-owned identity and boundary state for the connected peer."""

    credentials = control.getsockopt(
        socket.SOL_SOCKET,
        socket.SO_PEERCRED,
        _PEER_CREDENTIALS.size,
    )
    if len(credentials) != _PEER_CREDENTIALS.size:
        raise RuntimeError("package child peer credentials are unavailable")
    pid, uid, gid = _PEER_CREDENTIALS.unpack(credentials)
    if pid <= 0 or uid < 0 or gid < 0:
        raise RuntimeError("package child peer credentials are invalid")
    process_root = Path("/proc") / str(pid)
    return {
        "pid": pid,
        "uid": uid,
        "gid": gid,
        "network_namespace": _network_namespace_identity(process_root / "ns/net"),
        "capabilities": _capability_state(process_root / "status"),
    }


def _valid_child_boundary_claim(value: object) -> bool:
    if type(value) is not dict or set(value) != {
        "uid",
        "gid",
        "host_identity",
        "system_masks",
        "pid_namespace",
        "package_read_only",
        "scratch_bounded",
        "clean_environment",
        "clean_fds",
        "no_new_privileges",
        "network_namespace",
        "capabilities",
    }:
        return False
    if type(value.get("uid")) is not int or type(value.get("gid")) is not int:
        return False
    for field in (
        "host_identity",
        "pid_namespace",
        "package_read_only",
        "scratch_bounded",
        "clean_environment",
        "clean_fds",
        "no_new_privileges",
    ):
        if value.get(field) is not True:
            return False
    masks = value.get("system_masks")
    if type(masks) is not list or not all(type(item) is str for item in masks):
        return False
    namespace = value.get("network_namespace")
    if type(namespace) is not dict or set(namespace) != {"device", "inode"}:
        return False
    if any(
        type(namespace.get(field)) is not int or namespace[field] <= 0
        for field in ("device", "inode")
    ):
        return False
    capabilities = value.get("capabilities")
    return bool(
        type(capabilities) is dict
        and set(capabilities) == set(_CAPABILITY_KEYS)
        and all(type(capabilities[key]) is int for key in _CAPABILITY_KEYS)
    )


def _network_namespace_identity(path: Path) -> dict[str, int]:
    status = path.stat()
    if not stat.S_ISREG(status.st_mode) or status.st_dev <= 0 or status.st_ino <= 0:
        raise RuntimeError("package network namespace identity is invalid")
    return {"device": status.st_dev, "inode": status.st_ino}


def _capability_state(path: Path) -> dict[str, int]:
    observed: dict[str, int] = {}
    for line in path.read_text(encoding="ascii").splitlines():
        key, separator, raw = line.partition(":")
        if not separator or key not in _CAPABILITY_KEYS:
            continue
        value = raw.strip()
        if not value or any(
            character not in "0123456789abcdefABCDEF" for character in value
        ):
            raise RuntimeError("package capability state is invalid")
        observed[key] = int(value, 16)
    if set(observed) != set(_CAPABILITY_KEYS):
        raise RuntimeError("package capability state is unavailable")
    return observed


def _output_diagnostic_categories(chunk: bytes) -> set[str]:
    text = chunk.decode("utf-8", errors="ignore").casefold()
    markers = {
        "bad_fd": ("bad fd", "bad file descriptor"),
        "boundary": ("_verify_boundary", "sandbox ", "boundary"),
        "boundary_capabilities": (
            "capability state",
            "capability sets",
            "no_new_privs",
        ),
        "boundary_environment": ("environment differs",),
        "boundary_fds": ("undeclared file descriptor",),
        "boundary_identity": (
            "runtime identity",
            "supplementary groups",
            "identity is remapped",
            "identity map",
        ),
        "boundary_package_mount": (
            "package snapshot mount",
            "package write probe",
            "package snapshot is writable",
        ),
        "boundary_pid_namespace": ("pid namespace",),
        "boundary_scratch": ("scratch tmpfs",),
        "boundary_system_mask": ("system-package mask",),
        "bubblewrap": ("bwrap", "bubblewrap"),
        "connection": ("connect", "control.sock"),
        "attribute_error": ("attributeerror:",),
        "runtime_error": ("runtimeerror:",),
        "type_error": ("typeerror:",),
        "value_error": ("valueerror:",),
        "missing_path": ("no such file", "filenotfounderror"),
        "operation_not_permitted": ("operation not permitted",),
        "permission": ("permission denied", "permissionerror"),
        "python_traceback": ("traceback (most recent call last)",),
    }
    return {
        category
        for category, needles in markers.items()
        if any(needle in text for needle in needles)
    }


def _close_socket(channel: socket.socket | None) -> None:
    if channel is not None:
        try:
            channel.close()
        except OSError:
            pass


def _bind_unix_listener(path: Path) -> socket.socket:
    """Bind below a trusted directory without exposing its full path to AF_UNIX.

    Linux limits a filesystem Unix-socket address to 107 bytes even when the
    backing directory itself is valid.  A procfs descriptor path keeps the
    address short without changing the process-wide working directory; the
    socket inode is still created at ``path`` and remains visible through the
    sandbox's bind mount of that directory.
    """

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    directory_fd = os.open(path.parent, flags)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(f"/proc/self/fd/{directory_fd}/{path.name}")
    except BaseException:
        _close_socket(listener)
        raise
    finally:
        os.close(directory_fd)
    return listener


def _remove_invocation_root(root: Path, *, expected_parent: Path) -> None:
    if root.parent != expected_parent or not root.name or root.is_symlink():
        raise IsolationUnavailable("refusing to remove an unanchored invocation root")
    for path in sorted(
        (item for item in root.rglob("*") if item.is_dir() and not item.is_symlink()),
        key=lambda value: len(value.parts),
        reverse=True,
    ):
        path.chmod(0o700)
    root.chmod(0o700)
    shutil.rmtree(root)


__all__ = [
    "BrokerInvocationContextFactory",
    "InvocationDatabaseErrorContext",
    "InvocationDeadlineExceeded",
    "InvocationFailureFrame",
    "InvocationFailed",
    "InvocationFeedbackProjection",
    "InvocationLimits",
    "InvocationSettlementProof",
    "InvocationStartupUnavailable",
    "IsolationUnavailable",
    "LinuxInvocation",
    "LinuxInvocationSupervisor",
    "LinuxIsolationConfig",
    "invocation_feedback_projection",
]
