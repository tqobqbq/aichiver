from __future__ import annotations

import argparse
import base64
import copy
from contextlib import contextmanager, nullcontext
import fcntl
import gc
import hashlib
import hmac
import json
import math
import os
import re
import select
import secrets
import signal
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

# This entrypoint deliberately imports a large production surface.  Protect the
# source tree even when an operator forgets ``python -B``; the environment
# binding below carries the same policy into every child process.
sys.dont_write_bytecode = True
sys.pycache_prefix = None
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ.pop("PYTHONPYCACHEPREFIX", None)


HARNESS_PATH = Path(__file__).resolve()
REPO_ROOT = HARNESS_PATH.parents[1]
SOURCE_ROOT = REPO_ROOT / "src"
for _root in (str(SOURCE_ROOT), str(REPO_ROOT)):
    while _root in sys.path:
        sys.path.remove(_root)
sys.path[:0] = [str(SOURCE_ROOT), str(REPO_ROOT)]

from webarchiver.site_ai.authoring_audit_contract import (
    project_sealed_authoring_audit,
)
from webarchiver.site_ai.authoring_tool_contract import (
    AUTHORING_CLOSURE_AUDIT_PROFILE,
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE,
    AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE,
    SITE_AI_GENERATION_BUDGET_PROFILE_ENV,
    SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY,
)
from webarchiver.site_ai.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    CandidateVisibilityAttestationError,
    require_candidate_visibility_attestation,
)
from webarchiver.site_ai.tool_catalog import BUILD_DIRECT_PATH_TOOL_NAMES

PROFILE = "webarchiver-site-ai-real-generation-v1"
TARGET_APEX = "www.pixiv.net"
TARGET_SUBJECT = "マリア様がみてる"
TARGET_ENTRY_URLS = (
    "https://www.pixiv.net/tags/マリア様がみてる/novels",
    "https://www.pixiv.net/tags/マリア様がみてる/manga",
    "https://www.pixiv.net/tags/マリア様がみてる/illustrations",
)
PROXY_URL = "http://127.0.0.1:20171"
CGROUP_ROOT = Path("/sys/fs/cgroup/webarchiver-site-ai-eval")
ROUND_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}\Z")
_UNIX_SOCKET_SAFE_PATH_BYTES = 104
_LOGICAL_TURN_TIMEOUT_MAX_SECONDS = 5_400
_INITIAL_EXPERIMENT_MODEL = "gpt-5.6-luna"
_INITIAL_EXPERIMENT_EFFORT = "max"
_MATRIX_MODEL_ORDER = (
    "gpt-5.6-luna",
    "gpt-5.6-terra",
    "gpt-5.6-sol",
)
_MATRIX_EFFORT_ORDER = (
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
    "ultra",
)
_MATRIX_MODELS = frozenset(_MATRIX_MODEL_ORDER)
_MATRIX_EFFORTS = frozenset(_MATRIX_EFFORT_ORDER)
_MATRIX_ROUND_PREFIX_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,12}[a-z0-9])?\Z")
_MATRIX_RESULT_PROFILE = "webarchiver-site-ai-matrix-result-v2"
_MATRIX_BASELINE_PROFILE = "webarchiver-site-ai-matrix-input-baseline-v3"
_MATRIX_SUMMARY_PROFILE = "webarchiver-site-ai-matrix-summary-v3"
_MATRIX_CODEX_INHERITANCE_PROFILE = "webarchiver-matrix-codex-inheritance-v2"
_MATRIX_RECEIPT_DIGEST_ENCODING = "canonical_pretty_json_ascii_lf_v1"
_MATRIX_COMPARISON_SCOPE = "one_shot_descriptive"
_MATRIX_COST_SCOPE = "token_time_tool_proxies_only"
_MATRIX_TRANSPORT_SCOPE = "inherited_local_codex_provider_transport"
_MATRIX_BASELINE_MAX_BYTES = 16 * 1024
_MATRIX_RESULT_MAX_BYTES = 32 * 1024
_MATRIX_SUMMARY_MAX_BYTES = 1024 * 1024
_MATRIX_NORMAL_FAILURE_CLASSIFICATIONS = frozenset(
    {
        "timeout",
        "validation_no_progress",
        "validation_revision_stopped",
        "dynamic_candidate_failure",
    }
)
_MATRIX_INFRASTRUCTURE_FAILURE_CLASSIFICATIONS = frozenset(
    {
        "database_cleanup_failure",
        "budget_exhausted",
        "host_failure",
        "host_integrity_error",
        "invalid_control_envelope",
        "invalid_session_identity",
        "model_visible_leakage",
        "preflight_binding_failure",
        "provider_stall",
        "readiness_failure",
        "reference_attestation_failure",
        "report_finalization_failure",
        "transport_error",
        "unclassified_failure",
        "unknown",
        "workflow_infrastructure",
    }
)
_MATRIX_ACCEPTANCE_CHECK_NAMES = (
    "production_runtime",
    "target_coverage",
    "qualification_plan_probes",
    "durable_content",
    "fetch_time",
)
_MATRIX_ACCEPTANCE_OBSERVATION_NAMES = (
    "target_count",
    "targets_exercised",
    "new_table_count",
    "saved_row_count",
    "artifact_count",
    "capture_count",
    "crawl_plan_count",
)
_MATRIX_ACCEPTANCE_CONTINUABLE_OUTCOMES = frozenset(
    {"qualified", "candidate_not_qualified", "candidate_failure"}
)
_MATRIX_ACCEPTANCE_INFRASTRUCTURE_OUTCOMES = frozenset(
    {"platform_failure", "cleanup_failure", "measurement_integrity_failure"}
)
# A serialized receipt is not an authority boundary: any process running as
# the benchmark user could copy or forge one.  Matrix admission is therefore
# process-local and receives a private, one-use capability directly from
# qualified disposable acceptance.
# Keep the retired name only so it can be scrubbed before any child starts.
_RETIRED_MATRIX_UNLOCK_RECEIPT_ENV = "WEBARCHIVER_SITE_AI_MATRIX_UNLOCK_RECEIPT"
_RESOLVER_WORKER_HEARTBEAT_INTERVAL_SECONDS = 15.0
_RESOLVER_WORKER_IDLE_TIMEOUT_SECONDS = 60.0
_ROUND_METRIC_COUNTER_MAX = 10**18
_ROUND_METRIC_KEY_LIMIT = 256
_ROUND_METRIC_ATTEMPT_LIMIT = 256
_ROUND_REVISION_ADMISSION_HISTORY_LIMIT = 64
_RESOLVER_WORKER_MAX_BYTES = 64 * 1024 * 1024
_WORKFLOW_REPORT_MARKER = object()
_WORKFLOW_FAILURE_PROFILE = "webarchiver-site-ai-workflow-failure-v1"
# A repair turn needs enough room to read the bounded host feedback, make one
# focused edit, and run static validation.  These are admission floors, not
# extra spend: the normal cumulative limits remain authoritative.  The values
# are deliberately small and site-neutral; they prevent a doomed fresh model
# call while leaving the initial authoring turn untouched.
_REVISION_ADMISSION_FLOORS: dict[str, int | float] = {
    "wall_seconds": 120.0,
    "tool_calls": 8,
    "exec_attempts": 8,
    "total_tokens": 40_000,
    "uncached_tokens": 40_000,
}
_PREFLIGHT_FETCH_ERROR_CODES = frozenset(
    {
        "fetch_route_unavailable",
        "global_rate_limit_unavailable",
        "invalid_transport",
        "invalid_url",
        "live_exploration_disabled",
        "network_target_blocked",
        "rate_limited",
        "unknown_fetch_route",
    }
)
_PREFLIGHT_FETCH_REASON_CODES = frozenset(
    {
        "cooldown",
        "dead",
        "deleted",
        "disabled",
        "dns_resolution_failed",
        "no_available_endpoints",
        "non_public_target",
        "pool_disabled",
    }
)
# Only failure to obtain a DNS observation is transient.  A completed
# observation proving that any answer is non-public is a security decision,
# not a condition that a second request may reinterpret in the same preflight.
_PREFLIGHT_RETRY_REASONS = frozenset({"dns_resolution_failed"})
_PREFLIGHT_RECEIPT_PROFILE = "webarchiver-site-ai-preflight-receipt-binding-v1"
_PREFLIGHT_RECEIPT_MAX_BYTES = 256 * 1024
_PREFLIGHT_RECEIPT_MAX_FILES = 2_001
_PREFLIGHT_RECEIPT_MAX_CONTENT_BYTES = 32 * 1024 * 1024
_HARNESS_MAX_BYTES = 1024 * 1024
_RESOLVER_CONFIG_SECTION_NAME = "resolver_config_generation"
_RESOLVER_OBSERVATION_SECTION_NAME = "resolver_observation"
_RESOLVER_CLEANUP_SECTION_NAME = "resolver_cleanup"


class _ResolverWorkerError(RuntimeError):
    pass


def _write_resolver_worker_frame(sock: socket.socket, value: object) -> None:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if not payload or len(payload) > _RESOLVER_WORKER_MAX_BYTES:
        raise _ResolverWorkerError("resolver worker response is invalid")
    sock.sendall(len(payload).to_bytes(8, "big") + payload)


def _write_resolver_worker_message(sock: socket.socket, value: object) -> None:
    _write_resolver_worker_frame(sock, value)


def _read_resolver_worker_frame(
    sock: socket.socket,
    buffer: bytearray,
) -> tuple[object | None, bool]:
    """Read available bytes and return one complete length-prefixed frame."""

    def pop_frame() -> object | None:
        if len(buffer) < 8:
            return None
        size = int.from_bytes(buffer[:8], "big")
        if size <= 0 or size > _RESOLVER_WORKER_MAX_BYTES:
            raise _ResolverWorkerError("resolver worker response is oversized")
        if len(buffer) < size + 8:
            return None
        payload = bytes(buffer[8 : size + 8])
        del buffer[: size + 8]
        try:
            return json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
                parse_float=_parse_finite_json_float,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
            raise _ResolverWorkerError("resolver worker response is invalid") from None

    value = pop_frame()
    if value is not None:
        return value, False
    try:
        chunk = sock.recv(64 * 1024)
    except BlockingIOError:
        return None, False
    if not chunk:
        return None, True
    buffer.extend(chunk)
    if len(buffer) > _RESOLVER_WORKER_MAX_BYTES + 8:
        raise _ResolverWorkerError("resolver worker response is oversized")
    return pop_frame(), False


def _read_resolver_worker_message(sock: socket.socket) -> object:
    """Read one terminal frame, resetting the idle deadline on heartbeats."""

    sock.setblocking(False)
    buffer = bytearray()
    terminal: object | None = None
    deadline = time.monotonic() + _RESOLVER_WORKER_IDLE_TIMEOUT_SECONDS
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _ResolverWorkerError("resolver worker heartbeat timed out")
        readable, _, _ = select.select((sock,), (), (), remaining)
        if not readable:
            raise _ResolverWorkerError("resolver worker heartbeat timed out")
        while True:
            value, eof = _read_resolver_worker_frame(sock, buffer)
            if value is None:
                break
            deadline = time.monotonic() + _RESOLVER_WORKER_IDLE_TIMEOUT_SECONDS
            if value == {"kind": "heartbeat"}:
                if terminal is not None:
                    raise _ResolverWorkerError(
                        "resolver worker response had trailing data"
                    )
                continue
            if terminal is not None:
                raise _ResolverWorkerError("resolver worker response had trailing data")
            terminal = value
        if eof:
            if buffer:
                raise _ResolverWorkerError("resolver worker response was truncated")
            if terminal is None:
                raise _ResolverWorkerError("resolver worker response was truncated")
            return terminal


def _wait_resolver_worker(pid: int) -> int:
    while True:
        try:
            observed, status = os.waitpid(pid, 0)
        except InterruptedError:
            continue
        if observed != pid:
            raise _ResolverWorkerError("resolver worker identity changed")
        return status


def _terminate_resolver_worker(pid: int) -> int:
    """Kill and reap only the direct child owned by this invocation."""

    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as exc:
        raise _ResolverWorkerError("resolver worker could not be terminated") from exc
    return _wait_resolver_worker(pid)


def _wait_resolver_worker_after_message(pid: int) -> int:
    """Bound the post-message restoration/exit phase independently of LLM time."""

    deadline = time.monotonic() + _RESOLVER_WORKER_IDLE_TIMEOUT_SECONDS
    while True:
        try:
            observed, status = os.waitpid(pid, os.WNOHANG)
        except InterruptedError:
            continue
        if observed == pid:
            return status
        if observed != 0:
            raise _ResolverWorkerError("resolver worker identity changed")
        if time.monotonic() >= deadline:
            _terminate_resolver_worker(pid)
            raise _ResolverWorkerError("resolver worker exit timed out")
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))


def _json(value: object, *, pretty: bool = False) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        indent=2 if pretty else None,
        separators=None if pretty else (",", ":"),
        default=str,
    )


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (_json(value, pretty=True) + "\n").encode("utf-8")
    descriptor, raw = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(raw)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _quote_ident(value: str) -> str:
    if re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value) is None:
        raise ValueError("unsafe PostgreSQL identifier")
    return '"' + value.replace('"', '""') + '"'


def _quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _run_psql(sql: str, *, database: str = "postgres") -> str:
    completed = subprocess.run(
        [
            "sudo",
            "-u",
            "postgres",
            "psql",
            "--no-psqlrc",
            "--quiet",
            "--tuples-only",
            "--no-align",
            "--set",
            "ON_ERROR_STOP=1",
            "--dbname",
            database,
        ],
        input=sql,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            "PostgreSQL administrator command failed: " + completed.stderr.strip()[:500]
        )
    return completed.stdout


@dataclass(frozen=True, slots=True)
class DatabaseFixture:
    name: str
    owner: str
    app: str
    data: str
    control: str
    app_password: str
    data_password: str
    control_password: str

    @classmethod
    def allocate(cls) -> "DatabaseFixture":
        suffix = secrets.token_hex(6)
        return cls(
            name=f"wa_eval_{suffix}",
            owner=f"wa_owner_{suffix}",
            app=f"wa_app_{suffix}",
            data=f"wa_data_{suffix}",
            control=f"wa_control_{suffix}",
            app_password=secrets.token_hex(24),
            data_password=secrets.token_hex(24),
            control_password=secrets.token_hex(24),
        )

    def url(self, role: str, password: str) -> str:
        return f"postgresql+psycopg://{role}:{password}" f"@127.0.0.1:5432/{self.name}"

    @property
    def app_url(self) -> str:
        return self.url(self.app, self.app_password)

    @property
    def data_url(self) -> str:
        return self.url(self.data, self.data_password)

    @property
    def control_url(self) -> str:
        return self.url(self.control, self.control_password)

    def provision(self) -> None:
        owner = _quote_ident(self.owner)
        app = _quote_ident(self.app)
        data = _quote_ident(self.data)
        control = _quote_ident(self.control)
        database = _quote_ident(self.name)
        _run_psql(
            f"CREATE ROLE {owner} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            "NOREPLICATION NOBYPASSRLS;\n"
            f"CREATE ROLE {app} LOGIN INHERIT PASSWORD {_quote_literal(self.app_password)} "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;\n"
            f"CREATE ROLE {data} LOGIN INHERIT PASSWORD {_quote_literal(self.data_password)} "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;\n"
            f"CREATE ROLE {control} LOGIN INHERIT PASSWORD {_quote_literal(self.control_password)} "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;\n"
            f"GRANT {owner} TO {app}, {data};\n"
            f"GRANT pg_monitor, pg_signal_backend TO {control};\n"
            f"CREATE DATABASE {database} OWNER {owner};\n"
            f"REVOKE ALL ON DATABASE {database} FROM PUBLIC;\n"
            f"GRANT CONNECT ON DATABASE {database} TO {app}, {data}, {control};\n"
        )
        _run_psql(
            f"ALTER SCHEMA public OWNER TO {owner};\n"
            "REVOKE ALL ON SCHEMA public FROM PUBLIC;\n"
            f"GRANT USAGE, CREATE ON SCHEMA public TO {owner};\n"
            f"CREATE SCHEMA webarchiver_control AUTHORIZATION {control};\n"
            "REVOKE ALL ON SCHEMA webarchiver_control FROM PUBLIC;\n"
            f"SET ROLE {control};\n"
            "CREATE TABLE webarchiver_control.execution_gate ("
            "id smallint PRIMARY KEY CHECK (id = 1),"
            "poisoned boolean NOT NULL,"
            "epoch bigint NOT NULL CHECK (epoch > 0));\n"
            "REVOKE ALL ON TABLE webarchiver_control.execution_gate FROM PUBLIC;\n"
            "INSERT INTO webarchiver_control.execution_gate (id, poisoned, epoch) "
            "VALUES (1, false, 1);\n"
            "RESET ROLE;\n",
            database=self.name,
        )

    def cleanup(self) -> dict[str, object]:
        roles = (self.owner, self.app, self.data, self.control)
        _run_psql(
            f"DROP DATABASE IF EXISTS {_quote_ident(self.name)} WITH (FORCE);\n"
            "DROP ROLE IF EXISTS "
            + ", ".join(_quote_ident(role) for role in roles)
            + ";\n"
        )
        observed = [
            line.strip()
            for line in _run_psql(
                "SELECT "
                f"(SELECT count(*) FROM pg_database WHERE datname = {_quote_literal(self.name)}), "
                "(SELECT count(*) FROM pg_roles WHERE rolname IN ("
                + ", ".join(_quote_literal(role) for role in roles)
                + "));\n"
            ).splitlines()
            if line.strip()
        ]
        if observed != ["0|0"]:
            raise RuntimeError("evaluation database cleanup verification failed")
        return {
            "profile": "webarchiver-site-ai-database-cleanup-v1",
            "status": "ready",
            "database_absent": True,
            "roles_absent": True,
            "verified_role_count": len(roles),
        }


@dataclass(frozen=True, slots=True)
class RoundPaths:
    root: Path
    package_store: Path
    agent_runs: Path
    invocation_state: Path
    artifacts: Path
    report_dir: Path

    @classmethod
    def allocate(cls, round_name: str) -> "RoundPaths":
        # The human-readable round belongs in the durable report, not in IPC
        # paths. Linux AF_UNIX paths are short and the invocation adds a UUID
        # plus nested helper/database socket names below this root.
        root = Path(tempfile.mkdtemp(prefix="site-ai-"))
        projected_helper_socket = (
            root / "invocations" / ("0" * 32) / "ipc" / "helper" / "helper.sock"
        )
        if len(os.fsencode(projected_helper_socket)) >= _UNIX_SOCKET_SAFE_PATH_BYTES:
            shutil.rmtree(root, ignore_errors=True)
            raise RuntimeError("evaluation temporary root is too long for AF_UNIX IPC")
        report_dir = REPO_ROOT / ".artifacts" / "site-ai-real-generation" / round_name
        try:
            if report_dir.exists() or report_dir.is_symlink():
                raise FileExistsError(
                    "round report already exists; choose a new --round value"
                )
            report_dir.mkdir(parents=True, exist_ok=False)
        except BaseException:
            shutil.rmtree(root, ignore_errors=True)
            raise
        return cls(
            root=root,
            package_store=root / "package-store",
            agent_runs=root / "agent-runs",
            invocation_state=root / "invocations",
            artifacts=root / "artifacts",
            report_dir=report_dir,
        )


@dataclass(frozen=True, slots=True)
class PreparedReferenceSnapshot:
    root: Path
    sha256: str
    section: dict[str, object]


@dataclass(frozen=True, slots=True)
class PreparedPreflightReceipt:
    round_name: str
    report_sha256: str
    harness_sha256: str
    requested_limits: dict[str, int]
    reference: dict[str, object]
    approved_knowledge: dict[str, object]
    resolver_config_generation: dict[str, object]
    resolver_observation: dict[str, object]

    def report_section(self) -> dict[str, object]:
        return {
            "profile": _PREFLIGHT_RECEIPT_PROFILE,
            "status": "pending",
            "binding": "pending",
            "preflight_round": self.round_name,
            "report_sha256": self.report_sha256,
            "harness_sha256": self.harness_sha256,
        }


_MATRIX_CAPABILITY_ISSUER = object()
_MATRIX_CAPABILITY_LOCK = threading.Lock()
_MATRIX_ORCHESTRATION_CLAIMS: set[tuple[str, str, str, str, str, str]] = set()


class _MatrixUnlockCapability:
    """Opaque authority for exactly one in-process benchmark matrix."""

    __slots__ = ("_nonce",)

    def __init__(self, issuer: object = None, nonce: bytes | None = None) -> None:
        if (
            issuer is not _MATRIX_CAPABILITY_ISSUER
            or type(nonce) is not bytes
            or len(nonce) != 32
        ):
            raise RuntimeError("matrix unlock capability is unavailable")
        self._nonce = nonce

    def __repr__(self) -> str:
        return "<_MatrixUnlockCapability>"

    def __reduce__(self) -> object:
        raise RuntimeError("matrix unlock capability is unavailable")


class _MatrixRoundCapability:
    """Opaque authority for one exact preflight or generation round."""

    __slots__ = ("_nonce",)

    def __init__(self, issuer: object = None, nonce: bytes | None = None) -> None:
        if (
            issuer is not _MATRIX_CAPABILITY_ISSUER
            or type(nonce) is not bytes
            or len(nonce) != 32
        ):
            raise RuntimeError("matrix round capability is unavailable")
        self._nonce = nonce

    def __repr__(self) -> str:
        return "<_MatrixRoundCapability>"

    def __reduce__(self) -> object:
        raise RuntimeError("matrix round capability is unavailable")


@dataclass(frozen=True, slots=True)
class _MatrixBinding:
    generation_report_sha256: str
    harness_sha256: str
    candidate_digest: str
    target_spec_sha256: str
    acceptance_contract_sha256: str
    acceptance_source_set_sha256: str


@dataclass(frozen=True, slots=True)
class _MatrixUnlockState:
    owner_pid: int
    owner_thread: threading.Thread
    nonce: bytes
    binding: _MatrixBinding


@dataclass(frozen=True, slots=True)
class _MatrixRoundState:
    owner_pid: int
    owner_thread: threading.Thread
    nonce: bytes
    binding: _MatrixBinding
    round_name: str
    mode: str
    model: str
    effort: str
    timeout_seconds: int
    preflight_round: str | None


@dataclass(frozen=True, slots=True)
class _MatrixCombinationResult:
    index: int
    model: str
    effort: str
    support_status: str
    preflight_round: str
    run_round: str
    preflight_status: str
    run_status: str
    candidate_outcome: str
    failure_phase: str | None
    failure_classification: str | None
    workflow_status: str | None
    host_validation_retries: int | None
    wall_elapsed_seconds: float
    usage_complete: bool
    telemetry_complete: bool
    model_calls: int
    codex_turns: int
    model_elapsed_seconds: float
    tool_calls: int
    exec_attempts: int
    total_tokens: int
    uncached_tokens: int
    production_smoke: str
    business_oracle: str
    candidate_review: str
    quality_verdict: str
    acceptance_status: str
    acceptance_verdict: str
    acceptance_outcome_classification: str
    acceptance_observations: tuple[tuple[str, int], ...]
    comparison_scope: str
    cost_scope: str
    transport_scope: str
    acceptance_source_set_sha256: str
    samples_per_combination: int
    input_consistency: str


@dataclass(frozen=True, slots=True)
class _MatrixInputFingerprint:
    reference_aggregate_sha256: str
    reference_file_count: int
    reference_bytes: int
    approved_knowledge_aggregate_sha256: str
    approved_knowledge_file_count: int
    approved_knowledge_bytes: int
    codex_inheritance_hmac_sha256: str
    acceptance_source_set_sha256: str


@dataclass(frozen=True, slots=True)
class _MatrixGenerationScalars:
    run_status: str
    candidate_outcome: str
    failure_phase: str | None
    failure_classification: str | None
    workflow_status: str | None
    host_validation_retries: int | None
    wall_elapsed_seconds: float
    usage_complete: bool
    telemetry_complete: bool
    model_calls: int
    codex_turns: int
    model_elapsed_seconds: float
    tool_calls: int
    exec_attempts: int
    total_tokens: int
    uncached_tokens: int


@dataclass(frozen=True, slots=True)
class _MatrixAcceptanceScalars:
    production_smoke: str
    business_oracle: str
    candidate_review: str
    quality_verdict: str
    acceptance_status: str
    acceptance_verdict: str
    acceptance_outcome_classification: str
    acceptance_observations: tuple[tuple[str, int], ...]


_MATRIX_UNLOCK_CAPABILITIES: dict[_MatrixUnlockCapability, _MatrixUnlockState] = {}
_MATRIX_ROUND_CAPABILITIES: dict[_MatrixRoundCapability, _MatrixRoundState] = {}
_ACTIVE_MATRIX_STATES: set[int] = set()


def _clear_inherited_matrix_authority() -> None:
    """A forked child inherits neither capabilities nor a possibly-held lock."""

    global _MATRIX_CAPABILITY_LOCK
    _MATRIX_CAPABILITY_LOCK = threading.Lock()
    _MATRIX_ORCHESTRATION_CLAIMS.clear()
    _MATRIX_UNLOCK_CAPABILITIES.clear()
    _MATRIX_ROUND_CAPABILITIES.clear()
    _ACTIVE_MATRIX_STATES.clear()


os.register_at_fork(after_in_child=_clear_inherited_matrix_authority)


def _sha256_digest(value: object) -> str:
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise RuntimeError("production qualification binding is invalid")
    return value


def _capture_current_acceptance_source_set_sha256() -> str:
    """Return only the host acceptance source-set digest, never its content."""

    try:
        from webarchiver.site_ai.acceptance_source_set import (
            capture_acceptance_source_set,
        )

        snapshot = capture_acceptance_source_set()
        digest = object.__getattribute__(snapshot, "sha256")
    except BaseException as exc:
        if not isinstance(exc, Exception):
            raise
        raise RuntimeError("acceptance source set is unavailable") from None
    if type(digest) is not str or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise RuntimeError("acceptance source set is unavailable")
    return digest


def _require_current_acceptance_source_set(expected_sha256: object) -> str:
    if (
        type(expected_sha256) is not str
        or re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None
    ):
        raise RuntimeError("acceptance source set binding is invalid")
    current = _capture_current_acceptance_source_set_sha256()
    if not secrets.compare_digest(current, expected_sha256):
        raise RuntimeError("acceptance source set changed during matrix evaluation")
    return current


def _target_spec_sha256() -> str:
    encoded = json.dumps(
        {
            "apex": TARGET_APEX,
            "entry_urls": list(TARGET_ENTRY_URLS),
            "subject": TARGET_SUBJECT,
        },
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _binding_from_production_qualification(value: object) -> _MatrixBinding:
    """Project only exact, host-verified production qualification bindings."""

    from webarchiver.site_ai import disposable_acceptance

    binding_type = getattr(
        disposable_acceptance,
        "_ProductionQualificationBinding",
        None,
    )
    contract_sha256 = getattr(
        disposable_acceptance,
        "_PRODUCTION_ACCEPTANCE_CONTRACT_SHA256",
        None,
    )
    if not isinstance(binding_type, type) or type(value) is not binding_type:
        raise RuntimeError("production qualification binding is unavailable")
    try:
        binding = _MatrixBinding(
            generation_report_sha256=_sha256_digest(
                object.__getattribute__(value, "generation_report_sha256")
            ),
            harness_sha256=_sha256_digest(
                object.__getattribute__(value, "harness_sha256")
            ),
            candidate_digest=_sha256_digest(
                object.__getattribute__(value, "candidate_digest")
            ),
            target_spec_sha256=_sha256_digest(
                object.__getattribute__(value, "target_spec_sha256")
            ),
            acceptance_contract_sha256=_sha256_digest(
                object.__getattribute__(value, "acceptance_contract_sha256")
            ),
            acceptance_source_set_sha256=_sha256_digest(
                object.__getattribute__(value, "acceptance_source_set_sha256")
            ),
        )
    except (AttributeError, TypeError):
        raise RuntimeError("production qualification binding is invalid") from None
    if (
        binding.harness_sha256 != _stable_harness_sha256()
        or binding.target_spec_sha256 != _target_spec_sha256()
        or type(contract_sha256) is not str
        or binding.acceptance_contract_sha256 != contract_sha256
        or binding.acceptance_source_set_sha256
        != _capture_current_acceptance_source_set_sha256()
    ):
        raise RuntimeError("production qualification binding does not match")
    return binding


def _issue_matrix_unlock_capability(
    qualification_binding: object,
) -> _MatrixUnlockCapability:
    """Issue once, and only inside the production qualification callback."""

    from webarchiver.site_ai.disposable_acceptance import (
        _claim_active_production_qualification_binding,
    )

    # Exact object identity must be active in the production consumer's
    # synchronous callback registry.  Digest equality or an underscored class
    # is not authority; a same-process importer can construct both.
    _claim_active_production_qualification_binding(qualification_binding)
    binding = _binding_from_production_qualification(qualification_binding)
    binding_identity = (
        binding.generation_report_sha256,
        binding.harness_sha256,
        binding.candidate_digest,
        binding.target_spec_sha256,
        binding.acceptance_contract_sha256,
        binding.acceptance_source_set_sha256,
    )
    nonce = secrets.token_bytes(32)
    capability = _MatrixUnlockCapability(_MATRIX_CAPABILITY_ISSUER, nonce)
    state = _MatrixUnlockState(
        owner_pid=os.getpid(),
        owner_thread=threading.current_thread(),
        nonce=nonce,
        binding=binding,
    )
    with _MATRIX_CAPABILITY_LOCK:
        if binding_identity in _MATRIX_ORCHESTRATION_CLAIMS:
            raise RuntimeError("production qualification was already claimed")
        _MATRIX_ORCHESTRATION_CLAIMS.add(binding_identity)
        _MATRIX_UNLOCK_CAPABILITIES[capability] = state
    return capability


def _consume_matrix_unlock_capability(
    capability: _MatrixUnlockCapability,
) -> _MatrixUnlockState:
    if type(capability) is not _MatrixUnlockCapability:
        raise RuntimeError("matrix unlock capability is unavailable")
    with _MATRIX_CAPABILITY_LOCK:
        state = _MATRIX_UNLOCK_CAPABILITIES.pop(capability, None)
    if (
        state is None
        or state.owner_pid != os.getpid()
        or state.owner_thread is not threading.current_thread()
        or not secrets.compare_digest(state.nonce, capability._nonce)
    ):
        raise RuntimeError("matrix unlock capability is unavailable")
    _require_current_acceptance_source_set(
        state.binding.acceptance_source_set_sha256
    )
    return state


def _revoke_matrix_unlock_capability(
    capability: _MatrixUnlockCapability,
) -> None:
    with _MATRIX_CAPABILITY_LOCK:
        _MATRIX_UNLOCK_CAPABILITIES.pop(capability, None)


def _issue_matrix_round_capability(
    matrix: _MatrixUnlockState,
    *,
    round_name: str,
    mode: str,
    model: str,
    effort: str,
    timeout_seconds: int,
    preflight_round: str | None,
) -> _MatrixRoundCapability:
    with _MATRIX_CAPABILITY_LOCK:
        active = id(matrix) in _ACTIVE_MATRIX_STATES
    if (
        type(matrix) is not _MatrixUnlockState
        or not active
        or matrix.owner_pid != os.getpid()
        or matrix.owner_thread is not threading.current_thread()
        or matrix.binding.harness_sha256 != _stable_harness_sha256()
    ):
        raise RuntimeError("matrix unlock state is unavailable")
    _require_current_acceptance_source_set(
        matrix.binding.acceptance_source_set_sha256
    )
    nonce = secrets.token_bytes(32)
    capability = _MatrixRoundCapability(_MATRIX_CAPABILITY_ISSUER, nonce)
    state = _MatrixRoundState(
        owner_pid=matrix.owner_pid,
        owner_thread=matrix.owner_thread,
        nonce=nonce,
        binding=matrix.binding,
        round_name=round_name,
        mode=mode,
        model=model,
        effort=effort,
        timeout_seconds=timeout_seconds,
        preflight_round=preflight_round,
    )
    with _MATRIX_CAPABILITY_LOCK:
        _MATRIX_ROUND_CAPABILITIES[capability] = state
    return capability


def _consume_matrix_round_capability(
    capability: object,
    *,
    round_name: str,
    mode: str,
    model: str,
    effort: str,
    timeout_seconds: int,
    preflight_round: str | None,
) -> _MatrixRoundState:
    if type(capability) is not _MatrixRoundCapability:
        raise ValueError("matrix round requires a live host capability")
    with _MATRIX_CAPABILITY_LOCK:
        state = _MATRIX_ROUND_CAPABILITIES.pop(capability, None)
    if (
        state is None
        or state.owner_pid != os.getpid()
        or state.owner_thread is not threading.current_thread()
        or not secrets.compare_digest(state.nonce, capability._nonce)
        or state.round_name != round_name
        or state.mode != mode
        or state.model != model
        or state.effort != effort
        or state.timeout_seconds != timeout_seconds
        or state.preflight_round != preflight_round
        or state.binding.harness_sha256 != _stable_harness_sha256()
    ):
        raise ValueError("matrix round requires a live host capability")
    try:
        _require_current_acceptance_source_set(
            state.binding.acceptance_source_set_sha256
        )
    except RuntimeError:
        raise ValueError("matrix round requires a live host capability") from None
    return state


def _revoke_matrix_round_capability(capability: _MatrixRoundCapability) -> None:
    with _MATRIX_CAPABILITY_LOCK:
        _MATRIX_ROUND_CAPABILITIES.pop(capability, None)


def _requested_limits(
    *,
    timeout_seconds: int,
) -> dict[str, int]:
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, int)
        or timeout_seconds != _LOGICAL_TURN_TIMEOUT_MAX_SECONDS
    ):
        raise ValueError(
            "requested timeout limit must be exactly "
            f"{_LOGICAL_TURN_TIMEOUT_MAX_SECONDS} seconds"
        )
    return {"timeout_seconds": timeout_seconds}


def _require_supported_experiment_contract(
    *,
    model: object,
    effort: object,
    timeout_seconds: object,
) -> None:
    if type(timeout_seconds) is not int or timeout_seconds != (
        _LOGICAL_TURN_TIMEOUT_MAX_SECONDS
    ):
        raise ValueError(
            "real-generation experiments require exactly 5400 seconds per logical turn"
        )
    if type(model) is not str or model not in _MATRIX_MODELS:
        raise ValueError("real-generation model or effort is invalid")
    if type(effort) is not str or effort not in _MATRIX_EFFORTS:
        raise ValueError("real-generation model or effort is invalid")


def _require_initial_experiment_contract(
    *,
    model: object,
    effort: object,
    timeout_seconds: object,
) -> None:
    """Keep every public entrypoint fixed at Luna/max before matrix admission."""

    _require_supported_experiment_contract(
        model=model,
        effort=effort,
        timeout_seconds=timeout_seconds,
    )
    if model != _INITIAL_EXPERIMENT_MODEL or effort != _INITIAL_EXPERIMENT_EFFORT:
        raise ValueError(
            "model matrix requires an in-process host-issued unlock capability"
        )


def _admit_locked_round_contract(
    *,
    round_name: str,
    mode: str,
    model: object,
    effort: object,
    timeout_seconds: object,
    preflight_round: str | None,
    matrix_round_capability: object,
) -> _MatrixRoundState | None:
    _require_supported_experiment_contract(
        model=model,
        effort=effort,
        timeout_seconds=timeout_seconds,
    )
    if matrix_round_capability is not None:
        return _consume_matrix_round_capability(
            matrix_round_capability,
            round_name=round_name,
            mode=mode,
            model=model,
            effort=effort,
            timeout_seconds=timeout_seconds,
            preflight_round=preflight_round,
        )
    _require_initial_experiment_contract(
        model=model,
        effort=effort,
        timeout_seconds=timeout_seconds,
    )
    return None


def _ready_database_cleanup_receipt() -> dict[str, object]:
    return {
        "profile": "webarchiver-site-ai-database-cleanup-v1",
        "status": "ready",
        "database_absent": True,
        "roles_absent": True,
        "verified_role_count": 4,
    }


def _validated_database_cleanup_receipt(value: object) -> dict[str, object]:
    required = {
        "profile",
        "status",
        "database_absent",
        "roles_absent",
        "verified_role_count",
    }
    if type(value) is not dict or set(value) != required:
        raise ValueError("database cleanup receipt is invalid")
    profile = value["profile"]
    status = value["status"]
    database_absent = value["database_absent"]
    roles_absent = value["roles_absent"]
    verified_role_count = value["verified_role_count"]
    if (
        type(profile) is not str
        or profile != "webarchiver-site-ai-database-cleanup-v1"
        or type(status) is not str
        or status != "ready"
        or type(database_absent) is not bool
        or database_absent is not True
        or type(roles_absent) is not bool
        or roles_absent is not True
        or type(verified_role_count) is not int
        or verified_role_count != 4
    ):
        raise ValueError("database cleanup receipt is invalid")
    return dict(value)


def _validated_candidate_reset_receipt(value: object) -> dict[str, object]:
    required = {
        "status",
        "removed_previous_candidate",
        "candidate_absent",
    }
    if type(value) is not dict or set(value) != required:
        raise ValueError("candidate reset receipt is invalid")
    status = value["status"]
    removed_previous_candidate = value["removed_previous_candidate"]
    candidate_absent = value["candidate_absent"]
    if (
        type(status) is not str
        or status != "ready"
        or type(removed_previous_candidate) is not bool
        or type(candidate_absent) is not bool
        or candidate_absent is not True
    ):
        raise ValueError("candidate reset receipt is invalid")
    return dict(value)


def _validated_resolver_cleanup_receipt(value: object) -> dict[str, object]:
    from webarchiver.site_ai.resolver_boundary import safe_resolver_cleanup_receipt

    validated = safe_resolver_cleanup_receipt(value)
    if validated is None:
        raise ValueError("resolver cleanup receipt is invalid")
    return validated


def _stable_harness_sha256() -> str:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    descriptor: int | None = None
    try:
        descriptor = os.open(HARNESS_PATH, flags)
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size <= 0
            or before.st_size > _HARNESS_MAX_BYTES
        ):
            raise ValueError("benchmark harness is not a bounded regular file")

        def read_once() -> bytes:
            payload = bytearray()
            while len(payload) <= _HARNESS_MAX_BYTES:
                chunk = os.read(
                    descriptor,
                    min(64 * 1024, _HARNESS_MAX_BYTES + 1 - len(payload)),
                )
                if not chunk:
                    break
                payload.extend(chunk)
            return bytes(payload)

        payload = read_once()
        os.lseek(descriptor, 0, os.SEEK_SET)
        confirmed_payload = read_once()
        after = os.fstat(descriptor)
        if (
            payload != confirmed_payload
            or len(payload) != before.st_size
            or len(payload) > _HARNESS_MAX_BYTES
            or (
                before.st_dev,
                before.st_ino,
                before.st_mode,
                before.st_size,
                before.st_mtime_ns,
            )
            != (
                after.st_dev,
                after.st_ino,
                after.st_mode,
                after.st_size,
                after.st_mtime_ns,
            )
        ):
            raise ValueError("benchmark harness changed while it was read")
        return hashlib.sha256(payload).hexdigest()
    except (OSError, ValueError):
        raise ValueError("benchmark harness is unavailable or unstable") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _read_preflight_report_bytes(round_name: str) -> bytes:
    if not isinstance(round_name, str) or ROUND_RE.fullmatch(round_name) is None:
        raise ValueError("preflight round is invalid")
    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    file_flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    descriptors: list[int] = []
    report_descriptor: int | None = None
    try:
        current = os.open(REPO_ROOT, directory_flags)
        descriptors.append(current)
        for component in (".artifacts", "site-ai-real-generation", round_name):
            current = os.open(component, directory_flags, dir_fd=current)
            descriptors.append(current)
        report_descriptor = os.open("report.json", file_flags, dir_fd=current)
        before = os.fstat(report_descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size <= 0
            or before.st_size > _PREFLIGHT_RECEIPT_MAX_BYTES
        ):
            raise ValueError("preflight receipt is not a bounded regular file")

        def read_once() -> bytes:
            payload = bytearray()
            while len(payload) <= _PREFLIGHT_RECEIPT_MAX_BYTES:
                chunk = os.read(
                    report_descriptor,
                    min(
                        64 * 1024,
                        _PREFLIGHT_RECEIPT_MAX_BYTES + 1 - len(payload),
                    ),
                )
                if not chunk:
                    break
                payload.extend(chunk)
            return bytes(payload)

        payload = read_once()
        os.lseek(report_descriptor, 0, os.SEEK_SET)
        confirmed_payload = read_once()
        after = os.fstat(report_descriptor)
        identity_before = (
            before.st_dev,
            before.st_ino,
            before.st_mode,
            before.st_size,
            before.st_mtime_ns,
        )
        identity_after = (
            after.st_dev,
            after.st_ino,
            after.st_mode,
            after.st_size,
            after.st_mtime_ns,
        )
        if (
            payload != confirmed_payload
            or len(payload) > _PREFLIGHT_RECEIPT_MAX_BYTES
            or len(payload) != before.st_size
            or identity_after != identity_before
        ):
            raise ValueError("preflight receipt changed while it was read")
        return bytes(payload)
    except (OSError, ValueError):
        raise ValueError("preflight receipt is unavailable or invalid") from None
    finally:
        if report_descriptor is not None:
            os.close(report_descriptor)
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _reject_json_constant(_value: str) -> object:
    raise ValueError("non-finite JSON number")


def _parse_finite_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("non-finite JSON number")
    return parsed


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _receipt_sha256(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _receipt_count(value: object, *, minimum: int = 0, maximum: int) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and minimum <= value <= maximum
    )


def _validated_receipt_reference(value: object) -> dict[str, object]:
    from webarchiver.site_ai.agent_reference import REFERENCE_PROFILE

    required = {
        "status",
        "profile",
        "file_count",
        "bytes",
        "aggregate_sha256",
        "model_binding",
    }
    if type(value) is not dict or set(value) != required:
        raise ValueError("preflight receipt reference is invalid")
    if (
        value.get("status") != "ready"
        or value.get("profile") != REFERENCE_PROFILE
        or value.get("model_binding") != "not_invoked"
        or not _receipt_sha256(value.get("aggregate_sha256"))
        or not _receipt_count(
            value.get("file_count"),
            minimum=1,
            maximum=_PREFLIGHT_RECEIPT_MAX_FILES,
        )
        or not _receipt_count(
            value.get("bytes"),
            minimum=1,
            maximum=_PREFLIGHT_RECEIPT_MAX_CONTENT_BYTES,
        )
    ):
        raise ValueError("preflight receipt reference is invalid")
    return dict(value)


def _validated_receipt_knowledge(value: object) -> dict[str, object]:
    required = {
        "status",
        "files",
        "bytes",
        "forbidden_hits",
        "aggregate_sha256",
        "runtime_binding",
    }
    if type(value) is not dict or set(value) != required:
        raise ValueError("preflight receipt knowledge is invalid")
    if (
        value.get("status") != "ready"
        or value.get("forbidden_hits") != []
        or value.get("runtime_binding") != "verified"
        or not _receipt_sha256(value.get("aggregate_sha256"))
        or not _receipt_count(
            value.get("files"),
            minimum=1,
            maximum=_PREFLIGHT_RECEIPT_MAX_FILES,
        )
        or not _receipt_count(
            value.get("bytes"),
            minimum=1,
            maximum=_PREFLIGHT_RECEIPT_MAX_CONTENT_BYTES,
        )
    ):
        raise ValueError("preflight receipt knowledge is invalid")
    return dict(value)


def _validated_receipt_resolver_config_generation(
    value: object,
) -> dict[str, object]:
    """Validate only the value-free resolver identity admitted to reports."""

    from webarchiver.site_ai.resolver_boundary import (
        ResolverBoundaryError,
        validate_resolver_config_generation,
    )

    try:
        return validate_resolver_config_generation(value)
    except ResolverBoundaryError:
        raise ValueError("preflight receipt resolver is invalid") from None


def _validated_receipt_resolver_observation(
    value: object,
    *,
    config_generation: object,
) -> dict[str, object]:
    from webarchiver.site_ai.resolver_boundary import (
        ResolverBoundaryError,
        validate_resolver_observation,
    )

    try:
        return validate_resolver_observation(
            value,
            config_generation=config_generation,
        )
    except ResolverBoundaryError:
        raise ValueError("preflight receipt resolver observation is invalid") from None


def _validated_receipt_requested_limits(value: object) -> dict[str, int]:
    if type(value) is not dict or set(value) != {"timeout_seconds"}:
        raise ValueError("preflight receipt requested limits are invalid")
    try:
        return _requested_limits(timeout_seconds=value["timeout_seconds"])
    except ValueError:
        raise ValueError("preflight receipt requested limits are invalid") from None


def _validated_preflight_report_sections(
    payload: object,
) -> dict[str, object]:
    top_level_keys = {
        "apex_id",
        "database_before",
        "elapsed_seconds",
        "finished_at",
        "generation_budget_profile",
        "harness_sha256",
        "mode",
        "model",
        "profile",
        "reasoning_effort",
        "requested_limits",
        "round",
        "sections",
        "started_at",
        "status",
        "uses_real_llm",
    }
    section_keys = {
        "agent_preflight",
        "approved_knowledge",
        "candidate_reset",
        "cgroup",
        "database_cleanup",
        "migration",
        "network",
        "reference",
        _RESOLVER_CONFIG_SECTION_NAME,
        _RESOLVER_OBSERVATION_SECTION_NAME,
        _RESOLVER_CLEANUP_SECTION_NAME,
        "runtime",
    }
    if type(payload) is not dict or set(payload) != top_level_keys:
        raise ValueError("preflight receipt report shape is invalid")
    sections = payload["sections"]
    if type(sections) is not dict or set(sections) != section_keys:
        raise ValueError("preflight receipt sections are invalid")
    for name in section_keys:
        section = sections[name]
        if (
            type(section) is not dict
            or type(section.get("status")) is not str
            or section.get("status") != "ready"
        ):
            raise ValueError("preflight receipt sections are invalid")
    apex_id = payload["apex_id"]
    elapsed_seconds = payload["elapsed_seconds"]
    if (
        not _receipt_count(
            apex_id,
            minimum=1,
            maximum=_ROUND_METRIC_COUNTER_MAX,
        )
        or type(payload["database_before"]) is not dict
        or type(payload["started_at"]) is not str
        or not payload["started_at"].strip()
        or type(payload["finished_at"]) is not str
        or not payload["finished_at"].strip()
        or type(elapsed_seconds) not in {int, float}
        or isinstance(elapsed_seconds, bool)
        or elapsed_seconds < 0
        or (isinstance(elapsed_seconds, float) and not math.isfinite(elapsed_seconds))
        or payload.get("generation_budget_profile")
        != SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY
    ):
        raise ValueError("preflight receipt finalized evidence is invalid")
    return sections


def _load_preflight_receipt(
    *,
    round_name: str,
    model: str,
    effort: str,
    harness_sha256: str,
    requested_limits: dict[str, int],
    matrix_round_state: _MatrixRoundState | None = None,
) -> PreparedPreflightReceipt:
    _require_supported_experiment_contract(
        model=model,
        effort=effort,
        timeout_seconds=(
            requested_limits.get("timeout_seconds")
            if type(requested_limits) is dict
            else None
        ),
    )
    if matrix_round_state is None:
        _require_initial_experiment_contract(
            model=model,
            effort=effort,
            timeout_seconds=(
                requested_limits.get("timeout_seconds")
                if type(requested_limits) is dict
                else None
            ),
        )
    elif (
        type(matrix_round_state) is not _MatrixRoundState
        or matrix_round_state.owner_pid != os.getpid()
        or matrix_round_state.owner_thread is not threading.current_thread()
        or matrix_round_state.mode != "run"
        or matrix_round_state.round_name == round_name
        or matrix_round_state.model != model
        or matrix_round_state.effort != effort
        or matrix_round_state.timeout_seconds != requested_limits.get("timeout_seconds")
        or matrix_round_state.preflight_round != round_name
        or matrix_round_state.binding.harness_sha256 != harness_sha256
    ):
        raise ValueError("matrix preflight receipt authority is invalid")
    if matrix_round_state is not None:
        try:
            _require_current_acceptance_source_set(
                matrix_round_state.binding.acceptance_source_set_sha256
            )
        except RuntimeError:
            raise ValueError("matrix preflight receipt authority is invalid") from None
    try:
        encoded = _read_preflight_report_bytes(round_name)
        payload = json.loads(
            encoded.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_json_float,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        raise ValueError("preflight receipt JSON is invalid") from None
    sections = _validated_preflight_report_sections(payload)
    receipt_limits = _validated_receipt_requested_limits(
        payload.get("requested_limits")
    )
    if (
        payload.get("profile") != PROFILE
        or payload.get("round") != round_name
        or payload.get("mode") != "preflight"
        or payload.get("status") != "ready"
        or payload.get("uses_real_llm") is not False
        or payload.get("model") != model
        or payload.get("reasoning_effort") != effort
        or payload.get("harness_sha256") != harness_sha256
        or not _receipt_sha256(payload.get("harness_sha256"))
        or receipt_limits != requested_limits
        or payload.get("generation_budget_profile")
        != SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY
    ):
        raise ValueError("preflight receipt does not match the requested run")
    reference = _validated_receipt_reference(sections.get("reference"))
    approved_knowledge = _validated_receipt_knowledge(
        sections.get("approved_knowledge")
    )
    resolver_config_generation = _validated_receipt_resolver_config_generation(
        sections.get(_RESOLVER_CONFIG_SECTION_NAME)
    )
    resolver_observation = _validated_receipt_resolver_observation(
        sections.get(_RESOLVER_OBSERVATION_SECTION_NAME),
        config_generation=resolver_config_generation,
    )
    try:
        _validated_database_cleanup_receipt(sections.get("database_cleanup"))
    except ValueError:
        raise ValueError("preflight receipt database cleanup is invalid")
    try:
        _validated_resolver_cleanup_receipt(
            sections.get(_RESOLVER_CLEANUP_SECTION_NAME)
        )
    except ValueError:
        raise ValueError("preflight receipt resolver cleanup is invalid") from None
    try:
        _validated_candidate_reset_receipt(sections.get("candidate_reset"))
    except ValueError:
        raise ValueError("preflight receipt candidate reset is invalid") from None
    if matrix_round_state is not None:
        try:
            _require_current_acceptance_source_set(
                matrix_round_state.binding.acceptance_source_set_sha256
            )
        except RuntimeError:
            raise ValueError("matrix preflight receipt authority is invalid") from None
    return PreparedPreflightReceipt(
        round_name=round_name,
        report_sha256=hashlib.sha256(encoded).hexdigest(),
        harness_sha256=harness_sha256,
        requested_limits=dict(requested_limits),
        reference=reference,
        approved_knowledge=approved_knowledge,
        resolver_config_generation=resolver_config_generation,
        resolver_observation=resolver_observation,
    )


def _verify_preflight_receipt_binding(
    receipt: PreparedPreflightReceipt,
    sections: dict[str, object],
    *,
    harness_sha256: str,
) -> None:
    receipt_section = sections.get("preflight_receipt")
    if type(receipt_section) is not dict:
        raise RuntimeError("preflight receipt report section is unavailable")
    try:
        current_reference = _validated_receipt_reference(sections.get("reference"))
        current_knowledge = _validated_receipt_knowledge(
            sections.get("approved_knowledge")
        )
        current_resolver_config = _validated_receipt_resolver_config_generation(
            sections.get(_RESOLVER_CONFIG_SECTION_NAME)
        )
        current_resolver_observation = _validated_receipt_resolver_observation(
            sections.get(_RESOLVER_OBSERVATION_SECTION_NAME),
            config_generation=current_resolver_config,
        )
        if (
            harness_sha256 != receipt.harness_sha256
            or current_reference != receipt.reference
            or current_knowledge != receipt.approved_knowledge
            or current_resolver_config != receipt.resolver_config_generation
            or current_resolver_observation.get("activation_id_sha256")
            == receipt.resolver_observation.get("activation_id_sha256")
        ):
            raise RuntimeError("run inputs differ from the preflight receipt")
    except BaseException:
        receipt_section["status"] = "failed"
        receipt_section["binding"] = "failed"
        raise
    receipt_section["status"] = "ready"
    receipt_section["binding"] = "verified"


def _prepare_cgroup_root() -> dict[str, object]:
    CGROUP_ROOT.mkdir(mode=0o700, exist_ok=True)
    controllers = set(
        (CGROUP_ROOT / "cgroup.controllers").read_text(encoding="ascii").split()
    )
    if not {"memory", "pids"}.issubset(controllers):
        raise RuntimeError("evaluation cgroup lacks memory or pids controller")
    (CGROUP_ROOT / "cgroup.subtree_control").write_text(
        "+memory +pids", encoding="ascii"
    )
    enabled = set(
        (CGROUP_ROOT / "cgroup.subtree_control").read_text(encoding="ascii").split()
    )
    if not {"memory", "pids"}.issubset(enabled):
        raise RuntimeError("evaluation cgroup controllers were not enabled")
    return {"status": "ready", "controllers": sorted(enabled)}


def _configure_environment(
    fixture: DatabaseFixture,
    paths: RoundPaths,
    *,
    model: str,
    effort: str,
    timeout_seconds: int,
) -> None:
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ.pop("PYTHONPYCACHEPREFIX", None)
    # A path to a serialized acceptance document can never confer authority.
    # Scrub the retired experiment variable before migrations, workers, the
    # provider CLI, or its model-visible shell can inherit it.
    os.environ.pop(_RETIRED_MATRIX_UNLOCK_RECEIPT_ENV, None)
    inherited_budget_names = {
        "WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS",
        "WEBARCHIVER_SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS",
    }
    for name in inherited_budget_names:
        os.environ.pop(name, None)
    values = {
        "WEBARCHIVER_DATABASE_URL": fixture.app_url,
        "WEBARCHIVER_DATABASE_OWNER_ROLE": fixture.owner,
        "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL": fixture.data_url,
        "WEBARCHIVER_SITE_AI_BACKEND_CONTROL_DATABASE_URL": fixture.control_url,
        "WEBARCHIVER_SITE_AI_PACKAGE_STORE_ROOT": str(paths.package_store),
        "WEBARCHIVER_SITE_AI_AGENT_RUN_ROOT": str(paths.agent_runs),
        "WEBARCHIVER_SITE_AI_INVOCATION_STATE_ROOT": str(paths.invocation_state),
        "WEBARCHIVER_SITE_AI_DELEGATED_CGROUP_ROOT": str(CGROUP_ROOT),
        "WEBARCHIVER_LOCAL_ARTIFACT_ROOT": str(paths.artifacts),
        "WEBARCHIVER_SCRIPTS_ROOT": str(REPO_ROOT / "scripts"),
        "WEBARCHIVER_PROXY_POOL_ENABLED": "true",
        "WEBARCHIVER_SITE_AI_LIVE_EXPLORE": "1",
        "WEBARCHIVER_LLM_CLI_PROVIDER": "codex",
        "WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER": "none",
        "WEBARCHIVER_SITE_AI_CODEX_MODEL": model,
        "WEBARCHIVER_SITE_AI_CODEX_REASONING_EFFORT": effort,
        "WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS": str(timeout_seconds),
        SITE_AI_GENERATION_BUDGET_PROFILE_ENV: SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY,
        "WEBARCHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS": str(timeout_seconds),
        "WEBARCHIVER_CRAWL_APEX_RATE_LIMIT_WINDOWS": (
            "[[30.0,300],[3600.0,2000],[86400.0,5000]]"
        ),
        "WEBARCHIVER_SITE_AI_VALIDATION_WALL_SECONDS": "600",
        "WEBARCHIVER_SITE_AI_RUNTIME_WALL_SECONDS": "300",
        "WEBARCHIVER_SITE_AI_VALIDATION_PIDS": "128",
        "WEBARCHIVER_SITE_AI_RUNTIME_PIDS": "96",
        "WEBARCHIVER_SITE_AI_INVOCATION_CLEANUP_SECONDS": "20",
        "WEBARCHIVER_TLDEXTRACT_OFFLINE": "true",
        "WEBARCHIVER_LOCAL_READINESS_MODE": "true",
    }
    os.environ.update(values)


def _start_round_resolver(paths: RoundPaths) -> object:
    """Start one fresh host-owned resolver before entering its namespace."""

    from webarchiver.site_ai.resolver_boundary import start_resolver_boundary

    return start_resolver_boundary(
        proxy_url=PROXY_URL,
        runtime_root=paths.root / "resolver",
    )


def _resolver_cleanup_receipt(*, ready: bool) -> dict[str, object]:
    from webarchiver.site_ai.resolver_boundary import resolver_cleanup_receipt

    return resolver_cleanup_receipt(ready=ready)


def _stop_round_resolver(boundary: object) -> dict[str, object]:
    """Stop the external daemon and return a value-free cleanup proof."""

    from webarchiver.site_ai.resolver_boundary import (
        ResolverBoundary,
        stop_resolver_boundary,
    )

    if not isinstance(boundary, ResolverBoundary):
        raise TypeError("round resolver boundary is invalid")
    return stop_resolver_boundary(boundary)


def _run_round_resolver_worker(
    boundary: object,
    *,
    body: Callable[[dict[str, object]], dict[str, object]],
    initial_report: dict[str, object],
) -> dict[str, object]:
    """Fork once; run the entire namespace-owned round body in the child."""

    from webarchiver.site_ai.resolver_boundary import (
        RESOLVER_NAMESPACE_ENTRY_EXIT,
        ResolverBoundary,
        run_resolver_namespace_worker,
    )

    if not isinstance(boundary, ResolverBoundary):
        raise TypeError("round resolver boundary is invalid")
    if type(initial_report) is not dict:
        raise TypeError("round resolver initial report is invalid")
    parent_sock, child_sock = socket.socketpair(
        socket.AF_UNIX,
        socket.SOCK_STREAM | getattr(socket, "SOCK_CLOEXEC", 0),
    )
    try:
        pid = os.fork()
    except BaseException:
        parent_sock.close()
        child_sock.close()
        raise
    if pid == 0:
        parent_sock.close()
        heartbeat_stop = threading.Event()
        heartbeat_lock = threading.Lock()
        heartbeat_thread: threading.Thread | None = None

        def send_frame(value: object) -> None:
            with heartbeat_lock:
                _write_resolver_worker_frame(child_sock, value)

        def namespace_entered() -> None:
            nonlocal heartbeat_thread

            def emit_heartbeats() -> None:
                while not heartbeat_stop.wait(
                    _RESOLVER_WORKER_HEARTBEAT_INTERVAL_SECONDS
                ):
                    try:
                        send_frame({"kind": "heartbeat"})
                    except BaseException:
                        return

            heartbeat_thread = threading.Thread(
                target=emit_heartbeats,
                name="resolver-worker-heartbeat",
                daemon=True,
            )
            heartbeat_thread.start()

        def stop_heartbeat() -> None:
            heartbeat_stop.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(
                    timeout=_RESOLVER_WORKER_HEARTBEAT_INTERVAL_SECONDS + 1.0
                )
                if heartbeat_thread.is_alive():
                    raise _ResolverWorkerError("resolver worker heartbeat did not stop")

        def ready(observation: dict[str, object]) -> None:
            try:
                result = body(observation)
            except Exception as exc:
                failed = copy.deepcopy(initial_report)
                sections = failed.get("sections")
                if type(sections) is not dict:
                    raise _ResolverWorkerError(
                        "round resolver initial report is invalid"
                    )
                sections[_RESOLVER_CONFIG_SECTION_NAME] = (
                    _validated_receipt_resolver_config_generation(
                        boundary.config_generation
                    )
                )
                sections[_RESOLVER_OBSERVATION_SECTION_NAME] = (
                    _validated_receipt_resolver_observation(
                        observation,
                        config_generation=sections[_RESOLVER_CONFIG_SECTION_NAME],
                    )
                )
                if "candidate_outcome" not in failed and failed.get("mode") == "run":
                    failed["candidate_outcome"] = "failed_no_candidate"
                _update_report_from_failure(failed, exc)
                result = failed
            finally:
                stop_heartbeat()
            try:
                send_frame({"kind": "result", "report": result})
            except BaseException:
                raise

        def entry_failed(_exc: BaseException) -> None:
            send_frame({"kind": "entry_failed"})

        run_resolver_namespace_worker(
            boundary,
            ready=ready,
            entry_failed=entry_failed,
            namespace_entered=namespace_entered,
        )
    child_sock.close()
    message: object | None = None
    read_failure: BaseException | None = None
    try:
        message = _read_resolver_worker_message(parent_sock)
    except BaseException as exc:
        read_failure = exc
    finally:
        parent_sock.close()
    if read_failure is not None:
        status = _terminate_resolver_worker(pid)
    else:
        status = _wait_resolver_worker_after_message(pid)
    if read_failure is not None:
        raise _ResolverWorkerError(
            "resolver worker did not return a report"
        ) from read_failure
    if type(message) is not dict or set(message) not in (
        {"kind"},
        {"kind", "report"},
    ):
        raise _ResolverWorkerError("resolver worker response is invalid")
    if message.get("kind") == "entry_failed":
        if (
            not os.WIFEXITED(status)
            or os.WEXITSTATUS(status) != RESOLVER_NAMESPACE_ENTRY_EXIT
        ):
            raise _ResolverWorkerError("resolver namespace entry status was invalid")
        raise _ResolverWorkerError("resolver namespace entry failed")
    if message.get("kind") != "result" or type(message.get("report")) is not dict:
        raise _ResolverWorkerError("resolver worker response is invalid")
    if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
        raise _ResolverWorkerError("resolver namespace body failed")
    return message["report"]


def _run_migrations() -> dict[str, object]:
    completed = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO_ROOT,
        env=os.environ.copy(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError("fresh Alembic migration failed: " + completed.stderr[-500:])
    return {"status": "ready", "revision": "0001_fresh_schema"}


def _reset_candidate_notes() -> dict[str, object]:
    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptors: list[int] = []
    try:
        try:
            current = os.open(REPO_ROOT, directory_flags)
            descriptors.append(current)
            for component in ("scripts", "site_packages", "knowledge"):
                current = os.open(component, directory_flags, dir_fd=current)
                descriptors.append(current)
        except OSError:
            raise RuntimeError(
                "candidate knowledge path contains a symlink or invalid directory"
            ) from None

        knowledge_descriptor = descriptors[-1]
        try:
            candidate_stat = os.stat(
                "candidate",
                dir_fd=knowledge_descriptor,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            removed = False
        else:
            removed = True
            if stat.S_ISLNK(candidate_stat.st_mode):
                raise RuntimeError("candidate knowledge root must not be a symlink")
            if not stat.S_ISDIR(candidate_stat.st_mode):
                raise RuntimeError("candidate knowledge root must be a directory")
            if not shutil.rmtree.avoids_symlink_attacks:
                raise RuntimeError("symlink-safe candidate reset is unavailable")
            shutil.rmtree("candidate", dir_fd=knowledge_descriptor)

        try:
            os.stat(
                "candidate",
                dir_fd=knowledge_descriptor,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            candidate_absent = True
        else:
            raise RuntimeError("candidate knowledge reset did not prove absence")
        return _validated_candidate_reset_receipt(
            {
                "status": "ready",
                "removed_previous_candidate": removed,
                "candidate_absent": candidate_absent,
            }
        )
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _seed_database(fixture: DatabaseFixture) -> int:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from webarchiver.db.bootstrap import bootstrap_database
    from webarchiver.db.models import ApexDomain, FullDomain, ProxyEndpoint
    from webarchiver.storage.shared import get_or_create_url

    engine = create_engine(fixture.app_url, future=True)
    maker = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    try:
        with maker() as db:
            bootstrap_database(db)
            apex_id: int | None = None
            for url in TARGET_ENTRY_URLS:
                row = get_or_create_url(db, url)
                db.flush()
                full_domain = db.get(FullDomain, row.full_domain_id)
                apex = (
                    db.get(ApexDomain, full_domain.apex_domain_id)
                    if full_domain is not None
                    else None
                )
                if apex is None:
                    raise RuntimeError("seed URL lost its apex")
                apex_id = int(apex.id) if apex_id is None else apex_id
                if int(apex.id) != apex_id:
                    raise RuntimeError("seed URLs resolved to different apex rows")
            assert apex_id is not None
            apex = db.get(ApexDomain, apex_id)
            assert apex is not None
            apex.notes_json = {"site_ai_subject_term": TARGET_SUBJECT}
            db.add(
                ProxyEndpoint(
                    proxy_url=PROXY_URL,
                    label="anonymous-pool-entry",
                    enabled=True,
                    health="unknown",
                )
            )
            db.commit()
            return apex_id
    finally:
        engine.dispose()


def _target_knowledge_forbidden_terms() -> tuple[str, ...]:
    generic_labels = {
        "app",
        "blog",
        "com",
        "forum",
        "net",
        "news",
        "org",
        "search",
        "site",
        "test",
        "web",
        "www",
    }
    terms = {
        TARGET_APEX,
        TARGET_SUBJECT,
        PROXY_URL,
        "127.0.0.1:20171",
        *TARGET_ENTRY_URLS,
    }
    for label in TARGET_APEX.casefold().strip(".").split("."):
        if len(label) >= 4 and label not in generic_labels:
            terms.add(label)
    return tuple(sorted(terms, key=str.casefold))


def _approved_knowledge_preflight(
    *,
    snapshot: object | None = None,
) -> dict[str, object]:
    forbidden = _target_knowledge_forbidden_terms()
    files = 0
    total = 0
    hits: list[str] = []
    aggregate_sha256: str | None = None
    if snapshot is None:
        root = REPO_ROOT / "scripts" / "site_packages" / "knowledge"
        sources = []
        for path in sorted(root.rglob("*.md")) if root.is_dir() else ():
            relative = path.relative_to(root)
            if relative.parts[:1] == ("candidate",):
                continue
            sources.append((relative.as_posix(), path.read_text(encoding="utf-8")))
    else:
        from webarchiver.site_ai.review_assets import ApprovedKnowledgeSnapshot

        if not isinstance(snapshot, ApprovedKnowledgeSnapshot):
            raise TypeError("approved knowledge preflight requires a sealed snapshot")
        sources = [(item.path, item.payload.decode("utf-8")) for item in snapshot.files]
        aggregate_sha256 = snapshot.sha256
    for relative, payload in sources:
        files += 1
        total += len(payload.encode("utf-8"))
        inspected = f"{relative}\n{payload}".casefold()
        if any(value.casefold() in inspected for value in forbidden):
            hits.append(relative)
    result: dict[str, object] = {
        "status": "ready" if not hits else "failed",
        "files": files,
        "bytes": total,
        "forbidden_hits": hits,
    }
    if aggregate_sha256 is not None:
        result["aggregate_sha256"] = aggregate_sha256
        result["runtime_binding"] = "not_constructed"
    return result


def _candidate_knowledge_review_snapshot(
    paths: RoundPaths,
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> dict[str, object]:
    """Freeze unapproved note proposals before the next fresh reset."""

    from webarchiver.site_ai.knowledge_review import (
        capture_candidate_review_snapshot,
    )
    from webarchiver.site_ai.review_assets import (
        load_candidate_knowledge_invocation_baseline,
    )

    candidate_baseline = load_candidate_knowledge_invocation_baseline(
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    if candidate_baseline is None:
        raise RuntimeError("candidate knowledge invocation baseline is unavailable")

    directory_name = "candidate-knowledge-review"
    result = capture_candidate_review_snapshot(
        paths.report_dir / directory_name,
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
        candidate_baseline=candidate_baseline,
        forbidden_terms=_target_knowledge_forbidden_terms(),
    )
    result["manifest"] = f"{directory_name}/manifest.json"
    result["review_cli"] = "scripts/review_site_ai_candidate_knowledge.py"
    return result


class _CandidateKnowledgeReviewCapture:
    """Snapshot one job's notes before terminal workflow cleanup deletes them."""

    def __init__(self, paths: RoundPaths) -> None:
        self._paths = paths
        self._cleanup: Callable[..., bool] | None = None
        self._reviews: dict[tuple[int, str], dict[str, object]] = {}
        self._cleanup_receipts: dict[tuple[int, str], dict[str, object]] = {}

    def bind_cleanup(self, cleanup: object) -> None:
        if not callable(cleanup):
            raise TypeError("candidate knowledge cleanup delegate is invalid")
        if self._cleanup is not None and self._cleanup is not cleanup:
            raise RuntimeError("candidate knowledge cleanup delegate changed")
        self._cleanup = cleanup

    @staticmethod
    def _key(
        *,
        apex_domain_id: int,
        candidate_scope_id: str,
    ) -> tuple[int, str]:
        if type(apex_domain_id) is not int or apex_domain_id <= 0:
            raise ValueError("candidate knowledge capture requires a positive apex id")
        from webarchiver.site_ai.review_assets import (
            require_candidate_knowledge_scope_id,
        )

        return (
            apex_domain_id,
            require_candidate_knowledge_scope_id(candidate_scope_id),
        )

    def capture(
        self,
        *,
        apex_domain_id: int,
        candidate_scope_id: str,
    ) -> dict[str, object]:
        key = self._key(
            apex_domain_id=apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        existing = self._reviews.get(key)
        if existing is not None:
            return copy.deepcopy(existing)
        snapshot = _candidate_knowledge_review_snapshot(
            self._paths,
            apex_domain_id=apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        if snapshot.get("status") != "ready":
            raise RuntimeError("candidate knowledge review snapshot is unavailable")
        sealed = copy.deepcopy(snapshot)
        self._reviews[key] = sealed
        return copy.deepcopy(sealed)

    def cleanup(
        self,
        *,
        apex_domain_id: int,
        candidate_scope_id: str,
    ) -> dict[str, object]:
        key = self._key(
            apex_domain_id=apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        existing = self._cleanup_receipts.get(key)
        if existing is not None:
            return copy.deepcopy(existing)
        if self._cleanup is None:
            raise RuntimeError("candidate knowledge cleanup delegate is unavailable")
        removed = self._cleanup(
            apex_domain_id=apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        if type(removed) is not bool:
            raise RuntimeError("candidate knowledge cleanup returned an invalid result")
        receipt: dict[str, object] = {
            "status": "ready",
            "removed": removed,
        }
        self._cleanup_receipts[key] = receipt
        return copy.deepcopy(receipt)

    def __call__(
        self,
        *,
        apex_domain_id: int,
        candidate_scope_id: str,
    ) -> bool:
        # A failed capture must leave the live scope intact. The terminal job
        # journal then remains retryable under WorkflowRunner's normal rules.
        self.capture(
            apex_domain_id=apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        receipt = self.cleanup(
            apex_domain_id=apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        return bool(receipt["removed"])


def _candidate_knowledge_scope_from_report(
    report: dict[str, object],
) -> str | None:
    workflow = report.get("workflow")
    if type(workflow) is not dict:
        return None
    job_id = workflow.get("job_id")
    if type(job_id) is not int or job_id <= 0:
        return None
    return f"job-{job_id}"


def _finalize_candidate_knowledge_review(
    report: dict[str, object],
    paths: RoundPaths,
    *,
    apex_domain_id: int | None,
    capture: _CandidateKnowledgeReviewCapture | None = None,
) -> None:
    candidate_scope_id = _candidate_knowledge_scope_from_report(report)
    sections = report.get("sections")
    if (
        type(apex_domain_id) is not int
        or apex_domain_id <= 0
        or candidate_scope_id is None
        or type(sections) is not dict
    ):
        return
    try:
        review_snapshot = (
            capture.capture(
                apex_domain_id=apex_domain_id,
                candidate_scope_id=candidate_scope_id,
            )
            if capture is not None
            else _candidate_knowledge_review_snapshot(
                paths,
                apex_domain_id=apex_domain_id,
                candidate_scope_id=candidate_scope_id,
            )
        )
        if review_snapshot.get("status") != "ready":
            raise RuntimeError("candidate knowledge review snapshot is unavailable")
        sections["candidate_knowledge_review"] = review_snapshot
    except Exception as exc:
        from webarchiver.site_ai.tools import model_safe_error_message

        sections["candidate_knowledge_review"] = {
            "status": "failed",
            "error_kind": type(exc).__name__,
            "message": model_safe_error_message(exc, max_chars=500),
        }
        report["status"] = "failed"
        return
    try:
        if capture is not None:
            cleanup_receipt = capture.cleanup(
                apex_domain_id=apex_domain_id,
                candidate_scope_id=candidate_scope_id,
            )
        else:
            from webarchiver.site_ai.review_assets import (
                remove_candidate_knowledge_scope,
            )

            removed = remove_candidate_knowledge_scope(
                apex_domain_id=apex_domain_id,
                candidate_scope_id=candidate_scope_id,
            )
            cleanup_receipt = {
                "status": "ready",
                "removed": removed,
            }
        sections["candidate_knowledge_cleanup"] = cleanup_receipt
    except Exception as cleanup_error:
        sections["candidate_knowledge_cleanup"] = {
            "status": "failed",
            "error_kind": type(cleanup_error).__name__,
        }
        report["status"] = "failed"


def _reference_preflight(paths: RoundPaths) -> PreparedReferenceSnapshot:
    from webarchiver.site_ai.agent_reference import (
        build_agent_reference_tree,
        validate_agent_reference_tree,
    )

    root = paths.root / "reference-snapshot"
    forbidden = (
        TARGET_APEX,
        TARGET_SUBJECT,
        PROXY_URL,
        "127.0.0.1:20171",
        *TARGET_ENTRY_URLS,
    )
    manifest = build_agent_reference_tree(
        REPO_ROOT,
        root,
        forbidden_literals=forbidden,
    )
    validated = validate_agent_reference_tree(
        root,
        expected_sha256=str(manifest["sha256"]),
        forbidden_literals=forbidden,
    )
    section: dict[str, object] = {
        "status": "ready",
        "profile": manifest.get("profile"),
        "file_count": manifest.get("file_count"),
        "bytes": manifest.get("total_bytes"),
        "aggregate_sha256": validated.get("sha256"),
        "model_binding": "not_invoked",
    }
    return PreparedReferenceSnapshot(
        root=root,
        sha256=str(validated["sha256"]),
        section=section,
    )


def _agent_preflight(
    data_database_url: str | None,
    prepared_reference: PreparedReferenceSnapshot,
) -> dict[str, object]:
    from webarchiver.site_ai.preflight import build_site_ai_agent_preflight

    return build_site_ai_agent_preflight(
        data_database_url,
        agent_reference_root=prepared_reference.root,
        agent_reference_sha256=prepared_reference.sha256,
    )


def _bind_reference_snapshot_use(
    prepared: PreparedReferenceSnapshot,
    generator: object,
) -> None:
    used = getattr(generator, "last_reference_snapshot", None)
    if not isinstance(used, dict):
        raise RuntimeError("model generation did not report its reference snapshot")
    digest = used.get("sha256")
    if digest != prepared.sha256:
        raise RuntimeError("model generation used a different reference snapshot")
    prepared.section["model_binding"] = "verified"
    prepared.section["model_snapshot"] = {
        key: used[key]
        for key in (
            "profile",
            "file_count",
            "content_file_count",
            "sha256",
            "manifest_sha256",
        )
        if key in used
    }


_REFERENCE_ATTESTATION_ERROR_KIND = "ReferenceSnapshotAttestationFailed"
_REFERENCE_ATTESTATION_ERROR_MESSAGE = (
    "model generation reference snapshot attestation failed"
)


def _attest_reference_snapshot_use_for_report(
    report: dict[str, object],
    prepared: PreparedReferenceSnapshot | None,
    generator: object | None,
) -> None:
    """Close the reference attestation on every real-model report path.

    This helper is deliberately non-raising.  A failed attestation turns an
    otherwise successful report into a safe failure, while an existing
    workflow failure remains the primary error and receives only a bounded
    reference-section marker.
    """

    if report.get("uses_real_llm") is not True:
        return
    try:
        if prepared is None or generator is None:
            raise RuntimeError("reference attestation inputs are unavailable")
        _bind_reference_snapshot_use(prepared, generator)
    except BaseException:
        if prepared is not None:
            prepared.section["model_binding"] = "failed"
            prepared.section.pop("model_snapshot", None)
            prepared.section["model_binding_error_kind"] = (
                _REFERENCE_ATTESTATION_ERROR_KIND
            )
        if report.get("status") != "failed":
            report["status"] = "failed"
            report["error_kind"] = _REFERENCE_ATTESTATION_ERROR_KIND
            report["message"] = _REFERENCE_ATTESTATION_ERROR_MESSAGE


def _runtime_preflight(runtime: Any, apex_id: int) -> dict[str, object]:
    from webarchiver.route_packages.execution_context import current_execution_scope
    from webarchiver.site_ai.tool_live_fetch import fetch_live_url, list_fetch_routes
    from webarchiver.site_ai.tools import SiteAiToolContext

    with runtime.session_scope() as db:
        context = SiteAiToolContext(
            db=db,
            apex_domain_id=apex_id,
            apex_hostname=TARGET_APEX,
            execution_scope=current_execution_scope(),
            phase="build",
            candidate_knowledge_baseline={},
        )
        routes = list_fetch_routes(context)
        fetch_arguments = {
            "url": TARGET_ENTRY_URLS[0],
            "route_id": "pool:auto",
            "transport": "http",
        }
        fetched = fetch_live_url(context, fetch_arguments)
        attempt_count = 1
        if _retryable_preflight_fetch(fetched):
            # A fresh call reruns every public-target check. This is recovery
            # from a transient resolver observation, never a policy bypass.
            fetched = fetch_live_url(context, fetch_arguments)
            attempt_count = 2
    encoded = _json(routes)
    if PROXY_URL in encoded or "127.0.0.1:20171" in encoded:
        raise RuntimeError("proxy endpoint leaked through the route catalog")
    return {
        "status": (
            "ready"
            if routes.get("status") == "ok" and fetched.get("status") == "ok"
            else "failed"
        ),
        "routes": routes,
        "fetch": {
            key: fetched.get(key)
            for key in (
                "status",
                "transport",
                "route_id",
                "http_status",
                "content_type",
                "fetched_at",
                "body_bytes",
            )
        }
        | _preflight_fetch_diagnostics(fetched)
        | {"attempt_count": attempt_count},
    }


def _retryable_preflight_fetch(fetched: object) -> bool:
    return bool(
        isinstance(fetched, dict)
        and fetched.get("status") == "error"
        and fetched.get("error") == "network_target_blocked"
        and fetched.get("reason") in _PREFLIGHT_RETRY_REASONS
    )


def _preflight_fetch_diagnostics(fetched: object) -> dict[str, str]:
    if not isinstance(fetched, dict):
        return {}
    diagnostics: dict[str, str] = {}
    error = fetched.get("error")
    if isinstance(error, str) and error in _PREFLIGHT_FETCH_ERROR_CODES:
        diagnostics["error"] = error
    reason = fetched.get("reason")
    if isinstance(reason, str) and reason in _PREFLIGHT_FETCH_REASON_CODES:
        diagnostics["reason"] = reason
    return diagnostics


def _table_snapshot(
    runtime: Any, *, samples: set[str] | None = None
) -> dict[str, object]:
    from sqlalchemy import text

    sample_tables = samples or set()
    with runtime.session_scope() as db:
        names = list(
            db.execute(
                text(
                    "SELECT tablename FROM pg_catalog.pg_tables "
                    "WHERE schemaname = 'public' ORDER BY tablename"
                )
            ).scalars()
        )
        counts: dict[str, int] = {}
        sampled: dict[str, object] = {}
        for raw_name in names:
            name = str(raw_name)
            quoted = '"' + name.replace('"', '""') + '"'
            counts[name] = int(
                db.execute(text(f"SELECT count(*) FROM {quoted}")).scalar_one()
            )
            if name not in sample_tables:
                continue
            result = db.execute(text(f"SELECT * FROM {quoted} LIMIT 5"))
            rows = []
            for row in result.mappings():
                rows.append(
                    {str(key): _bounded_value(value) for key, value in row.items()}
                )
            sampled[name] = rows
        return {"tables": counts, "samples": sampled}


def _bounded_value(value: object) -> object:
    if isinstance(value, bytes):
        return {
            "kind": "bytes",
            "bytes": len(value),
            "head_base64": base64.b64encode(value[:64]).decode("ascii"),
        }
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value if not isinstance(value, str) else value[:1000]
    return str(value)[:1000]


def _failure_type_names(error: BaseException) -> list[str]:
    if _failure_graph_has_metrics(error):
        return ["ProviderFailure"]
    try:
        reported = getattr(error, "failure_types", ())
    except BaseException:
        reported = ()
    if type(reported) not in (list, tuple):
        reported = ()
    names: list[str] = []
    for value in (type(error).__name__, *reported):
        if type(value) is str and value.isidentifier() and value not in names:
            names.append(value)
    return names[:16]


def _failure_diagnostics(error: BaseException) -> list[dict[str, str]]:
    from webarchiver.site_ai.tools import model_safe_error_message

    suppress_messages = _failure_graph_has_metrics(error)
    pending = [error]
    seen: set[int] = set()
    diagnostics: list[dict[str, str]] = []
    seen_limit = 64
    while pending and len(seen) < seen_limit and len(diagnostics) < 16:
        current = pending.pop()
        identity = id(current)
        if identity in seen:
            continue
        seen.add(identity)
        try:
            type_name = type(current).__name__
        except BaseException:
            type_name = "BaseException"
        if suppress_messages:
            message = ""
        else:
            try:
                message = model_safe_error_message(current, max_chars=300)
            except BaseException:
                message = ""
        diagnostics.append(
            {
                "type": (
                    "ProviderFailure"
                    if suppress_messages
                    else type_name if type(type_name) is str else "BaseException"
                ),
                "message": message if type(message) is str else "",
            }
        )
        remaining = max(0, seen_limit - len(seen) - len(pending))
        if remaining:
            pending.extend(_round_budget_exception_children(current, remaining))
    return diagnostics


def _failure_graph_has_metrics(error: BaseException) -> bool:
    """Recognize provider-bearing failures without serializing diagnostics."""

    pending = [error]
    seen: set[int] = set()
    while pending and len(seen) < _RoundBudgetGenerator._EXCEPTION_GRAPH_LIMIT:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        try:
            metrics = getattr(current, "metrics", None)
        except BaseException:
            return True
        if type(metrics) is dict:
            return True
        remaining = max(
            0,
            _RoundBudgetGenerator._EXCEPTION_GRAPH_LIMIT - len(seen) - len(pending),
        )
        if remaining:
            pending.extend(_round_budget_exception_children(current, remaining))
    return False


def _failure_report_message(error: BaseException) -> str:
    if _failure_graph_has_metrics(error):
        return "provider generation failed"
    from webarchiver.site_ai.tools import model_safe_error_message

    return model_safe_error_message(error, max_chars=1000)


def _evaluation_failure_classification(
    error: BaseException,
) -> dict[str, object] | None:
    """Lift a trusted provider classification without exposing diagnostics."""

    pending = [error]
    seen: set[int] = set()
    inconclusive = False
    provider_stall = False
    quality_failure = False
    leakage_failed = False
    while pending and len(seen) < _RoundBudgetGenerator._EXCEPTION_GRAPH_LIMIT:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        try:
            metrics = getattr(current, "metrics", None)
        except BaseException:
            metrics = None
        if type(metrics) is dict:
            audit = metrics.get("model_visible_leakage_audit")
            if type(audit) is dict and audit.get("passed") is not True:
                leakage_failed = True
            inconclusive = inconclusive or metrics.get("inconclusive") is True
            provider_stall = provider_stall or metrics.get("provider_stall") is True
            quality_failure = quality_failure or metrics.get("quality_failure") is True
        remaining = max(
            0,
            _RoundBudgetGenerator._EXCEPTION_GRAPH_LIMIT - len(seen) - len(pending),
        )
        if remaining:
            pending.extend(_round_budget_exception_children(current, remaining))
    if leakage_failed or quality_failure or not inconclusive:
        return None
    return {
        "evaluation_classification": "inconclusive",
        "inconclusive": True,
        "quality_failure": False,
        "provider_stall": provider_stall,
    }


def _failure_invocation_trace(error: BaseException) -> list[dict[str, object]]:
    """Return the bounded host-only helper trace, never model feedback."""

    from webarchiver.site_ai.lifecycle_executor import (
        invocation_trace_from_failure,
    )

    return [dict(row) for row in invocation_trace_from_failure(error)]


class _RoundModelBudgetExceeded(RuntimeError):
    def __init__(self, snapshot: dict[str, object]) -> None:
        super().__init__("real-generation round cannot admit another model turn")
        self.round_budget = snapshot


class _TimeOnlyGenerator:
    """Delegate generation with one fresh wall deadline per logical model call.

    Usage is best-effort report telemetry.  Missing, truncated, or malformed
    counters never deny a fresh turn or a validation revision.
    """

    def __init__(self, delegate: object, *, timeout_seconds: float) -> None:
        if not callable(getattr(delegate, "generate", None)):
            raise TypeError("time-only delegate is invalid")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(float(timeout_seconds))
            or float(timeout_seconds) <= 0
        ):
            raise ValueError("time-only timeout must be positive and finite")
        self.delegate = delegate
        self.timeout_seconds = float(timeout_seconds)
        self._model_calls = 0
        self._invocation_observability: list[dict[str, object]] = []
        self._generation_failure: dict[str, str] | None = None
        self._seen_observability_ledgers: set[str] = set()
        self._seen_observability_bindings: set[str] = set()
        self._last_audited_candidate_invocation_index: int | None = None
        self._last_bound_audited_candidate_generation: int | None = None
        initial_history = self._raw_generation_metrics_history()
        self._history_cursor = (
            len(initial_history) if initial_history is not None else None
        )

    @property
    def last_selection_metrics(self):
        return getattr(self.delegate, "last_selection_metrics", None)

    @property
    def generation_metrics_history(self):
        try:
            history = getattr(self.delegate, "generation_metrics_history", ())
            return [copy.deepcopy(item) for item in history]
        except BaseException:
            return []

    def _raw_generation_metrics_history(self) -> list[object] | None:
        try:
            history = getattr(self.delegate, "generation_metrics_history", None)
            if type(history) not in (list, tuple):
                return None
            return list(history)
        except BaseException:
            return None

    @property
    def last_audited_candidate(self):
        return getattr(self.delegate, "last_audited_candidate", None)

    @property
    def last_audited_digest(self):
        return getattr(self.delegate, "last_audited_digest", None)

    def select_target(self, job: object):
        return self.delegate.select_target(job)

    def generation_conversation(self, job: object):
        hook = getattr(self.delegate, "generation_conversation", None)
        return nullcontext() if hook is None else hook(job)

    def admit_validation_revision(self, request: object):
        from webarchiver.site_ai.workflow_runner import (
            ValidationRevisionAdmission,
            ValidationRevisionAdmissionRequest,
        )

        if type(request) is not ValidationRevisionAdmissionRequest:
            raise TypeError("validation revision admission request is invalid")
        return ValidationRevisionAdmission.PROCEED

    def generate(self, request: object):
        self._model_calls += 1
        invocation_index = self._model_calls
        audited_generation_before = _time_only_audited_candidate_generation(
            self.delegate
        )
        audited_identity_before = _time_only_audited_candidate_identity(self.delegate)
        history_before = self._raw_generation_metrics_history()
        history_aligned = bool(
            history_before is not None
            and self._history_cursor is not None
            and len(history_before) == self._history_cursor
        )
        disposition = "error"
        try:
            result = self.delegate.generate(request)
            disposition = _time_only_generation_disposition(result)
            # Bind an ordinal only when the adapter's host-owned commit marker
            # proves that this invocation published a new audited tree.  An
            # unchanged marker deliberately keeps the prior ordinal: refusal
            # may retain that earlier draft, but must never relabel it as proof
            # produced by the refusal invocation.
            audited_generation_after = _time_only_audited_candidate_generation(
                self.delegate
            )
            audited_identity_after = _time_only_audited_candidate_identity(
                self.delegate
            )
            if (
                disposition in {"ready", "refused"}
                and audited_generation_before is not None
                and audited_generation_after == audited_generation_before + 1
                and not _time_only_same_audited_candidate_identity(
                    audited_identity_before,
                    audited_identity_after,
                )
                and _time_only_has_audited_candidate(self.delegate)
            ):
                self._last_audited_candidate_invocation_index = invocation_index
                self._last_bound_audited_candidate_generation = audited_generation_after
            elif (
                not _time_only_same_audited_candidate_identity(
                    audited_identity_before,
                    audited_identity_after,
                )
                or audited_generation_after != audited_generation_before
                or (
                    self._last_bound_audited_candidate_generation is not None
                    and audited_generation_after
                    != self._last_bound_audited_candidate_generation
                )
                or not _time_only_has_audited_candidate(self.delegate)
                or disposition == "ready"
            ):
                # A malformed jump, an uncommitted replacement, or a corrupted
                # proof tuple invalidates the previous ordinal fail-closed.
                self._last_audited_candidate_invocation_index = None
                self._last_bound_audited_candidate_generation = None
            return result
        finally:
            # Observability is telemetry, never a generation gate.  Even a
            # malformed or adversarial metrics object must not replace the
            # delegate result or exception.
            try:
                self._seal_invocation_observability(
                    invocation_index=invocation_index,
                    disposition=disposition,
                    history_aligned=history_aligned,
                )
            except BaseException:
                self._invocation_observability.append(
                    _incomplete_time_only_invocation(
                        invocation_index=invocation_index,
                        disposition=disposition,
                        last_audited_candidate_invocation_index=(
                            self._last_audited_candidate_invocation_index
                        ),
                    )
                )

    def _seal_invocation_observability(
        self,
        *,
        invocation_index: int,
        disposition: str,
        history_aligned: bool,
    ) -> None:
        history_after = self._raw_generation_metrics_history()
        metric: object | None = None
        if (
            history_aligned
            and history_after is not None
            and self._history_cursor is not None
            and len(history_after) == self._history_cursor + 1
        ):
            metric = history_after[-1]
        self._history_cursor = len(history_after) if history_after is not None else None
        row, ledger_id, binding = _time_only_invocation_observability(
            metric,
            invocation_index=invocation_index,
            disposition=disposition,
            last_audited_candidate_invocation_index=(
                self._last_audited_candidate_invocation_index
            ),
        )
        if (
            ledger_id is not None
            and binding is not None
            and (
                ledger_id in self._seen_observability_ledgers
                or binding in self._seen_observability_bindings
            )
        ):
            row = _incomplete_time_only_invocation(
                invocation_index=invocation_index,
                disposition=disposition,
                last_audited_candidate_invocation_index=(
                    self._last_audited_candidate_invocation_index
                ),
            )
            ledger_id = None
            binding = None
        if ledger_id is not None and binding is not None:
            self._seen_observability_ledgers.add(ledger_id)
            self._seen_observability_bindings.add(binding)
        self._invocation_observability.append(row)
        if disposition == "error":
            try:
                from webarchiver.site_ai.agent_workflow_adapter import (
                    agent_workflow_generation_failure,
                )

                projection = agent_workflow_generation_failure(
                    self.delegate,
                    invocation_index,
                )
            except BaseException:
                projection = None
            if projection is not None:
                self._generation_failure = dict(projection)

    def generation_failure(self) -> dict[str, str] | None:
        """Return the latest exact-ordinal host-sealed terminal failure."""

        return (
            None if self._generation_failure is None else dict(self._generation_failure)
        )

    def snapshot(self) -> dict[str, object]:
        usage = {
            "model_elapsed_seconds": 0.0,
            "tool_calls": 0,
            "exec_attempts": 0,
            "total_tokens": 0,
            "uncached_tokens": 0,
        }
        telemetry_complete = bool(
            len(self._invocation_observability) == self._model_calls
        )
        codex_turns = 0
        for row in self._invocation_observability:
            telemetry_complete = bool(
                telemetry_complete and row.get("complete") is True
            )
            delta = row.get("usage_delta")
            if row.get("usage_delta_complete") is not True or type(delta) is not dict:
                continue
            next_elapsed = usage["model_elapsed_seconds"] + float(
                delta["model_elapsed_seconds"]
            )
            if (
                not math.isfinite(next_elapsed)
                or next_elapsed > _ROUND_METRIC_COUNTER_MAX
            ):
                telemetry_complete = False
            else:
                usage["model_elapsed_seconds"] = next_elapsed
            next_codex_turns = codex_turns + int(delta["codex_turns"])
            if next_codex_turns > _ROUND_METRIC_COUNTER_MAX:
                telemetry_complete = False
            else:
                codex_turns = next_codex_turns
            for name in (
                "tool_calls",
                "exec_attempts",
                "total_tokens",
                "uncached_tokens",
            ):
                value = int(delta[name])
                if usage[name] + value > _ROUND_METRIC_COUNTER_MAX:
                    telemetry_complete = False
                    continue
                usage[name] += value
        usage["model_elapsed_seconds"] = round(
            float(usage["model_elapsed_seconds"]),
            6,
        )
        return {
            "profile": "webarchiver-site-ai-time-only-generation-v3",
            "enforcement": "per_logical_turn_deadline_only",
            "timeout_seconds_per_logical_turn": self.timeout_seconds,
            "retry_resume_share_turn_deadline": True,
            "validation_revision_gets_fresh_deadline": True,
            "model_calls": self._model_calls,
            "generation_invocations": self._model_calls,
            "codex_turns": codex_turns,
            "telemetry_rows": len(self._invocation_observability),
            "telemetry_complete": telemetry_complete,
            "usage": usage,
            "invocations": copy.deepcopy(self._invocation_observability),
        }


class _RoundBudgetGenerator:
    """Apply one cumulative host budget across fresh validation revisions."""

    _ENV = {
        "wall_seconds": "WEBARCHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS",
        "tool_calls": "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "exec_attempts": "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS",
        "total_tokens": (
            "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS"
        ),
        "uncached_tokens": (
            "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS"
        ),
    }
    _OBSERVED_KEYS = {
        "total_tokens": "cumulative_total_tokens",
        "uncached_tokens": "uncached_input_plus_output_tokens",
    }
    _EXCEPTION_GRAPH_LIMIT = 64

    def __init__(
        self,
        delegate: object,
        *,
        wall_seconds: float,
        tool_calls: int,
        exec_attempts: int | None = None,
        total_tokens: int,
        uncached_tokens: int,
        clock: Any = time.monotonic,
    ) -> None:
        if not callable(getattr(delegate, "generate", None)):
            raise TypeError("round budget delegate is invalid")
        limits: dict[str, int | float] = {
            "wall_seconds": wall_seconds,
            "tool_calls": tool_calls,
            "exec_attempts": (tool_calls if exec_attempts is None else exec_attempts),
            "total_tokens": total_tokens,
            "uncached_tokens": uncached_tokens,
        }
        if (
            isinstance(wall_seconds, bool)
            or not isinstance(wall_seconds, (int, float))
            or not math.isfinite(float(wall_seconds))
            or wall_seconds <= 0
        ):
            raise ValueError("round model wall_seconds must be positive and finite")
        for name in (
            "tool_calls",
            "exec_attempts",
            "total_tokens",
            "uncached_tokens",
        ):
            value = limits[name]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"round model {name} must be a positive integer")
        self.delegate = delegate
        self.limits = limits
        self._clock = clock
        self._started = float(clock())
        self._model_calls = 0
        self._stop_reason: str | None = None
        self._sealed_metrics: list[tuple[int, dict[str, object]]] = []
        self._sealed_receipts: list[tuple[int, str, int, dict[str, int | bool]]] = []
        self._sealed_receipt_invalid = False
        self._sealed_authoring_audits: list[
            tuple[
                int,
                str,
                list[dict[str, object]],
                dict[str, object],
            ]
        ] = []
        self._sealed_authoring_audit_claimed = False
        self._sealed_authoring_audit_invalid = False
        self._usage_complete = True
        self._history_cursor = len(self._raw_budget_history())
        self._revision_admission_checks = 0
        self._last_revision_admission: dict[str, object] | None = None
        self._revision_admission_history: list[dict[str, object]] = []
        self._revision_permit: tuple[str, str] | None = None
        self._revision_admission_rechecks = 0
        self._stopped_before_model = False

    @property
    def last_selection_metrics(self):
        return getattr(self.delegate, "last_selection_metrics", None)

    @property
    def generation_metrics_history(self):
        return [
            copy.deepcopy(metric)
            for _model_call, metric in sorted(
                self._sealed_metrics,
                key=lambda item: item[0],
            )
        ]

    @property
    def last_audited_candidate(self):
        return getattr(self.delegate, "last_audited_candidate", None)

    @property
    def last_audited_digest(self):
        return getattr(self.delegate, "last_audited_digest", None)

    def select_target(self, job: object):
        return self.delegate.select_target(job)

    def generation_conversation(self, job: object):
        hook = getattr(self.delegate, "generation_conversation", None)
        return nullcontext() if hook is None else hook(job)

    def admit_validation_revision(self, request: object):
        from webarchiver.site_ai.workflow_runner import (
            ValidationRevisionAdmission,
            ValidationRevisionAdmissionRequest,
        )

        if type(request) is not ValidationRevisionAdmissionRequest:
            raise TypeError("validation revision admission request is invalid")
        allowed = self._evaluate_revision_admission(
            candidate_digest=request.candidate_digest,
            validation_fingerprint=request.validation_fingerprint,
        )
        self._revision_permit = (
            (request.candidate_digest, request.validation_fingerprint)
            if allowed
            else None
        )
        return (
            ValidationRevisionAdmission.PROCEED
            if allowed
            else ValidationRevisionAdmission.STOP_WITH_CURRENT_CANDIDATE
        )

    def generate(self, request: object):
        revision_identity = _round_budget_revision_request_identity(request)
        is_revision = _round_budget_is_revision_request(request)
        before = self.snapshot()
        remaining = before["remaining"]
        if (
            before["exhausted"] is True
            or not isinstance(remaining, dict)
            or any(float(remaining[name]) <= 0 for name in self._ENV)
        ):
            self._revision_permit = None
            if self._stop_reason is None:
                self._stop_reason = "limit_reached"
            raise _RoundModelBudgetExceeded(self.snapshot())
        if revision_identity is not None:
            permit = self._revision_permit
            self._revision_permit = None
            if permit != revision_identity:
                self._stopped_before_model = True
                self._stop_reason = "revision_admission_permit_mismatch"
                raise _RoundModelBudgetExceeded(self.snapshot())
            self._revision_admission_rechecks += 1
            if not self._recheck_revision_admission(revision_identity):
                raise _RoundModelBudgetExceeded(self.snapshot())
        elif is_revision:
            self._revision_permit = None
            if not self._evaluate_revision_admission(
                candidate_digest=None,
                validation_fingerprint=None,
            ):
                raise _RoundModelBudgetExceeded(self.snapshot())
        else:
            self._revision_permit = None
        history_before = len(self._raw_budget_history())
        if history_before != self._history_cursor:
            self._mark_usage_unavailable()
        if not self._usage_complete:
            raise _RoundModelBudgetExceeded(self.snapshot())
        previous = {name: os.environ.get(env) for name, env in self._ENV.items()}
        os.environ[self._ENV["wall_seconds"]] = str(
            max(0.001, float(remaining["wall_seconds"]))
        )
        for name in (
            "tool_calls",
            "exec_attempts",
            "total_tokens",
            "uncached_tokens",
        ):
            os.environ[self._ENV[name]] = str(max(1, int(remaining[name])))
        self._model_calls += 1
        try:
            result = self.delegate.generate(request)
        except BaseException as exc:
            history_after = self._raw_budget_history()
            if len(history_after) == history_before + 1:
                self._history_cursor = len(history_after)
                self._seal_history_evidence(
                    history_after[-1],
                    model_call=self._model_calls,
                    expected_tool_limit=int(remaining["tool_calls"]),
                )
            elif len(history_after) == history_before:
                try:
                    evidence = _round_budget_exception_evidence(
                        exc,
                        expected_tool_limit=int(remaining["tool_calls"]),
                    )
                except BaseException:
                    # Untrusted exception diagnostics must never replace the
                    # original model-call failure.
                    self._mark_usage_unavailable()
                else:
                    (
                        metric,
                        receipts,
                        receipt_invalid,
                        audit_rows,
                        audit_claimed,
                        audit_invalid,
                    ) = evidence
                    self._seal_model_evidence(
                        model_call=self._model_calls,
                        metric=metric,
                        receipts=receipts,
                        receipt_invalid=receipt_invalid,
                        audit_rows=audit_rows,
                        audit_claimed=audit_claimed,
                        audit_invalid=audit_invalid,
                    )
            else:
                self._mark_usage_unavailable()
            raise
        else:
            history_after = self._raw_budget_history()
            if len(history_after) != history_before + 1:
                self._mark_usage_unavailable()
            else:
                self._history_cursor = len(history_after)
                self._seal_history_evidence(
                    history_after[-1],
                    model_call=self._model_calls,
                    expected_tool_limit=int(remaining["tool_calls"]),
                )
            self.snapshot()
            if not self._usage_complete:
                raise _RoundModelBudgetExceeded(self.snapshot())
            return result
        finally:
            for name, env in self._ENV.items():
                value = previous[name]
                if value is None:
                    os.environ.pop(env, None)
                else:
                    os.environ[env] = value

    def _seal_history_evidence(
        self,
        raw_metric: object,
        *,
        model_call: int,
        expected_tool_limit: int,
    ) -> None:
        metric: dict[str, object] | None = None
        receipts: list[tuple[str, int, dict[str, int | bool]]] = []
        receipt_invalid = False
        audit_rows: list[tuple[str, list[dict[str, object]], dict[str, object]]] = []
        audit_claimed = False
        audit_invalid = False
        try:
            metric = _normalize_round_budget_metric(raw_metric)
            receipt = _round_budget_metric_authoring_tool_receipt(raw_metric)
            if receipt is None:
                receipt_invalid = True
            else:
                receipts.append(receipt)
                if receipt[1] != expected_tool_limit:
                    receipt_invalid = True
            audit_claimed = bool(
                type(raw_metric) is dict and "authoring_tool_audit" in raw_metric
            )
            if audit_claimed:
                audit = _round_budget_metric_authoring_tool_audit(
                    raw_metric,
                    expected_limit=expected_tool_limit,
                )
                if audit is None:
                    audit_invalid = True
                else:
                    audit_rows.append(audit)
        except BaseException:
            metric = None
            receipt_invalid = True
            audit_invalid = bool(audit_invalid or audit_claimed)
        self._seal_model_evidence(
            model_call=model_call,
            metric=metric,
            receipts=receipts,
            receipt_invalid=receipt_invalid,
            audit_rows=audit_rows,
            audit_claimed=audit_claimed,
            audit_invalid=audit_invalid,
        )

    def _seal_model_evidence(
        self,
        *,
        model_call: int,
        metric: dict[str, object] | None,
        receipts: list[tuple[str, int, dict[str, int | bool]]],
        receipt_invalid: bool,
        audit_rows: list[tuple[str, list[dict[str, object]], dict[str, object]]],
        audit_claimed: bool,
        audit_invalid: bool,
    ) -> None:
        if metric is None:
            self._mark_usage_unavailable()
        else:
            self._sealed_metrics.append((model_call, metric))
        self._sealed_receipts.extend(
            (model_call, ledger_id, limit, usage)
            for ledger_id, limit, usage in receipts
        )
        self._sealed_receipt_invalid = bool(
            self._sealed_receipt_invalid or receipt_invalid
        )
        self._sealed_authoring_audit_claimed = bool(
            self._sealed_authoring_audit_claimed or audit_claimed
        )
        self._sealed_authoring_audit_invalid = bool(
            self._sealed_authoring_audit_invalid or audit_invalid
        )
        self._sealed_authoring_audits.extend(
            (model_call, ledger_id, events, closure)
            for ledger_id, events, closure in audit_rows
        )

    def snapshot(self) -> dict[str, object]:
        consumed = {
            "wall_seconds": max(0.0, float(self._clock()) - self._started),
            "model_elapsed_seconds": 0.0,
            "tool_calls": 0,
            "exec_attempts": 0,
            "total_tokens": 0,
            "uncached_tokens": 0,
        }
        authoring_tool_usage: dict[str, int | bool] = {
            "ledger_count": 0,
            "attempted": 0,
            "accepted": 0,
            "completed": 0,
            "failed": 0,
            "rejected": 0,
            "response_delivery_failures": 0,
            "in_flight": 0,
            "exhausted": False,
            "complete": True,
        }
        selected: list[tuple[int, object]] = sorted(
            self._sealed_metrics,
            key=lambda item: item[0],
        )
        receipt_invalid = self._sealed_receipt_invalid
        receipt_rows: dict[
            str,
            tuple[int, int, dict[str, int | bool]],
        ] = {}
        for model_call, ledger_id, receipt_limit, ledger_usage in self._sealed_receipts:
            if ledger_id in receipt_rows:
                receipt_invalid = True
                continue
            receipt_rows[ledger_id] = (
                model_call,
                receipt_limit,
                ledger_usage,
            )

        seen_provider_ledgers: set[str] = set()
        seen_receipt_ledgers: set[str] = set()
        seen_receipt_model_calls: set[int] = set()
        seen_metric_model_calls: set[int] = set()
        codex_completed_tool_calls = 0

        def add_authoring_receipt(
            model_call: int,
            ledger_id: str,
            ledger_usage: dict[str, int | bool],
        ) -> bool:
            aggregate_names = (
                "attempted",
                "accepted",
                "completed",
                "failed",
                "rejected",
                "response_delivery_failures",
                "in_flight",
            )
            next_values = {
                name: int(authoring_tool_usage[name]) + int(ledger_usage[name])
                for name in aggregate_names
            }
            next_ledger_count = int(authoring_tool_usage["ledger_count"]) + 1
            if (
                model_call in seen_receipt_model_calls
                or next_ledger_count > _ROUND_METRIC_COUNTER_MAX
                or any(
                    value > _ROUND_METRIC_COUNTER_MAX for value in next_values.values()
                )
            ):
                return False
            seen_receipt_ledgers.add(ledger_id)
            seen_receipt_model_calls.add(model_call)
            authoring_tool_usage["ledger_count"] = next_ledger_count
            authoring_tool_usage.update(next_values)
            authoring_tool_usage["exhausted"] = bool(
                authoring_tool_usage["exhausted"] or ledger_usage["exhausted"] is True
            )
            authoring_tool_usage["complete"] = bool(
                authoring_tool_usage["complete"] and ledger_usage["complete"] is True
            )
            return True

        for model_call, metric in selected:
            if (
                type(model_call) is not int
                or model_call <= 0
                or model_call > self._model_calls
                or model_call in seen_metric_model_calls
            ):
                self._mark_usage_unavailable()
                continue
            seen_metric_model_calls.add(model_call)
            try:
                elapsed = _round_budget_metric_elapsed(metric)
                counters = _round_budget_metric_counters(metric)
                ledger_id = _round_budget_metric_ledger_id(metric)
                metric_tool_limit = _round_budget_metric_tool_limit(metric)
            except BaseException:
                elapsed = None
                counters = None
                ledger_id = None
                metric_tool_limit = None
            receipt_row = receipt_rows.get(ledger_id) if ledger_id is not None else None
            effective_tool_calls = int(consumed["tool_calls"])
            expected_tool_limit = int(self.limits["tool_calls"]) - effective_tool_calls
            if (
                elapsed is None
                or counters is None
                or ledger_id is None
                or ledger_id in seen_provider_ledgers
                or ledger_id in seen_receipt_ledgers
                or receipt_row is None
                or receipt_row[0] != model_call
                or metric_tool_limit != expected_tool_limit
                or receipt_row[1] != expected_tool_limit
                or expected_tool_limit <= 0
            ):
                self._mark_usage_unavailable()
                continue
            next_elapsed = consumed["model_elapsed_seconds"] + elapsed
            next_counters = {
                name: int(consumed[name]) + int(value)
                for name, value in counters.items()
                if name != "tool_calls"
            }
            provider_tool_calls = int(counters["tool_calls"])
            effective_tool_delta = max(
                provider_tool_calls,
                int(receipt_row[2]["accepted"]),
            )
            next_effective_tool_calls = (
                int(consumed["tool_calls"]) + effective_tool_delta
            )
            next_codex_tool_calls = codex_completed_tool_calls + provider_tool_calls
            if (
                not math.isfinite(float(next_elapsed))
                or any(
                    value > _ROUND_METRIC_COUNTER_MAX
                    for value in next_counters.values()
                )
                or next_effective_tool_calls > _ROUND_METRIC_COUNTER_MAX
                or next_codex_tool_calls > _ROUND_METRIC_COUNTER_MAX
                or not add_authoring_receipt(
                    model_call,
                    ledger_id,
                    receipt_row[2],
                )
            ):
                self._mark_usage_unavailable()
                continue
            seen_provider_ledgers.add(ledger_id)
            consumed["model_elapsed_seconds"] = next_elapsed
            consumed.update(next_counters)
            consumed["tool_calls"] = next_effective_tool_calls
            codex_completed_tool_calls = next_codex_tool_calls

        if seen_metric_model_calls != set(range(1, self._model_calls + 1)):
            self._mark_usage_unavailable()

        # Preserve a sealed broker receipt for diagnostics even when the
        # provider metric is unavailable. It cannot authorize continuation:
        # the unmatched ledger makes the round usage incomplete below.
        for ledger_id, (
            model_call,
            receipt_limit,
            ledger_usage,
        ) in receipt_rows.items():
            if ledger_id in seen_receipt_ledgers:
                continue
            effective_tool_calls = int(consumed["tool_calls"])
            remaining_receipt_limit = (
                int(self.limits["tool_calls"]) - effective_tool_calls
            )
            if (
                remaining_receipt_limit <= 0
                or receipt_limit != remaining_receipt_limit
                or not add_authoring_receipt(
                    model_call,
                    ledger_id,
                    ledger_usage,
                )
            ):
                receipt_invalid = True
                continue
            consumed["tool_calls"] = effective_tool_calls + int(
                ledger_usage["accepted"]
            )
            self._mark_usage_unavailable()
        authoring_tool_usage["complete"] = bool(
            authoring_tool_usage["complete"]
            and not receipt_invalid
            and int(authoring_tool_usage["ledger_count"]) == self._model_calls
        )
        # One environment limit independently guards top-level Codex tool
        # completions and accepted broker calls. Charge the greater stream per
        # model call, then sum those charges across revisions. This avoids both
        # double-counting exec-contained MCP items and cross-turn dominance
        # changes that a max of cumulative totals would undercount.
        if authoring_tool_usage["complete"] is not True:
            self._mark_usage_unavailable()
        remaining = {
            name: max(0.0, float(limit) - float(consumed[name]))
            for name, limit in self.limits.items()
        }
        exhausted = not self._usage_complete or any(
            value <= 0 for value in remaining.values()
        )
        continuation_viable = bool(
            not exhausted
            and all(
                float(remaining[name]) >= float(floor)
                for name, floor in _REVISION_ADMISSION_FLOORS.items()
            )
        )
        stop_reason = self._stop_reason
        if stop_reason is None and exhausted:
            stop_reason = "limit_reached"
        return {
            "profile": "webarchiver-site-ai-round-model-budget-v1",
            "limits": dict(self.limits),
            "consumed": consumed,
            "remaining": remaining,
            "model_calls": self._model_calls,
            "generation_invocations": self._model_calls,
            "codex_turns": sum(
                int(metric.get("codex_turns") or 0)
                for _model_call, metric in selected
                if type(metric) is dict
                and type(metric.get("codex_turns")) is int
                and int(metric["codex_turns"]) >= 0
            ),
            "codex_completed_tool_calls": codex_completed_tool_calls,
            "authoring_tool_usage": authoring_tool_usage,
            "revision_admission": {
                "profile": "webarchiver-site-ai-revision-admission-v1",
                "floors": dict(_REVISION_ADMISSION_FLOORS),
                "checks": self._revision_admission_checks,
                "rechecks": self._revision_admission_rechecks,
                "last": (
                    None
                    if self._last_revision_admission is None
                    else dict(self._last_revision_admission)
                ),
                "history": [dict(item) for item in self._revision_admission_history],
                "continuation_viable": continuation_viable,
                "stopped_before_model": self._stopped_before_model,
            },
            "exhausted": exhausted,
            "usage_complete": self._usage_complete,
            "stop_reason": stop_reason,
        }

    def _raw_budget_history(self) -> list[object]:
        try:
            history = getattr(self.delegate, "generation_metrics_history", [])
        except BaseException:
            self._mark_usage_unavailable()
            return []
        if type(history) not in (list, tuple):
            self._mark_usage_unavailable()
            return []
        return list(history)

    def _budget_history(self, start: int = 0) -> list[object]:
        return self.generation_metrics_history[max(0, start) :]

    def authoring_tool_audit_snapshot(self) -> dict[str, object] | None:
        """Project only fixed, host-owned tool outcomes into the report."""

        claimed = bool(
            self._sealed_authoring_audit_claimed or self._sealed_authoring_audits
        )
        if not claimed:
            return None
        budget_snapshot = self.snapshot()
        budget_usage = budget_snapshot.get("authoring_tool_usage")
        complete = bool(
            not self._sealed_authoring_audit_invalid
            and budget_snapshot.get("usage_complete") is True
            and type(budget_usage) is dict
            and budget_usage.get("complete") is True
        )
        rows = list(self._sealed_authoring_audits)

        seen_ledgers: set[str] = set()
        seen_model_calls: set[int] = set()
        events: list[dict[str, object]] = []
        closures: list[dict[str, object]] = []
        for model_call, ledger_id, ledger_events, closure in sorted(
            rows,
            key=lambda item: item[0],
        ):
            if (
                type(model_call) is not int
                or model_call <= 0
                or model_call > self._model_calls
                or model_call in seen_model_calls
                or ledger_id in seen_ledgers
            ):
                complete = False
                continue
            try:
                projected_events = []
                for event in ledger_events:
                    projected_event = {
                        "model_call": model_call,
                        "sequence": event["sequence"],
                        "tool_name": event["tool_name"],
                        "operation": event["operation"],
                        "failed": event["failed"],
                        "reason_code": event["reason_code"],
                    }
                    if "request_header_names" in event:
                        projected_event["request_header_names"] = list(
                            event["request_header_names"]
                        )
                    projected_events.append(projected_event)
                projected_closure_events = [
                    {
                        key: event[key]
                        for key in (
                            "sequence",
                            "transition",
                            "candidate_digest",
                            "before_digest",
                            "after_digest",
                            "changed_file_count",
                        )
                        if key in event
                    }
                    for event in closure["events"]
                ]
                projected_closure = {
                    "model_call": model_call,
                    "profile": closure["profile"],
                    "lifetime_state": closure["lifetime_state"],
                    "state": closure["state"],
                    "events": projected_closure_events,
                }
            except BaseException:
                complete = False
                continue
            seen_model_calls.add(model_call)
            seen_ledgers.add(ledger_id)
            events.extend(projected_events)
            closures.append(projected_closure)
        complete = bool(
            complete
            and seen_model_calls == set(range(1, self._model_calls + 1))
            and len(seen_ledgers) == self._model_calls
        )
        return {
            "profile": "webarchiver-authoring-tool-audit-report-v4",
            "complete": complete,
            "ledger_count": len(seen_ledgers),
            "events": events,
            "closures": closures,
        }

    def _mark_usage_unavailable(self) -> None:
        self._usage_complete = False
        self._stop_reason = "model_call_metrics_unavailable"

    def _evaluate_revision_admission(
        self,
        *,
        candidate_digest: str | None,
        validation_fingerprint: str | None,
    ) -> bool:
        before = self.snapshot()
        remaining = before.get("remaining")
        if not isinstance(remaining, dict):
            self._stop_reason = "model_call_metrics_unavailable"
            self._stopped_before_model = True
            return False
        self._revision_admission_checks += 1
        blocked = sorted(
            name
            for name, floor in _REVISION_ADMISSION_FLOORS.items()
            if float(remaining[name]) < float(floor)
        )
        hard_exhausted = before.get("exhausted") is True
        allowed = bool(not hard_exhausted and not blocked)
        admission: dict[str, object] = {
            "allowed": allowed,
            "blocked_dimensions": blocked,
        }
        if candidate_digest is not None:
            if re.fullmatch(r"[0-9a-f]{64}", candidate_digest) is None:
                raise ValueError("revision candidate digest is invalid")
            admission["candidate_digest"] = candidate_digest
        if validation_fingerprint is not None:
            if re.fullmatch(r"[0-9a-f]{64}", validation_fingerprint) is None:
                raise ValueError("revision validation fingerprint is invalid")
            admission["validation_fingerprint"] = validation_fingerprint
        self._last_revision_admission = admission
        self._revision_admission_history.append(dict(admission))
        if (
            len(self._revision_admission_history)
            > _ROUND_REVISION_ADMISSION_HISTORY_LIMIT
        ):
            self._usage_complete = False
            self._stop_reason = "revision_admission_history_limit_reached"
            self._stopped_before_model = True
            admission["allowed"] = False
            admission["blocked_reason"] = "history_limit_reached"
            self._last_revision_admission = admission
            self._revision_admission_history[-1] = dict(admission)
            return False
        if not allowed:
            self._stopped_before_model = True
            if not hard_exhausted:
                self._stop_reason = "revision_admission_floor_unmet"
        return allowed

    def _recheck_revision_admission(
        self,
        identity: tuple[str, str],
    ) -> bool:
        before = self.snapshot()
        remaining = before.get("remaining")
        if not isinstance(remaining, dict):
            self._stop_reason = "model_call_metrics_unavailable"
            self._stopped_before_model = True
            return False
        blocked = sorted(
            name
            for name, floor in _REVISION_ADMISSION_FLOORS.items()
            if float(remaining[name]) < float(floor)
        )
        allowed = bool(before.get("exhausted") is not True and not blocked)
        if allowed:
            return True
        self._stopped_before_model = True
        if before.get("exhausted") is not True:
            self._stop_reason = "revision_admission_floor_unmet"
        current = self._last_revision_admission
        if (
            isinstance(current, dict)
            and current.get("candidate_digest") == identity[0]
            and current.get("validation_fingerprint") == identity[1]
        ):
            current["allowed"] = False
            current["blocked_dimensions"] = blocked
            if self._revision_admission_history:
                self._revision_admission_history[-1] = dict(current)
        return False


def _round_budget_is_revision_request(request: object) -> bool:
    """Recognize only host-owned validation or review repair requests."""

    try:
        validation_feedback = getattr(request, "validation_feedback", None)
        job = getattr(request, "job", None)
        review_instruction = getattr(job, "review_instruction", None)
    except BaseException:
        return False
    return bool(
        (isinstance(validation_feedback, str) and validation_feedback.strip())
        or (isinstance(review_instruction, str) and review_instruction.strip())
    )


def _round_budget_revision_request_identity(
    request: object,
) -> tuple[str, str] | None:
    """Bind a one-shot admission permit to the durable validation candidate."""

    try:
        feedback = getattr(request, "validation_feedback", None)
        job = getattr(request, "job", None)
        candidate_digest = getattr(job, "candidate_digest", None)
    except BaseException:
        return None
    if (
        not isinstance(feedback, str)
        or not feedback.strip()
        or not isinstance(candidate_digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", candidate_digest) is None
    ):
        return None
    from webarchiver.site_ai.workflow_runner import (
        _validation_feedback_fingerprint,
    )

    return candidate_digest, _validation_feedback_fingerprint(feedback)


def _attach_round_budget_report(
    report: dict[str, object],
    round_budget: _RoundBudgetGenerator,
) -> None:
    """Persist only bounded host aggregates from provider generation metrics."""

    snapshot = round_budget.snapshot()
    authoring_tool_audit = round_budget.authoring_tool_audit_snapshot()
    if authoring_tool_audit is not None:
        snapshot["authoring_tool_audit"] = authoring_tool_audit
    report["round_budget"] = snapshot
    workflow = report.get("workflow")
    if type(workflow) is not dict:
        return
    workflow.pop("generation_metrics", None)
    workflow.pop("authoring_tool_audit", None)
    workflow["authoring_tool_usage"] = dict(snapshot["authoring_tool_usage"])
    if authoring_tool_audit is not None:
        workflow["authoring_tool_audit"] = copy.deepcopy(authoring_tool_audit)


def _attach_time_only_generation_report(
    report: dict[str, object],
    generator: _TimeOnlyGenerator,
) -> None:
    snapshot = generator.snapshot()
    report.pop("generation_metrics", None)
    report.pop("authoring_tool_usage", None)
    report.pop("authoring_tool_audit", None)
    report["generation_usage"] = snapshot
    generation_failure = generator.generation_failure()
    if generation_failure is not None and report.get("status") == "failed":
        report["generation_failure"] = generation_failure
    else:
        report.pop("generation_failure", None)
    workflow = report.get("workflow")
    if type(workflow) is dict:
        workflow.pop("generation_metrics", None)
        workflow.pop("authoring_tool_usage", None)
        workflow.pop("authoring_tool_audit", None)
        workflow["generation_usage"] = copy.deepcopy(snapshot)


_TIME_ONLY_INVOCATION_PROFILE = (
    "webarchiver-site-ai-time-only-invocation-observability-v2"
)
_TIME_ONLY_DISPOSITIONS = frozenset({"ready", "refused", "error", "invalid"})
_TIME_ONLY_REFUSAL_REASON = "authoring_agent_refused"
_TIME_ONLY_USAGE_INCOMPLETE_REASON_CODES = frozenset(
    {
        "elapsed_invalid",
        "turn_count_invalid",
        "stream_missing",
        "stream_profile_invalid",
        "usage_accounting_incomplete",
        "observed_invalid",
    }
)


def _time_only_generation_disposition(result: object) -> str:
    """Map only the host enum into a low-cardinality report disposition."""

    try:
        from webarchiver.site_ai.workflow_runner import GenerationDisposition

        if result is GenerationDisposition.READY:
            return "ready"
        if result is GenerationDisposition.STOP:
            return "refused"
    except BaseException:
        pass
    return "invalid"


def _time_only_has_audited_candidate(delegate: object) -> bool:
    """Observe only the host digest identity; never inspect candidate bytes."""

    try:
        digest = getattr(delegate, "last_audited_digest", None)
        tree = getattr(delegate, "last_audited_candidate", None)
        return bool(
            type(digest) is str
            and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
            and getattr(tree, "digest", None) == digest
        )
    except BaseException:
        return False


def _time_only_audited_candidate_generation(delegate: object) -> int | None:
    """Read the adapter's monotonic proof commit marker fail-closed."""

    try:
        value = getattr(delegate, "last_audited_candidate_generation", None)
    except BaseException:
        return None
    return (
        value
        if type(value) is int and 0 <= value <= _ROUND_METRIC_COUNTER_MAX
        else None
    )


def _time_only_audited_candidate_identity(
    delegate: object,
) -> tuple[str | None, object | None, object | None] | None:
    """Return a private in-process identity for the committed proof tuple."""

    if _time_only_audited_candidate_generation(delegate) is None:
        return None
    try:
        digest = getattr(delegate, "last_audited_digest", None)
        tree = getattr(delegate, "last_audited_candidate", None)
        attestation = getattr(
            delegate,
            "last_candidate_visibility_attestation",
            None,
        )
    except BaseException:
        return None
    return (
        digest if type(digest) is str else None,
        tree,
        attestation,
    )


def _time_only_same_audited_candidate_identity(
    before: tuple[str | None, object | None, object | None] | None,
    after: tuple[str | None, object | None, object | None] | None,
) -> bool:
    """Compare proof objects by identity while retaining both generations."""

    return bool(
        before is not None
        and after is not None
        and before[0] == after[0]
        and before[1] is after[1]
        and before[2] is after[2]
    )


def _time_only_usage_observation(
    metric: object,
) -> tuple[dict[str, int | float] | None, str | None]:
    """Project bounded usage or one fixed, value-free failure reason.

    Checks are deliberately ordered so a malformed metric has one canonical
    explanation without copying provider values into the report.
    """

    elapsed = _round_budget_metric_elapsed(metric)
    if elapsed is None or elapsed > _ROUND_METRIC_COUNTER_MAX:
        return None, "elapsed_invalid"
    if type(metric) is not dict:
        return None, "elapsed_invalid"
    codex_turns = metric.get("codex_turns")
    if (
        type(codex_turns) is not int
        or codex_turns < 0
        or codex_turns > _ROUND_METRIC_COUNTER_MAX
    ):
        return None, "turn_count_invalid"
    stream = _round_budget_stream_snapshot(metric)
    if not _round_budget_dict_is_safe(stream):
        return None, "stream_missing"
    stream_profile = stream.get("profile")
    enforcement_mode = stream.get("enforcement_mode")
    if (
        type(stream_profile) is not str
        or stream_profile != "webarchiver-codex-stream-budget-v2"
        or stream.get("configured") is not True
        or stream.get("observer_attached") is not True
        or type(enforcement_mode) is not str
        or enforcement_mode != "telemetry_only"
    ):
        return None, "stream_profile_invalid"
    if stream.get("usage_accounting_complete") is not True:
        return None, "usage_accounting_incomplete"
    observed = stream.get("observed")
    if not _round_budget_dict_is_safe(observed):
        return None, "observed_invalid"
    mapping = {
        "tool_calls": "completed_tool_calls",
        "exec_attempts": "exec_attempts",
        "total_tokens": "cumulative_total_tokens",
        "uncached_tokens": "uncached_input_plus_output_tokens",
    }
    counters: dict[str, int] = {}
    for name, key in mapping.items():
        value = observed.get(key)
        if type(value) is not int or value < 0 or value > _ROUND_METRIC_COUNTER_MAX:
            return None, "observed_invalid"
        counters[name] = value
    return (
        {
            "model_elapsed_seconds": round(float(elapsed), 6),
            "codex_turns": codex_turns,
            "tool_calls": counters["tool_calls"],
            "exec_attempts": counters["exec_attempts"],
            "total_tokens": counters["total_tokens"],
            "uncached_tokens": counters["uncached_tokens"],
        },
        None,
    )


def _incomplete_time_only_invocation(
    *,
    invocation_index: int,
    disposition: str,
    last_audited_candidate_invocation_index: int | None,
    usage_delta: object | None = None,
    usage_incomplete_reason_code: str = "observed_invalid",
) -> dict[str, object]:
    safe_disposition = (
        disposition if disposition in _TIME_ONLY_DISPOSITIONS else "invalid"
    )
    safe_usage = dict(usage_delta) if type(usage_delta) is dict else None
    row: dict[str, object] = {
        "profile": _TIME_ONLY_INVOCATION_PROFILE,
        "ordinal": invocation_index,
        "disposition": safe_disposition,
        "usage_delta": safe_usage,
        "usage_delta_complete": safe_usage is not None,
        "delivery": {"complete": False},
        "tool_events": [],
        "tool_events_complete": False,
        "closure": None,
        "closure_complete": False,
        "complete": False,
    }
    if safe_usage is None:
        row["usage_incomplete_reason_code"] = (
            usage_incomplete_reason_code
            if usage_incomplete_reason_code in _TIME_ONLY_USAGE_INCOMPLETE_REASON_CODES
            else "observed_invalid"
        )
    if safe_disposition == "refused":
        row["refusal_reason_code"] = _TIME_ONLY_REFUSAL_REASON
        row["last_audited_candidate_invocation_index"] = (
            last_audited_candidate_invocation_index
        )
    return row


def _time_only_invocation_observability(
    metric: object,
    *,
    invocation_index: int,
    disposition: str,
    last_audited_candidate_invocation_index: int | None,
) -> tuple[dict[str, object], str | None, str | None]:
    """Return a detached value-free row and private replay identities.

    Ledger and binding values are returned only for in-memory uniqueness
    checks.  They are deliberately absent from the public row.
    """

    usage_delta, usage_incomplete_reason_code = _time_only_usage_observation(metric)
    incomplete = _incomplete_time_only_invocation(
        invocation_index=invocation_index,
        disposition=disposition,
        last_audited_candidate_invocation_index=(
            last_audited_candidate_invocation_index
        ),
        usage_incomplete_reason_code=(
            usage_incomplete_reason_code or "observed_invalid"
        ),
    )
    if (
        type(metric) is not dict
        or type(metric.get("generation_invocation_index")) is not int
        or metric.get("generation_invocation_index") != invocation_index
        or type(metric.get("generation_invocations")) is not int
        or metric.get("generation_invocations") != 1
    ):
        return incomplete, None, None
    binding = _round_budget_metric_usage_binding(metric)
    if binding is None:
        return incomplete, None, None
    incomplete["usage_delta"] = None if usage_delta is None else dict(usage_delta)
    incomplete["usage_delta_complete"] = usage_delta is not None
    if usage_delta is not None:
        incomplete.pop("usage_incomplete_reason_code", None)

    raw_usage = metric.get("authoring_tool_usage")
    raw_audit = metric.get("authoring_tool_audit")
    if (
        not _round_budget_dict_is_safe(raw_usage)
        or not _round_budget_dict_is_safe(raw_audit)
        or raw_usage.get("profile") != AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE
        or raw_audit.get("profile") != AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE
    ):
        return incomplete, None, None
    try:
        projection = project_sealed_authoring_audit(
            raw_audit,
            sealed_usage=raw_usage,
            expected_binding=binding,
            expected_limit=AUTHORING_TOOL_AUDIT_MAX_EVENTS,
            max_events=AUTHORING_TOOL_AUDIT_MAX_EVENTS,
        )
    except BaseException:
        projection = None
    if type(projection) is not dict:
        return incomplete, None, None
    projected_usage = projection.get("usage")
    projected_audit = projection.get("audit")
    if (
        type(projected_usage) is not dict
        or type(projected_audit) is not dict
        or projected_usage.get("profile") != AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE
        or projected_audit.get("profile") != AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE
    ):
        return incomplete, None, None
    ledger_id = projected_usage.get("ledger_id")
    raw_events = projected_audit.get("events")
    raw_closure = projected_audit.get("closure")
    if (
        type(ledger_id) is not str
        or re.fullmatch(r"[0-9a-f]{32}", ledger_id) is None
        or type(raw_events) is not list
        or type(raw_closure) is not dict
        or raw_closure.get("profile") != AUTHORING_CLOSURE_AUDIT_PROFILE
    ):
        return incomplete, None, None

    delivery = {
        "attempted": projected_usage["attempted_tool_calls"],
        "accepted": projected_usage["accepted_tool_calls"],
        "completed": projected_usage["completed_tool_calls"],
        "failed": projected_usage["failed_tool_calls"],
        "rejected": projected_usage["rejected_tool_calls"],
        "response_delivery_failures": projected_usage["response_delivery_failures"],
        "in_flight": projected_usage["in_flight_tool_calls"],
        "complete": True,
    }
    events = []
    for raw_event in raw_events:
        event = {
            "sequence": raw_event["sequence"],
            "tool_name": raw_event["tool_name"],
            "operation": raw_event["operation"],
            "failed": raw_event["failed"],
            "reason_code": raw_event["reason_code"],
        }
        if "request_header_names" in raw_event:
            event["request_header_names"] = list(raw_event["request_header_names"])
        events.append(event)
    attempted = int(delivery["attempted"])
    events_complete = len(events) == attempted
    closure_events = [
        {
            "sequence": event["sequence"],
            "transition": event["transition"],
        }
        for event in raw_closure["events"]
    ]
    closure = {
        "profile": AUTHORING_CLOSURE_AUDIT_PROFILE,
        "lifetime_state": raw_closure["lifetime_state"],
        "state": raw_closure["state"],
        "events": closure_events,
    }
    row = _incomplete_time_only_invocation(
        invocation_index=invocation_index,
        disposition=disposition,
        last_audited_candidate_invocation_index=(
            last_audited_candidate_invocation_index
        ),
        usage_delta=usage_delta,
        usage_incomplete_reason_code=(
            usage_incomplete_reason_code or "observed_invalid"
        ),
    )
    row.update(
        {
            "delivery": delivery,
            "tool_events": events,
            "tool_events_complete": events_complete,
            "closure": closure,
            "closure_complete": True,
            "complete": bool(usage_delta is not None and events_complete),
        }
    )
    return row, ledger_id, binding


def _round_budget_metric_counters(
    metric: object,
) -> dict[str, int] | None:
    """Read top-level Codex tools, outer exec attempts, and token counters."""

    if not _round_budget_dict_is_safe(metric):
        return None
    stream_budget = _round_budget_stream_snapshot(metric)
    if not _round_budget_dict_is_safe(stream_budget):
        return None
    if (
        type(stream_budget.get("profile")) is not str
        or stream_budget.get("profile") != "webarchiver-codex-stream-budget-v2"
        or type(stream_budget.get("configured")) is not bool
        or stream_budget.get("configured") is not True
        or type(stream_budget.get("observer_attached")) is not bool
        or stream_budget.get("observer_attached") is not True
        or stream_budget.get("usage_accounting_complete", True) is not True
    ):
        return None
    limits = stream_budget.get("limits")
    observed = stream_budget.get("observed")
    exec_budget = stream_budget.get("exec_attempt_budget")
    if (
        not _round_budget_dict_is_safe(limits)
        or not _round_budget_dict_is_safe(observed)
        or not _round_budget_dict_is_safe(exec_budget)
    ):
        return None
    tool_limit = limits.get("completed_tool_calls")
    exec_limit = limits.get("exec_attempts")
    provider_completed = observed.get("completed_tool_calls")
    exec_attempts = observed.get("exec_attempts")
    if any(
        type(value) is not int or value < 0 or value > _ROUND_METRIC_COUNTER_MAX
        for value in (provider_completed, exec_attempts)
    ) or any(
        type(value) is not int or value <= 0 or value > _ROUND_METRIC_COUNTER_MAX
        for value in (tool_limit, exec_limit)
    ):
        return None
    if (
        exec_budget.get("profile") != "webarchiver-codex-exec-attempt-budget-v1"
        or exec_budget.get("observer_attached") is not True
        or exec_budget.get("scan_complete") is not True
        or exec_budget.get("scan_error") is not None
        or exec_budget.get("limit") != exec_limit
        or exec_budget.get("observed") != exec_attempts
        or type(exec_budget.get("exhausted")) is not bool
        or exec_budget.get("exhausted") is not (exec_attempts >= exec_limit)
    ):
        return None
    authoring_tool_usage = _round_budget_authoring_tool_usage(
        metric,
        expected_limit=int(tool_limit),
    )
    provider_authoring_completed = _round_budget_provider_authoring_calls(metric)
    if (
        authoring_tool_usage is None
        or provider_authoring_completed is None
        or provider_authoring_completed > authoring_tool_usage["accepted"]
    ):
        # Provider projection may lose completions after cancellation, but it
        # can never prove more Site-AI MCP calls than the broker accepted.
        return None
    counters: dict[str, int] = {
        "tool_calls": int(provider_completed),
        "exec_attempts": int(exec_attempts),
    }
    for name, key in _RoundBudgetGenerator._OBSERVED_KEYS.items():
        value = observed.get(key)
        if type(value) is not int or value < 0 or value > _ROUND_METRIC_COUNTER_MAX:
            return None
        counters[name] = value
    usage_valid, recovered_tokens = _round_budget_attempt_token_counters(metric)
    if not usage_valid:
        return None
    if recovered_tokens is not None:
        observed_total = counters["total_tokens"]
        observed_uncached = counters["uncached_tokens"]
        recovered_total = recovered_tokens["total_tokens"]
        recovered_uncached = recovered_tokens["uncached_tokens"]
        if (
            recovered_total >= observed_total
            and recovered_uncached >= observed_uncached
        ):
            # A terminated Codex process can commit its final token_count to
            # the rollout after the last stdout-triggered watchdog drain.  The
            # exact, session-deduplicated attempt aggregate closes that tail.
            counters["total_tokens"] = recovered_total
            counters["uncached_tokens"] = recovered_uncached
        elif recovered_total > observed_total or recovered_uncached > observed_uncached:
            # Cumulative dimensions cannot move in opposite directions.  A
            # mixed result is not a trustworthy round ledger input.
            return None
    return counters


def _round_budget_metric_tool_limit(metric: object) -> int | None:
    if not _round_budget_dict_is_safe(metric):
        return None
    stream_budget = _round_budget_stream_snapshot(metric)
    if not _round_budget_dict_is_safe(stream_budget):
        return None
    limits = stream_budget.get("limits")
    if not _round_budget_dict_is_safe(limits):
        return None
    value = limits.get("completed_tool_calls")
    return (
        value if type(value) is int and 0 < value <= _ROUND_METRIC_COUNTER_MAX else None
    )


def _round_budget_provider_authoring_calls(
    metric: dict[str, object],
) -> int | None:
    raw_counts = metric.get("tool_name_counts")
    if not _round_budget_dict_is_safe(raw_counts):
        return None
    total = 0
    for raw_name, value in raw_counts.items():
        if type(value) is not int or value < 0 or value > _ROUND_METRIC_COUNTER_MAX:
            return None
        name = str(raw_name)
        if any(
            name == tool_name or name.endswith(f"__{tool_name}")
            for tool_name in BUILD_DIRECT_PATH_TOOL_NAMES
        ):
            total += value
            if total > _ROUND_METRIC_COUNTER_MAX:
                return None
    return total


def _round_budget_stream_snapshot(metric: dict[str, object]) -> object:
    if "stream_budget" in metric:
        return metric.get("stream_budget")
    if "turns" in metric:
        raw_turns = metric.get("turns")
        if type(raw_turns) is not list or not raw_turns:
            return None
        final_turn = raw_turns[-1]
        return (
            final_turn.get("stream_budget")
            if _round_budget_dict_is_safe(final_turn)
            else None
        )
    if "attempts" in metric:
        raw_attempts = metric.get("attempts")
        if type(raw_attempts) is not list or not raw_attempts:
            return None
        final_attempt = raw_attempts[-1]
        return (
            final_attempt.get("stream_budget")
            if _round_budget_dict_is_safe(final_attempt)
            else None
        )
    return None


def _round_budget_metric_usage_binding(metric: object) -> str | None:
    """Resolve a sealed broker binding without permitting format downgrade."""

    if not _round_budget_dict_is_safe(metric):
        return None
    run_id = metric.get("run_id")
    if (
        type(run_id) is not str
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}", run_id) is None
    ):
        return None
    new_fields = (
        "conversation_id",
        "generation_invocation_id",
        "generation_invocation_index",
        "generation_invocations",
        "codex_turns",
    )
    if not any(name in metric for name in new_fields):
        return run_id
    binding = metric.get("generation_invocation_id")
    invocation_index = metric.get("generation_invocation_index")
    if (
        type(binding) is not str
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}", binding) is None
        or type(invocation_index) is not int
        or invocation_index <= 0
        or invocation_index > _ROUND_METRIC_COUNTER_MAX
        or metric.get("conversation_id") != run_id
    ):
        return None
    return binding


def _round_budget_authoring_tool_usage(
    metric: dict[str, object],
    *,
    expected_limit: int,
) -> dict[str, int | bool] | None:
    usage = metric.get("authoring_tool_usage")
    if not _round_budget_dict_is_safe(usage):
        return None
    expected_keys = {
        "profile",
        "ledger_id",
        "usage_binding",
        "state",
        "limit",
        "attempted_tool_calls",
        "accepted_tool_calls",
        "completed_tool_calls",
        "failed_tool_calls",
        "in_flight_tool_calls",
        "rejected_tool_calls",
        "response_delivery_failures",
        "exhausted",
    }
    expected_binding = _round_budget_metric_usage_binding(metric)
    ledger_id = usage.get("ledger_id")
    if (
        set(usage) != expected_keys
        or expected_binding is None
        or type(ledger_id) is not str
        or re.fullmatch(r"[0-9a-f]{32}", ledger_id) is None
        or usage.get("profile") != "webarchiver-authoring-tool-usage-v1"
        or usage.get("usage_binding") != expected_binding
        or usage.get("state") != "sealed"
        or usage.get("limit") != expected_limit
        or type(usage.get("exhausted")) is not bool
    ):
        return None
    names = (
        "attempted_tool_calls",
        "accepted_tool_calls",
        "completed_tool_calls",
        "failed_tool_calls",
        "in_flight_tool_calls",
        "rejected_tool_calls",
        "response_delivery_failures",
    )
    values = {name: usage.get(name) for name in names}
    if any(
        type(value) is not int or value < 0 or value > _ROUND_METRIC_COUNTER_MAX
        for value in values.values()
    ):
        return None
    attempted = int(values["attempted_tool_calls"])
    accepted = int(values["accepted_tool_calls"])
    completed = int(values["completed_tool_calls"])
    failed = int(values["failed_tool_calls"])
    in_flight = int(values["in_flight_tool_calls"])
    rejected = int(values["rejected_tool_calls"])
    delivery_failures = int(values["response_delivery_failures"])
    if not (
        attempted == accepted + rejected
        and accepted == completed
        and in_flight == 0
        and failed <= completed
        and accepted <= expected_limit
        and (rejected == 0 or accepted == expected_limit)
        and delivery_failures <= attempted
        and usage.get("exhausted") is (accepted >= expected_limit)
    ):
        return None
    return {
        "attempted": attempted,
        "accepted": accepted,
        "completed": completed,
        "failed": failed,
        "rejected": rejected,
        "response_delivery_failures": delivery_failures,
        "in_flight": in_flight,
        "exhausted": bool(usage["exhausted"]),
        "complete": True,
    }


def _round_budget_metric_authoring_tool_audit(
    metric: object,
    *,
    expected_limit: int | None = None,
) -> tuple[str, list[dict[str, object]], dict[str, object]] | None:
    if not _round_budget_dict_is_safe(metric):
        return None
    usage = metric.get("authoring_tool_usage")
    audit = metric.get("authoring_tool_audit")
    expected_binding = _round_budget_metric_usage_binding(metric)
    stream_limit = _round_budget_metric_tool_limit(metric)
    if (
        not _round_budget_dict_is_safe(usage)
        or not _round_budget_dict_is_safe(audit)
        or expected_binding is None
        or stream_limit is None
    ):
        return None
    if expected_limit is None:
        expected_limit = stream_limit
    elif (
        type(expected_limit) is not int
        or expected_limit <= 0
        or expected_limit > _ROUND_METRIC_COUNTER_MAX
        or stream_limit != expected_limit
    ):
        return None
    try:
        projection = project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=expected_binding,
            expected_limit=expected_limit,
            max_events=_ROUND_METRIC_ATTEMPT_LIMIT,
        )
    except ValueError:
        return None
    if projection is None:
        return None
    projected_usage = projection.get("usage")
    projected_audit = projection.get("audit")
    if type(projected_usage) is not dict or type(projected_audit) is not dict:
        return None
    ledger_id = projected_usage.get("ledger_id")
    events = projected_audit.get("events")
    closure = projected_audit.get("closure")
    if (
        type(ledger_id) is not str
        or type(events) is not list
        or type(closure) is not dict
    ):
        return None
    return ledger_id, events, closure


def _round_budget_metric_authoring_tool_receipt(
    metric: object,
) -> tuple[str, int, dict[str, int | bool]] | None:
    """Detach one host-sealed ledger from provider stream/token evidence."""

    if not _round_budget_dict_is_safe(metric):
        return None
    usage = metric.get("authoring_tool_usage")
    if not _round_budget_dict_is_safe(usage):
        return None
    expected_limit = usage.get("limit")
    if (
        type(expected_limit) is not int
        or expected_limit <= 0
        or expected_limit > _ROUND_METRIC_COUNTER_MAX
    ):
        return None
    counters = _round_budget_authoring_tool_usage(
        metric,
        expected_limit=expected_limit,
    )
    ledger_id = usage.get("ledger_id")
    if counters is None or type(ledger_id) is not str:
        return None
    return ledger_id, expected_limit, counters


def _round_budget_metric_ledger_id(metric: object) -> str | None:
    if not _round_budget_dict_is_safe(metric):
        return None
    usage = metric.get("authoring_tool_usage")
    if not _round_budget_dict_is_safe(usage):
        return None
    ledger_id = usage.get("ledger_id")
    return (
        ledger_id
        if type(ledger_id) is str
        and re.fullmatch(r"[0-9a-f]{32}", ledger_id) is not None
        else None
    )


def _round_budget_attempt_token_counters(
    metric: dict[str, object],
) -> tuple[bool, dict[str, int] | None]:
    """Recover exact tokens from one direct Codex turn's bounded attempts.

    Returns ``(False, None)`` for a malformed claimed usage stream,
    ``(True, None)`` when this metric has no attempt usage, and otherwise the
    same session-deduplicated token totals used by the provider aggregate.
    """

    raw_attempts = metric.get("attempts")
    if raw_attempts is None:
        return True, None
    if (
        type(raw_attempts) is not list
        or len(raw_attempts) > _ROUND_METRIC_ATTEMPT_LIMIT
    ):
        return False, None

    incremental_by_group: dict[int, dict[str, int]] = {}
    cumulative_by_group: dict[int, dict[str, int]] = {}
    ungrouped = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    saw_usage = False
    for attempt in raw_attempts:
        if not _round_budget_dict_is_safe(attempt):
            return False, None
        raw_usage = attempt.get("usage")
        if raw_usage is None:
            continue
        if not _round_budget_dict_is_safe(raw_usage):
            return False, None
        parsed: dict[str, int] = {}
        for key in ("input_tokens", "cached_input_tokens", "output_tokens"):
            value = raw_usage.get(key, 0)
            if type(value) is not int or value < 0 or value > _ROUND_METRIC_COUNTER_MAX:
                return False, None
            parsed[key] = value
        if parsed["cached_input_tokens"] > parsed["input_tokens"]:
            return False, None
        declared_total = raw_usage.get("total_tokens")
        if declared_total is not None and (
            type(declared_total) is not int
            or declared_total != parsed["input_tokens"] + parsed["output_tokens"]
        ):
            return False, None
        raw_group = attempt.get("_usage_session_group")
        group = (
            raw_group
            if type(raw_group) is int and 0 < raw_group <= _ROUND_METRIC_COUNTER_MAX
            else None
        )
        cumulative = attempt.get("usage_scope") == "session_cumulative"
        if cumulative and group is None:
            return False, None
        saw_usage = True
        if group is None:
            target = ungrouped
        elif cumulative:
            cumulative_by_group[group] = parsed
            continue
        else:
            target = incremental_by_group.setdefault(
                group,
                {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0},
            )
        for key, value in parsed.items():
            target[key] += value
            if target[key] > _ROUND_METRIC_COUNTER_MAX:
                return False, None
    if not saw_usage:
        return True, None

    effective = dict(ungrouped)
    for group in incremental_by_group.keys() | cumulative_by_group.keys():
        usage = cumulative_by_group.get(group) or incremental_by_group[group]
        for key, value in usage.items():
            effective[key] += value
            if effective[key] > _ROUND_METRIC_COUNTER_MAX:
                return False, None
    total_tokens = effective["input_tokens"] + effective["output_tokens"]
    uncached_tokens = (
        effective["input_tokens"]
        - effective["cached_input_tokens"]
        + effective["output_tokens"]
    )
    if (
        total_tokens > _ROUND_METRIC_COUNTER_MAX
        or uncached_tokens > _ROUND_METRIC_COUNTER_MAX
    ):
        return False, None

    aggregate_usage = metric.get("usage")
    if not _round_budget_dict_is_safe(aggregate_usage):
        return False, None
    for key, expected in effective.items():
        if aggregate_usage.get(key, 0) != expected:
            return False, None
    if aggregate_usage.get("total_tokens", total_tokens) != total_tokens:
        return False, None
    return True, {
        "total_tokens": total_tokens,
        "uncached_tokens": uncached_tokens,
    }


def _round_budget_metric_elapsed(metric: object) -> float | None:
    if not _round_budget_dict_is_safe(metric):
        return None
    raw = metric.get("elapsed_seconds")
    if type(raw) not in (int, float):
        return None
    try:
        parsed = float(raw)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _round_budget_dict_is_safe(value: object) -> bool:
    if type(value) is not dict:
        return False
    try:
        if len(value) > _ROUND_METRIC_KEY_LIMIT:
            return False
        return all(type(key) is str for key in value)
    except BaseException:
        return False


def _normalize_round_budget_metric(metric: object) -> dict[str, object] | None:
    """Copy only the bounded counters needed by the host round ledger."""

    elapsed = _round_budget_metric_elapsed(metric)
    counters = _round_budget_metric_counters(metric)
    if elapsed is None or counters is None:
        return None
    if type(metric) is not dict:
        return None
    raw_stream = _round_budget_stream_snapshot(metric)
    if not _round_budget_dict_is_safe(raw_stream):
        return None
    raw_observed = raw_stream.get("observed")
    raw_limits = raw_stream.get("limits")
    raw_exec = raw_stream.get("exec_attempt_budget")
    raw_usage = metric.get("authoring_tool_usage")
    raw_tool_names = metric.get("tool_name_counts")
    if not all(
        _round_budget_dict_is_safe(value)
        for value in (
            raw_observed,
            raw_limits,
            raw_exec,
            raw_usage,
            raw_tool_names,
        )
    ):
        return None
    observed = {
        "completed_tool_calls": raw_observed["completed_tool_calls"],
        "exec_attempts": counters["exec_attempts"],
        "cumulative_total_tokens": counters["total_tokens"],
        "uncached_input_plus_output_tokens": counters["uncached_tokens"],
    }
    normalized = {
        "elapsed_seconds": elapsed,
        "run_id": metric["run_id"],
        "tool_name_counts": dict(raw_tool_names),
        "authoring_tool_usage": dict(raw_usage),
        "stream_budget": {
            "profile": "webarchiver-codex-stream-budget-v2",
            "configured": True,
            "observer_attached": True,
            "limits": {
                "completed_tool_calls": raw_limits["completed_tool_calls"],
                "exec_attempts": raw_limits["exec_attempts"],
            },
            "observed": observed,
            "exec_attempt_budget": dict(raw_exec),
        },
    }
    if any(
        name in metric
        for name in (
            "conversation_id",
            "generation_invocation_id",
            "generation_invocation_index",
            "generation_invocations",
            "codex_turns",
        )
    ):
        raw_codex_turns = metric.get("codex_turns")
        normalized.update(
            {
                "conversation_id": metric.get("conversation_id"),
                "generation_invocation_id": metric.get("generation_invocation_id"),
                "generation_invocation_index": metric.get(
                    "generation_invocation_index"
                ),
                "codex_turns": (
                    raw_codex_turns
                    if type(raw_codex_turns) is int
                    and 0 <= raw_codex_turns <= _ROUND_METRIC_COUNTER_MAX
                    else 0
                ),
            }
        )
    return normalized


def _round_budget_exception_evidence(
    error: BaseException,
    *,
    expected_tool_limit: int,
) -> tuple[
    dict[str, object] | None,
    list[tuple[str, int, dict[str, int | bool]]],
    bool,
    list[
        tuple[
            str,
            list[dict[str, object]],
            dict[str, object],
        ]
    ],
    bool,
    bool,
]:
    """Detach counters, receipts, and projected audits in one bounded walk."""

    if (
        type(expected_tool_limit) is not int
        or expected_tool_limit <= 0
        or expected_tool_limit > _ROUND_METRIC_COUNTER_MAX
    ):
        raise ValueError("expected tool limit must be a bounded positive integer")

    pending = [error]
    seen: set[int] = set()
    provider_metric: dict[str, object] | None = None
    receipts: list[tuple[str, int, dict[str, int | bool]]] = []
    seen_receipt_ledgers: set[str] = set()
    receipt_invalid = False
    audit_rows: list[tuple[str, list[dict[str, object]], dict[str, object]]] = []
    seen_audit_ledgers: set[str] = set()
    audit_claimed = False
    audit_invalid = False
    while pending and len(seen) < _RoundBudgetGenerator._EXCEPTION_GRAPH_LIMIT:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        try:
            raw_metrics = getattr(current, "metrics", None)
        except BaseException:
            raw_metrics = None
        if type(raw_metrics) is dict:
            claimed_here = False
            try:
                claimed_here = "authoring_tool_audit" in raw_metrics
            except BaseException:
                audit_claimed = True
                audit_invalid = True
            if claimed_here:
                audit_claimed = True
                row = _round_budget_metric_authoring_tool_audit(
                    raw_metrics,
                    expected_limit=expected_tool_limit,
                )
                if row is None:
                    audit_invalid = True
                else:
                    ledger_id, ledger_events, closure = row
                    if ledger_id in seen_audit_ledgers:
                        audit_invalid = True
                    else:
                        seen_audit_ledgers.add(ledger_id)
                        audit_rows.append((ledger_id, ledger_events, closure))
            try:
                receipt = _round_budget_metric_authoring_tool_receipt(raw_metrics)
                if receipt is not None:
                    ledger_id, receipt_limit, _usage = receipt
                    if (
                        receipt_limit != expected_tool_limit
                        or ledger_id in seen_receipt_ledgers
                    ):
                        receipt_invalid = True
                    else:
                        seen_receipt_ledgers.add(ledger_id)
                        receipts.append(receipt)
                elif "authoring_tool_usage" in raw_metrics:
                    receipt_invalid = True
            except BaseException:
                receipt_invalid = True
            try:
                if provider_metric is None:
                    provider_metric = _normalize_round_budget_metric(raw_metrics)
            except BaseException:
                pass
        else:
            # Provider diagnostics are untrusted and must never replace the
            # original model-call failure. No usable metric fails closed.
            pass
        remaining = max(
            0,
            _RoundBudgetGenerator._EXCEPTION_GRAPH_LIMIT - len(seen) - len(pending),
        )
        if remaining:
            pending.extend(_round_budget_exception_children(current, remaining))
    return (
        provider_metric,
        receipts,
        receipt_invalid,
        audit_rows,
        audit_claimed,
        audit_invalid,
    )


def _round_budget_exception_children(
    error: BaseException,
    limit: int,
) -> tuple[BaseException, ...]:
    if limit <= 0:
        return ()
    children: list[BaseException] = []
    for attribute in ("__cause__", "__context__"):
        try:
            child = getattr(error, attribute, None)
        except BaseException:
            continue
        if isinstance(child, BaseException):
            children.append(child)
            if len(children) >= limit:
                return tuple(children)
    try:
        nested = getattr(error, "exceptions", ())
    except BaseException:
        nested = ()
    if type(nested) is tuple:
        for child in nested[: max(0, limit - len(children))]:
            if isinstance(child, BaseException):
                children.append(child)
    return tuple(children)


def _cleanup_failed_candidate_copy(
    directory_fd: int | None,
    primary: BaseException,
) -> None:
    """Clear the owned inode; never mutate a replaceable root name."""

    cleanup_failures: list[BaseException] = []
    content_residue = directory_fd is None
    if directory_fd is not None:
        for _attempt in range(2):
            try:
                _clear_candidate_copy_directory_fd(directory_fd)
            except BaseException as exc:
                cleanup_failures.append(exc)
            try:
                with os.scandir(directory_fd) as entries:
                    content_residue = next(entries, None) is not None
            except BaseException as exc:
                cleanup_failures.append(exc)
                content_residue = True
            if not content_residue:
                break
    path_residue = directory_fd is None
    if directory_fd is not None:
        try:
            path_residue = bool(os.fstat(directory_fd).st_nlink > 0)
        except BaseException as exc:
            cleanup_failures.append(exc)
            path_residue = True

    if not content_residue and not path_residue:
        return
    details: list[str] = []
    if cleanup_failures:
        details.append(
            "cleanup raised "
            + ",".join(type(error).__name__ for error in cleanup_failures)
        )
    if content_residue:
        details.append("cleanup left candidate content")
    if path_residue:
        details.append("cleanup left the owned directory entry")
    try:
        setattr(primary, "_site_ai_candidate_copy_cleanup_incomplete", True)
        primary.add_note("candidate copy cleanup incomplete: " + "; ".join(details))
    except BaseException:
        pass


def _clear_candidate_copy_directory_fd(directory_fd: int) -> None:
    """Recursively empty one already-open directory without path traversal."""

    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    with os.scandir(directory_fd) as entries:
        names = [entry.name for entry in entries]
    for name in names:
        metadata = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if stat.S_ISDIR(metadata.st_mode):
            child_fd = os.open(name, flags, dir_fd=directory_fd)
            try:
                _clear_candidate_copy_directory_fd(child_fd)
            finally:
                os.close(child_fd)
            os.rmdir(name, dir_fd=directory_fd)
        else:
            os.unlink(name, dir_fd=directory_fd)


def _write_candidate_copy_entry_fd(directory_fd: int, entry: object) -> None:
    """Write one PackageTree entry beneath an owned directory descriptor."""

    parts = getattr(entry, "path").split("/")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    opened: list[int] = []
    parent_fd = directory_fd
    try:
        for part in parts[:-1]:
            try:
                os.mkdir(part, mode=0o700, dir_fd=parent_fd)
            except FileExistsError:
                pass
            child_fd = os.open(part, flags, dir_fd=parent_fd)
            opened.append(child_fd)
            parent_fd = child_fd
        file_fd = os.open(
            parts[-1],
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
            0o700 if getattr(entry, "executable") else 0o600,
            dir_fd=parent_fd,
        )
        try:
            payload = memoryview(getattr(entry, "data"))
            while payload:
                written = os.write(file_fd, payload)
                if written <= 0:
                    raise OSError("candidate copy write made no progress")
                payload = payload[written:]
            os.fchmod(
                file_fd,
                0o700 if getattr(entry, "executable") else 0o600,
            )
        finally:
            os.close(file_fd)
    finally:
        for opened_fd in reversed(opened):
            os.close(opened_fd)


def _copy_package_tree(tree: object, destination: Path) -> dict[str, object]:
    """Persist one audited package tree for offline report review."""

    from webarchiver.site_ai.package_tree import PackageTree

    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("candidate review destination already exists")
    temporary = Path(
        tempfile.mkdtemp(
            prefix=f".{destination.name}.tmp-",
            dir=destination.parent,
        )
    )
    temporary_fd: int | None = None
    temporary_identity: tuple[int, int] | None = None
    try:
        temporary_fd = os.open(
            temporary,
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0),
        )
        temporary_stat = os.fstat(temporary_fd)
        temporary_identity = (temporary_stat.st_dev, temporary_stat.st_ino)
        for entry in getattr(tree, "entries"):
            _write_candidate_copy_entry_fd(temporary_fd, entry)
        visible_temporary = temporary.lstat()
        if (
            visible_temporary.st_dev,
            visible_temporary.st_ino,
        ) != temporary_identity:
            raise RuntimeError("candidate review staging identity changed")
        observed = PackageTree.capture(temporary)
        observed.require_digest(getattr(tree, "digest"))
        receipt = {
            "digest": observed.digest,
            "file_count": len(observed.entries),
            "bytes": sum(len(entry.data) for entry in observed.entries),
            "files": [entry.path for entry in observed.entries],
        }
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("candidate review destination appeared")
        os.rename(temporary, destination)
        return receipt
    except BaseException as primary:
        _cleanup_failed_candidate_copy(
            temporary_fd,
            primary,
        )
        raise
    finally:
        if temporary_fd is not None:
            try:
                os.close(temporary_fd)
            except BaseException:
                pass


def _copy_candidate(
    runtime: Any, job_id: int, digest: str, destination: Path
) -> dict[str, object]:
    seal = runtime.candidates.find(job_id, digest)
    if (
        type(getattr(seal, "job_id", None)) is not int
        or seal.job_id != job_id
        or getattr(seal, "digest", None) != digest
    ):
        raise RuntimeError("candidate seal identity mismatch")
    tree = runtime.candidates.tree(seal)
    tree.require_digest(digest)
    visibility_attestation = _last_candidate_visibility_attestation(
        runtime.runner.generator,
        tree,
    )
    if visibility_attestation is None:
        raise RuntimeError("candidate visibility attestation is unavailable")
    source = "\n".join(
        entry.data.decode("utf-8", errors="replace")
        for entry in tree.entries
        if entry.path.endswith((".py", ".md", ".txt"))
    ).casefold()
    copied = _copy_package_tree(tree, destination)
    copied[CANDIDATE_VISIBILITY_ATTESTATION_KEY] = visibility_attestation
    copied["quality_signals"] = {
        "fetch_time": any(
            term in source
            for term in ("fetched_at", "observed_at", "crawl_time", "captured_at")
        ),
        "durable_progress": any(
            term in source for term in ("cursor", "watermark", "checkpoint")
        ),
        "deduplication": any(
            term in source for term in ("dedup", "unique", "on conflict")
        ),
        "periodic_entrypoint": any(
            term in source for term in ("periodic", "refresh", "discover", "plan")
        ),
        "artifact_handling": "store_artifact" in source,
    }
    return copied


def _last_audited_tree(generator: object) -> object | None:
    pending = [generator]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        tree = getattr(current, "last_audited_candidate", None)
        if tree is not None and isinstance(getattr(tree, "digest", None), str):
            return tree
        delegate = getattr(current, "delegate", None)
        if delegate is not None:
            pending.append(delegate)
    return None


def _last_candidate_visibility_attestation(
    generator: object,
    tree: object,
) -> dict[str, object] | None:
    digest = getattr(tree, "digest", None)
    entries = getattr(tree, "entries", None)
    if not isinstance(digest, str) or not isinstance(entries, tuple):
        return None
    file_count = len(entries)
    try:
        total_bytes = sum(len(entry.data) for entry in entries)
    except (AttributeError, TypeError):
        return None
    pending = [generator]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        raw = getattr(current, "last_candidate_visibility_attestation", None)
        try:
            return require_candidate_visibility_attestation(
                raw,
                candidate_digest=digest,
                file_count=file_count,
                total_bytes=total_bytes,
            )
        except CandidateVisibilityAttestationError:
            pass
        delegate = getattr(current, "delegate", None)
        if delegate is not None:
            pending.append(delegate)
    return None


def _copy_last_audited_candidate(
    generator: object,
    destination: Path,
) -> dict[str, object] | None:
    tree = _last_audited_tree(generator)
    if tree is None or destination.exists():
        return None
    visibility_attestation = _last_candidate_visibility_attestation(generator, tree)
    if visibility_attestation is None:
        return None
    copied = _copy_package_tree(tree, destination)
    copied[CANDIDATE_VISIBILITY_ATTESTATION_KEY] = visibility_attestation
    copied["source"] = "last_static_and_visibility_audited_draft"
    return copied


def _mark_finalization_failure(report: dict[str, object], error_kind: str) -> None:
    priorities = {
        "ReportFinalizationFailure": 1,
        "AgentRunExportFailure": 2,
        "ResolverCleanupFailure": 3,
        "DatabaseCleanupFailure": 4,
    }
    current = report.get("error_kind")
    if (
        error_kind == "ResolverCleanupFailure"
        and isinstance(current, str)
        and current not in priorities
    ):
        # A boundary-entry/body failure remains the primary diagnostic. The
        # canonical resolver_cleanup section independently records that the
        # external daemon could not also be proved absent.
        report["status"] = "failed"
        return
    if (
        isinstance(current, str)
        and current in priorities
        and priorities[current] >= priorities.get(error_kind, 0)
    ):
        return
    report["status"] = "failed"
    report["error_kind"] = error_kind
    report["message"] = "evaluation finalization failed"


_CANDIDATE_RECEIPT_KEYS = frozenset(
    {
        "digest",
        "file_count",
        "bytes",
        "files",
        CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    }
)
_CANDIDATE_QUALITY_SIGNAL_KEYS = frozenset(
    {
        "fetch_time",
        "durable_progress",
        "deduplication",
        "periodic_entrypoint",
        "artifact_handling",
    }
)


def _valid_candidate_receipt(value: object, *, sealed: bool) -> bool:
    if not isinstance(value, dict):
        return False
    expected_keys = _CANDIDATE_RECEIPT_KEYS | (
        {"quality_signals"} if sealed else {"source"}
    )
    if set(value) != expected_keys:
        return False
    digest = value.get("digest")
    file_count = value.get("file_count")
    byte_count = value.get("bytes")
    files = value.get("files")
    if (
        not isinstance(digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        or isinstance(file_count, bool)
        or not isinstance(file_count, int)
        or file_count <= 0
        or isinstance(byte_count, bool)
        or not isinstance(byte_count, int)
        or byte_count <= 0
        or not isinstance(files, list)
        or len(files) != file_count
    ):
        return False
    if any(
        not isinstance(path, str)
        or not path
        or path.startswith("/")
        or "\\" in path
        or any(part in {"", ".", ".."} for part in path.split("/"))
        for path in files
    ):
        return False
    if files != sorted(files, key=lambda path: path.encode("utf-8")) or len(
        set(files)
    ) != len(files):
        return False
    try:
        require_candidate_visibility_attestation(
            value.get(CANDIDATE_VISIBILITY_ATTESTATION_KEY),
            candidate_digest=digest,
            file_count=file_count,
            total_bytes=byte_count,
        )
    except CandidateVisibilityAttestationError:
        return False
    if sealed:
        signals = value.get("quality_signals")
        return bool(
            isinstance(signals, dict)
            and set(signals) == _CANDIDATE_QUALITY_SIGNAL_KEYS
            and all(isinstance(item, bool) for item in signals.values())
        )
    return value.get("source") == "last_static_and_visibility_audited_draft"


def _valid_awaiting_review_binding(
    workflow: dict[str, object],
    candidate: object,
) -> bool:
    if not isinstance(candidate, dict) or not _valid_candidate_receipt(
        candidate,
        sealed=True,
    ):
        return False
    job_id = workflow.get("job_id")
    job = workflow.get("job")
    if (
        type(job_id) is not int
        or job_id <= 0
        or not isinstance(job, dict)
        or job.get("job_id") != job_id
        or job.get("state") != "awaiting_review"
        or job.get("candidate_digest") != candidate.get("digest")
    ):
        return False
    nested_job_id = job.get("job_id")
    if type(nested_job_id) is not int or nested_job_id != job_id:
        return False
    claim_epoch = job.get("claim_epoch")
    review = job.get("review")
    reviewed_epoch = review.get("reviewed_epoch") if isinstance(review, dict) else None
    return bool(
        type(claim_epoch) is int
        and claim_epoch > 0
        and isinstance(review, dict)
        and review.get("matches_candidate") is True
        and review.get("candidate_digest") == candidate.get("digest")
        and type(reviewed_epoch) is int
        and reviewed_epoch == claim_epoch
    )


def _candidate_outcome(workflow: dict[str, object]) -> str:
    status = workflow.get("status")
    candidate = workflow.get("candidate")
    sealed_candidate = _valid_candidate_receipt(candidate, sealed=True)
    audited_draft = _valid_candidate_receipt(candidate, sealed=False)
    candidate_present = sealed_candidate or audited_draft
    if "candidate" in workflow and not candidate_present:
        return "failed_no_candidate"
    if status == "awaiting_review" and _valid_awaiting_review_binding(
        workflow,
        candidate,
    ):
        return "awaiting_review"
    if status == "refused":
        return (
            "refused_with_audited_draft"
            if candidate_present
            else "refused_no_candidate"
        )
    return "failed_with_audited_draft" if candidate_present else "failed_no_candidate"


def _trusted_workflow_failure_projection(error: BaseException) -> dict[str, str]:
    """Classify only an exact host exception type at the workflow catch point.

    Candidate exceptions cross the process boundary as host-created wrapper
    types.  Never consult an exception message, attributes, or its cause graph
    here: none of those values may choose a public classification.
    """

    from webarchiver.route_packages.gates import GateBackendError
    from webarchiver.site_ai.candidate_store import CandidateStoreError
    from webarchiver.site_ai.errors import SiteAiPlatformExecutionError
    from webarchiver.site_ai.lifecycle_contract import LifecycleContractError
    from webarchiver.site_ai.lifecycle_executor import (
        ValidationPlanEvidenceMissing,
        ValidationTargetEvidenceMissing,
    )
    from webarchiver.site_ai.package_releases import PackageReleaseError
    from webarchiver.site_ai.package_repository import PackageRepositoryError
    from webarchiver.site_ai.workflow_runner import (
        CoordinationCommitOutcomeUnknown,
        PublicationOutcomeUnknown,
        PublicationRetry,
        ValidationRevisionBudgetStop,
        ValidationStateNoProgress,
    )
    from webarchiver.site_ai.workflow_state import (
        WorkflowConflict,
        WorkflowInvariantError,
        WorkflowNotFound,
    )

    error_type = type(error)
    if error_type is ValidationStateNoProgress:
        classification = "validation_no_progress"
    elif error_type is ValidationRevisionBudgetStop:
        classification = "validation_revision_stopped"
    elif error_type in {
        LifecycleContractError,
        ValidationPlanEvidenceMissing,
        ValidationTargetEvidenceMissing,
    }:
        classification = "dynamic_candidate_failure"
    elif error_type in {
        CandidateStoreError,
        CoordinationCommitOutcomeUnknown,
        GateBackendError,
        PackageReleaseError,
        PackageRepositoryError,
        PublicationOutcomeUnknown,
        PublicationRetry,
        SiteAiPlatformExecutionError,
        WorkflowConflict,
        WorkflowInvariantError,
        WorkflowNotFound,
    }:
        classification = "workflow_infrastructure"
    else:
        classification = "unknown"
    return {
        "profile": _WORKFLOW_FAILURE_PROFILE,
        "classification": classification,
    }


def _run_once_with_host_retry(
    runtime: Any,
    job_id: int,
    *,
    retry_limit: int | None = 1,
) -> int:
    """Retry sealed infrastructure failures without invoking the model.

    ``None`` is the time-only policy: infrastructure retries do not impose a
    second count budget. The bounded/legacy path retains its single retry.
    """

    from webarchiver.site_ai.workflow_runner import PublicationRetry

    if retry_limit is not None and (
        isinstance(retry_limit, bool)
        or not isinstance(retry_limit, int)
        or retry_limit < 0
    ):
        raise ValueError("host validation retry limit must be non-negative or None")
    retries = 0
    while True:
        try:
            runtime.runner.run_once(job_id)
            return retries
        except PublicationRetry as exc:
            if retry_limit is not None and retries >= retry_limit:
                setattr(exc, "host_validation_retry_count", retries)
                raise
            retries += 1
        except BaseException as exc:
            setattr(exc, "host_validation_retry_count", retries)
            raise


def _job(runtime: Any, job_id: int) -> dict[str, object] | None:
    try:
        with runtime.session_scope() as db:
            return runtime.console_service.job(db, job_id)
    except LookupError:
        return None


def _run_workflow(
    runtime: Any,
    apex_id: int,
    paths: RoundPaths,
    *,
    host_validation_retry_limit: int | None = 1,
) -> dict[str, object]:
    with runtime.session_scope() as db:
        receipt = runtime.console_service.start_job(
            db,
            apex_domain_id=apex_id,
            operation="select",
            target_package_id=None,
            instruction=None,
        )
    job_id = int(receipt["job_id"])
    host_validation_retries = 0
    try:
        host_validation_retries = _run_once_with_host_retry(
            runtime,
            job_id,
            retry_limit=host_validation_retry_limit,
        )
    except Exception as exc:
        host_validation_retries = int(
            getattr(exc, "host_validation_retry_count", host_validation_retries)
        )
        observed = _job(runtime, job_id)
        failure: dict[str, object] = {
            "status": "failed",
            "job_id": job_id,
            "job": observed,
            "host_validation_retries": host_validation_retries,
            "failure_types": _failure_type_names(exc),
            "failure_diagnostics": _failure_diagnostics(exc),
            "workflow_failure": _trusted_workflow_failure_projection(exc),
        }
        invocation_trace = _failure_invocation_trace(exc)
        if invocation_trace:
            failure["invocation_trace"] = invocation_trace
        from webarchiver.site_ai.workflow_runner import (
            ValidationRevisionBudgetStop,
            ValidationStateNoProgress,
        )

        trusted_revision_failure = type(exc) in {
            ValidationStateNoProgress,
            ValidationRevisionBudgetStop,
        }
        if trusted_revision_failure:
            validation_feedback = getattr(exc, "validation_feedback", None)
            if isinstance(validation_feedback, str) and validation_feedback:
                failure["validation_feedback"] = validation_feedback
        if isinstance(observed, dict):
            digest = observed.get("candidate_digest")
            if isinstance(digest, str) and digest:
                try:
                    failure["candidate"] = _copy_candidate(
                        runtime,
                        job_id,
                        digest,
                        paths.report_dir / "candidate",
                    )
                except Exception as copy_error:
                    failure["candidate_copy_failure_type"] = type(copy_error).__name__
                    if (
                        getattr(
                            copy_error,
                            "_site_ai_candidate_copy_cleanup_incomplete",
                            False,
                        )
                        is True
                    ):
                        failure["candidate_copy_cleanup"] = "incomplete"
        if "candidate" not in failure:
            fallback = _copy_last_audited_candidate(
                runtime.runner.generator,
                paths.report_dir / "candidate",
            )
            if fallback is not None:
                failure["candidate"] = fallback
        if trusted_revision_failure:
            revision_control = getattr(exc, "revision_control", None)
            if isinstance(revision_control, dict):
                failure["revision_control"] = copy.deepcopy(revision_control)
        try:
            setattr(exc, "site_ai_workflow_report", failure)
            setattr(
                exc,
                "_site_ai_workflow_report_marker",
                _WORKFLOW_REPORT_MARKER,
            )
        except BaseException:
            # Host report attachment must never replace the original failure.
            pass
        raise
    observed = _job(runtime, job_id)
    if observed is None:
        refused: dict[str, object] = {
            "status": "refused",
            "job_id": job_id,
            "host_validation_retries": host_validation_retries,
        }
        fallback = _copy_last_audited_candidate(
            runtime.runner.generator,
            paths.report_dir / "candidate",
        )
        if fallback is not None:
            refused["candidate"] = fallback
        return refused
    if observed.get("state") != "awaiting_review":
        return {"status": "failed", "job_id": job_id, "job": observed}
    digest = str(observed["candidate_digest"])
    candidate = _copy_candidate(
        runtime,
        job_id,
        digest,
        paths.report_dir / "candidate",
    )
    return {
        "status": "awaiting_review",
        "job_id": job_id,
        "job": observed,
        "candidate": candidate,
        "selection_metrics": getattr(
            runtime.runner.generator, "last_selection_metrics", None
        ),
        "host_validation_retries": host_validation_retries,
    }


def _run_workflow_with_generator_restore(
    runtime: Any,
    apex_id: int,
    paths: RoundPaths,
    generator: object,
    *,
    host_validation_retry_limit: int | None = 1,
    candidate_knowledge_capture: _CandidateKnowledgeReviewCapture | None = None,
) -> dict[str, object]:
    original_generator = runtime.runner.generator
    original_candidate_knowledge_cleanup: object | None = None
    if candidate_knowledge_capture is not None:
        original_candidate_knowledge_cleanup = getattr(
            runtime.runner,
            "_candidate_knowledge_cleanup",
            None,
        )
        candidate_knowledge_capture.bind_cleanup(original_candidate_knowledge_cleanup)
    workflow_primary_exception: BaseException | None = None
    generator_replaced = False
    cleanup_replaced = False
    try:
        generator_replaced = True
        runtime.runner.generator = generator
        if candidate_knowledge_capture is not None:
            cleanup_replaced = True
            runtime.runner._candidate_knowledge_cleanup = candidate_knowledge_capture
        if host_validation_retry_limit == 1:
            return _run_workflow(runtime, apex_id, paths)
        return _run_workflow(
            runtime,
            apex_id,
            paths,
            host_validation_retry_limit=host_validation_retry_limit,
        )
    except BaseException as exc:
        workflow_primary_exception = exc
        raise
    finally:
        restore_failures: list[BaseException] = []
        if generator_replaced:
            try:
                runtime.runner.generator = original_generator
            except BaseException as exc:
                restore_failures.append(exc)
        if cleanup_replaced:
            try:
                runtime.runner._candidate_knowledge_cleanup = (
                    original_candidate_knowledge_cleanup
                )
            except BaseException as exc:
                restore_failures.append(exc)
        if workflow_primary_exception is None and restore_failures:
            if len(restore_failures) == 1:
                raise restore_failures[0]
            raise BaseExceptionGroup(
                "workflow boundary restoration failed",
                restore_failures,
            )


def _update_report_from_failure(
    report: dict[str, object],
    exc: Exception,
) -> None:
    provider_failure = _failure_graph_has_metrics(exc)
    report["status"] = "failed"
    report["error_kind"] = "ProviderFailure" if provider_failure else type(exc).__name__
    report["message"] = _failure_report_message(exc)
    try:
        cleanup_incomplete = getattr(
            exc,
            "_site_ai_candidate_copy_cleanup_incomplete",
            False,
        )
    except BaseException:
        cleanup_incomplete = False
    if cleanup_incomplete is True:
        report["candidate_copy_cleanup"] = "incomplete"
    try:
        workflow_report_marker = getattr(
            exc,
            "_site_ai_workflow_report_marker",
            None,
        )
        workflow_report = getattr(exc, "site_ai_workflow_report", None)
    except BaseException:
        workflow_report_marker = None
        workflow_report = None
    if workflow_report_marker is _WORKFLOW_REPORT_MARKER and isinstance(
        workflow_report, dict
    ):
        report["workflow"] = copy.deepcopy(workflow_report)
    if not provider_failure:
        try:
            failure_type = getattr(exc, "failure_type", None)
        except BaseException:
            failure_type = None
        if isinstance(failure_type, str) and failure_type.isidentifier():
            report["failure_type"] = failure_type
    failure_types = _failure_type_names(exc)
    if failure_types:
        report["failure_types"] = failure_types
        report["failure_diagnostics"] = _failure_diagnostics(exc)
    invocation_trace = _failure_invocation_trace(exc)
    if invocation_trace:
        report["invocation_trace"] = invocation_trace
    evaluation = _evaluation_failure_classification(exc)
    if evaluation is not None:
        report.update(evaluation)


@contextmanager
def _exclusive_round_lock() -> Iterator[None]:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor: int | None = None
    locked = False
    try:
        try:
            descriptor = os.open(REPO_ROOT, flags)
        except OSError:
            raise RuntimeError(
                "benchmark repository root must be a real directory"
            ) from None
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        locked = True
        yield
    finally:
        if descriptor is not None:
            try:
                if locked:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)


def run_round(
    *,
    round_name: str,
    mode: str,
    model: str,
    effort: str,
    timeout_seconds: int,
    preflight_round: str | None = None,
) -> dict[str, object]:
    _require_initial_experiment_contract(
        model=model,
        effort=effort,
        timeout_seconds=timeout_seconds,
    )
    with _exclusive_round_lock():
        return _run_round_locked(
            round_name=round_name,
            mode=mode,
            model=model,
            effort=effort,
            timeout_seconds=timeout_seconds,
            preflight_round=preflight_round,
        )


def _run_round_locked(
    *,
    round_name: str,
    mode: str,
    model: str,
    effort: str,
    timeout_seconds: int,
    preflight_round: str | None = None,
    _matrix_round_capability: object = None,
) -> dict[str, object]:
    if not isinstance(round_name, str) or ROUND_RE.fullmatch(round_name) is None:
        raise ValueError("round must be lowercase alphanumeric with optional hyphens")
    if mode not in {"preflight", "run"}:
        raise ValueError("mode must be preflight or run")
    matrix_round_state = _admit_locked_round_contract(
        round_name=round_name,
        mode=mode,
        model=model,
        effort=effort,
        timeout_seconds=timeout_seconds,
        preflight_round=preflight_round,
        matrix_round_capability=_matrix_round_capability,
    )
    requested_limits = _requested_limits(timeout_seconds=timeout_seconds)
    harness_sha256 = _stable_harness_sha256()
    prepared_receipt: PreparedPreflightReceipt | None = None
    if mode == "run":
        if not isinstance(preflight_round, str):
            raise ValueError("run requires a preflight round")
        if preflight_round == round_name:
            raise ValueError("run and preflight rounds must differ")
        prepared_receipt = _load_preflight_receipt(
            round_name=preflight_round,
            model=model,
            effort=effort,
            harness_sha256=harness_sha256,
            requested_limits=requested_limits,
            matrix_round_state=matrix_round_state,
        )
    elif preflight_round is not None:
        raise ValueError("preflight mode does not accept a preflight receipt")
    started = datetime.now(UTC)
    fixture = DatabaseFixture.allocate()
    paths = RoundPaths.allocate(round_name)
    report: dict[str, object] = {
        "profile": PROFILE,
        "round": round_name,
        "mode": mode,
        "model": model,
        "reasoning_effort": effort,
        "harness_sha256": harness_sha256,
        "generation_budget_profile": SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY,
        "requested_limits": requested_limits,
        "started_at": started.isoformat(),
        "uses_real_llm": False,
        "status": "failed",
        "sections": {},
    }
    if prepared_receipt is not None:
        report["sections"]["preflight_receipt"] = prepared_receipt.report_section()
    runtime: Any | None = None
    time_only_generator: _TimeOnlyGenerator | None = None
    apex_id: int | None = None
    prepared_reference: PreparedReferenceSnapshot | None = None
    approved_knowledge_snapshot: object | None = None
    model_generator: object | None = None
    candidate_knowledge_capture: _CandidateKnowledgeReviewCapture | None = None
    resolver_boundary: object | None = None
    resolver_cleanup: dict[str, object] | None = None
    primary_base_exception: BaseException | None = None
    try:
        report["sections"]["cgroup"] = _prepare_cgroup_root()
        fixture.provision()
        _configure_environment(
            fixture,
            paths,
            model=model,
            effort=effort,
            timeout_seconds=timeout_seconds,
        )
        resolver_boundary = _start_round_resolver(paths)
        resolver_cleanup = _resolver_cleanup_receipt(ready=False)
        report["sections"][_RESOLVER_CLEANUP_SECTION_NAME] = resolver_cleanup
        report = _run_round_resolver_worker(
            resolver_boundary,
            initial_report=report,
            body=lambda observation: _run_round_namespace_body(
                report=report,
                fixture=fixture,
                paths=paths,
                mode=mode,
                timeout_seconds=timeout_seconds,
                harness_sha256=harness_sha256,
                prepared_receipt=prepared_receipt,
                resolver_boundary=resolver_boundary,
                resolver_observation=observation,
            ),
        )
        return report
    except Exception as exc:
        try:
            cleanup_receipt = getattr(exc, "resolver_cleanup_receipt", None)
            if type(cleanup_receipt) is dict:
                report["sections"][_RESOLVER_CLEANUP_SECTION_NAME] = dict(
                    cleanup_receipt
                )
            _update_report_from_failure(report, exc)
        except BaseException as report_exc:
            primary_base_exception = report_exc
            raise
        return report
    except BaseException as exc:
        primary_base_exception = exc
        raise
    finally:
        deferred_base_exception: BaseException | None = None

        if resolver_boundary is not None:
            try:
                resolver_cleanup = _stop_round_resolver(resolver_boundary)
            except BaseException as exc:
                candidate = getattr(exc, "resolver_cleanup_receipt", None)
                resolver_cleanup = (
                    dict(candidate)
                    if type(candidate) is dict
                    else _resolver_cleanup_receipt(ready=False)
                )
                _mark_finalization_failure(report, "ResolverCleanupFailure")
                if (
                    primary_base_exception is None
                    and not isinstance(exc, Exception)
                    and deferred_base_exception is None
                ):
                    deferred_base_exception = exc
            try:
                sections = report.setdefault("sections", {})
                if not isinstance(sections, dict):
                    raise TypeError("report sections must be a mapping")
                sections[_RESOLVER_CLEANUP_SECTION_NAME] = resolver_cleanup
            except BaseException as exc:
                _mark_finalization_failure(report, "ReportFinalizationFailure")
                if (
                    primary_base_exception is None
                    and not isinstance(exc, Exception)
                    and deferred_base_exception is None
                ):
                    deferred_base_exception = exc

        try:
            cleanup_receipt = _validated_database_cleanup_receipt(fixture.cleanup())
        except BaseException as exc:
            cleanup_receipt = {
                "profile": "webarchiver-site-ai-database-cleanup-v1",
                "status": "failed",
                "database_absent": False,
                "roles_absent": False,
                "verified_role_count": 0,
            }
            _mark_finalization_failure(report, "DatabaseCleanupFailure")
            if (
                primary_base_exception is None
                and not isinstance(exc, Exception)
                and deferred_base_exception is None
            ):
                deferred_base_exception = exc
        try:
            sections = report.setdefault("sections", {})
            if not isinstance(sections, dict):
                raise TypeError("report sections must be a mapping")
            sections["database_cleanup"] = cleanup_receipt
        except BaseException as exc:
            _mark_finalization_failure(report, "ReportFinalizationFailure")
            if (
                primary_base_exception is None
                and not isinstance(exc, Exception)
                and deferred_base_exception is None
            ):
                deferred_base_exception = exc

        try:
            if paths.agent_runs.exists():
                shutil.copytree(
                    paths.agent_runs,
                    paths.report_dir / "agent-runs",
                    dirs_exist_ok=True,
                )
        except BaseException as exc:
            _mark_finalization_failure(report, "AgentRunExportFailure")
            if (
                primary_base_exception is None
                and not isinstance(exc, Exception)
                and deferred_base_exception is None
            ):
                deferred_base_exception = exc

        try:
            shutil.rmtree(paths.root)
        except FileNotFoundError:
            pass
        except BaseException as exc:
            _mark_finalization_failure(report, "ReportFinalizationFailure")
            if (
                primary_base_exception is None
                and not isinstance(exc, Exception)
                and deferred_base_exception is None
            ):
                deferred_base_exception = exc

        report_write_exception: BaseException | None = None
        try:
            report["finished_at"] = datetime.now(UTC).isoformat()
            report["elapsed_seconds"] = (datetime.now(UTC) - started).total_seconds()
            _write_json(paths.report_dir / "report.json", report)
        except BaseException as exc:
            _mark_finalization_failure(report, "ReportFinalizationFailure")
            if primary_base_exception is None and deferred_base_exception is None:
                report_write_exception = exc
        if primary_base_exception is None:
            if deferred_base_exception is not None:
                raise deferred_base_exception
            if report_write_exception is not None:
                raise report_write_exception


def _matrix_round_slug(model: str, effort: str) -> str:
    model_slug = model.removeprefix("gpt-5.6-")
    if model_slug not in {"luna", "terra", "sol"} or effort not in (
        _MATRIX_EFFORT_ORDER
    ):
        raise RuntimeError("matrix combination is invalid")
    return f"{model_slug}-{effort}"


def _matrix_pair_is_supported(model: str, effort: str) -> bool:
    """Use the same pair policy as the launch runtime, never two allowlists."""

    from webarchiver.site_ai.agent_codex import (
        SITE_AI_CODEX_REASONING_EFFORTS_BY_MODEL,
    )

    efforts = SITE_AI_CODEX_REASONING_EFFORTS_BY_MODEL.get(model)
    if (
        not isinstance(efforts, tuple)
        or not efforts
        or any(type(value) is not str for value in efforts)
        or len(set(efforts)) != len(efforts)
        or any(value not in _MATRIX_EFFORTS for value in efforts)
    ):
        raise RuntimeError("matrix model capability policy is unavailable")
    supported = effort in efforts
    if supported is not (model != "gpt-5.6-luna" or effort != "ultra"):
        # This experiment contract is frozen to the official/local capability
        # catalog reviewed for this one-shot run. A changed catalog requires a
        # new matrix contract, not silent mutation of the current comparison.
        raise RuntimeError("matrix model capability policy changed")
    return supported


def _unsupported_matrix_combination_result(
    *,
    index: int,
    model: str,
    effort: str,
    preflight_round: str,
    run_round: str,
    acceptance_source_set_sha256: str,
) -> _MatrixCombinationResult:
    return _MatrixCombinationResult(
        index=index,
        model=model,
        effort=effort,
        support_status="unsupported",
        preflight_round=preflight_round,
        run_round=run_round,
        preflight_status="unsupported_not_run",
        run_status="unsupported_not_run",
        candidate_outcome="unsupported_not_run",
        failure_phase=None,
        failure_classification=None,
        workflow_status=None,
        host_validation_retries=None,
        wall_elapsed_seconds=0.0,
        usage_complete=False,
        telemetry_complete=False,
        model_calls=0,
        codex_turns=0,
        model_elapsed_seconds=0.0,
        tool_calls=0,
        exec_attempts=0,
        total_tokens=0,
        uncached_tokens=0,
        production_smoke="not_run",
        business_oracle="not_run",
        candidate_review="not_run",
        quality_verdict="not_run",
        acceptance_status="not_run",
        acceptance_verdict="not_run",
        acceptance_outcome_classification="not_run",
        acceptance_observations=tuple(),
        comparison_scope=_MATRIX_COMPARISON_SCOPE,
        cost_scope=_MATRIX_COST_SCOPE,
        transport_scope=_MATRIX_TRANSPORT_SCOPE,
        acceptance_source_set_sha256=acceptance_source_set_sha256,
        samples_per_combination=0,
        input_consistency="not_applicable",
    )


def _matrix_report_path(round_name: str) -> Path:
    if type(round_name) is not str or ROUND_RE.fullmatch(round_name) is None:
        raise ValueError("matrix round identity is invalid")
    return (
        REPO_ROOT
        / ".artifacts"
        / "site-ai-real-generation"
        / round_name
        / "report.json"
    )


def _matrix_input_fingerprint_from_sections(
    sections: object,
    *,
    codex_inheritance_hmac_sha256: str,
    acceptance_source_set_sha256: str,
) -> _MatrixInputFingerprint:
    if type(sections) is not dict:
        raise RuntimeError("matrix input fingerprint is unavailable")
    if not _receipt_sha256(codex_inheritance_hmac_sha256):
        raise RuntimeError("matrix Codex inheritance seal is unavailable")
    if not _receipt_sha256(acceptance_source_set_sha256):
        raise RuntimeError("matrix acceptance source set is unavailable")
    try:
        reference = _validated_receipt_reference(sections.get("reference"))
        knowledge = _validated_receipt_knowledge(sections.get("approved_knowledge"))
        fingerprint = _MatrixInputFingerprint(
            reference_aggregate_sha256=str(reference["aggregate_sha256"]),
            reference_file_count=int(reference["file_count"]),
            reference_bytes=int(reference["bytes"]),
            approved_knowledge_aggregate_sha256=str(knowledge["aggregate_sha256"]),
            approved_knowledge_file_count=int(knowledge["files"]),
            approved_knowledge_bytes=int(knowledge["bytes"]),
            codex_inheritance_hmac_sha256=codex_inheritance_hmac_sha256,
            acceptance_source_set_sha256=acceptance_source_set_sha256,
        )
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("matrix input fingerprint is unavailable") from None
    return fingerprint


def _capture_current_codex_inheritance_hmac_sha256(
    *,
    seal_key: bytes,
) -> str:
    """Seal inherited provider transport, auth inputs and native CLI identity.

    Secret bytes are keyed before the opaque HMAC is serialized; the random
    key remains process-local and is never written. Model and reasoning effort
    are deliberately absent: they are the two experiment variables recorded
    separately in each matrix row.
    """

    from webarchiver.ai.cli_runtime import (
        _SITE_AI_CODEX_CORE_ENV_NAMES,
        _SITE_AI_CODEX_TRANSPORT_ENV_NAMES,
        site_ai_codex_allowlisted_env,
    )
    from webarchiver.site_ai.agent_codex import (
        _executable_elf_sha256,
        _native_codex_runtime_sources,
        _resolve_native_codex_helper,
        _selected_codex_provider_env_names,
        prepare_site_ai_codex_home,
    )

    if type(seal_key) is not bytes or len(seal_key) != 32:
        raise ValueError("matrix Codex inheritance seal key is invalid")

    def add(hasher: Any, label: str, payload: bytes) -> None:
        label_bytes = label.encode("ascii")
        hasher.update(len(label_bytes).to_bytes(8, "big"))
        hasher.update(label_bytes)
        hasher.update(len(payload).to_bytes(8, "big"))
        hasher.update(payload)

    try:
        source_environment = dict(os.environ)
        with tempfile.TemporaryDirectory(
            prefix="webarchiver-site-ai-matrix-codex-"
        ) as raw_root:
            isolated_home = Path(raw_root) / "codex-home"
            prepare_site_ai_codex_home(isolated_home)
            config = isolated_home / "config.toml"
            auth = isolated_home / "auth.json"
            if config.is_symlink() or not config.is_file():
                raise RuntimeError("isolated Codex provider config is unavailable")
            config_payload = config.read_bytes()
            if not config_payload or len(config_payload) > 4 * 1024 * 1024:
                raise RuntimeError("isolated Codex provider config is invalid")
            auth_present = False
            auth_payload = b""
            if auth.exists() or auth.is_symlink():
                if auth.is_symlink() or not auth.is_file():
                    raise RuntimeError("isolated Codex auth is unavailable")
                auth_payload = auth.read_bytes()
                if not auth_payload or len(auth_payload) > 16 * 1024 * 1024:
                    raise RuntimeError("isolated Codex auth is invalid")
                auth_present = True
            native_helper = _resolve_native_codex_helper()
            native_sources = _native_codex_runtime_sources(native_helper)
            if len(native_sources) != 3:
                raise RuntimeError("Codex native identity is unavailable")
            native_sha256 = tuple(
                _executable_elf_sha256(source) for source in native_sources
            )
            if any(not _receipt_sha256(value) for value in native_sha256):
                raise RuntimeError("Codex native identity is unavailable")
            provider_env_names = _selected_codex_provider_env_names(
                isolated_home
            )
            effective_child_env = site_ai_codex_allowlisted_env(
                home="/webarchiver/matrix/anonymous-home",
                codex_home="/webarchiver/matrix/anonymous-codex-home",
                base_env=source_environment,
                extra_env_names=provider_env_names,
            )
            stable_child_env_names = tuple(
                sorted(
                    {
                        "PATH",
                        *_SITE_AI_CODEX_CORE_ENV_NAMES,
                        *_SITE_AI_CODEX_TRANSPORT_ENV_NAMES,
                        *provider_env_names,
                    }
                )
            )

            hasher = hmac.new(seal_key, digestmod=hashlib.sha256)
            add(
                hasher,
                "profile",
                _MATRIX_CODEX_INHERITANCE_PROFILE.encode("ascii"),
            )
            add(hasher, "provider_config", config_payload)
            add(hasher, "auth_file_present", b"1" if auth_present else b"0")
            add(hasher, "auth_file", auth_payload)
            for role, digest in zip(
                ("codex", "code_mode_host", "packaged_zsh"),
                native_sha256,
                strict=True,
            ):
                add(hasher, "native_role", role.encode("ascii"))
                add(hasher, "native_sha256", digest.encode("ascii"))
            for name in stable_child_env_names:
                present = name in effective_child_env
                value = effective_child_env.get(name, "")
                add(hasher, "child_env_name", name.encode("utf-8"))
                add(
                    hasher,
                    "child_env_present",
                    b"1" if present else b"0",
                )
                add(
                    hasher,
                    "child_env_value",
                    value.encode("utf-8"),
                )
            return hasher.hexdigest()
    except BaseException as exc:
        if not isinstance(exc, Exception):
            raise
        raise RuntimeError("matrix Codex inheritance seal is unavailable") from None


def _load_matrix_preflight_input_fingerprint(
    *,
    round_name: str,
    model: str,
    effort: str,
    harness_sha256: str,
    codex_inheritance_seal_key: bytes,
    acceptance_source_set_sha256: str,
) -> _MatrixInputFingerprint:
    """Load one finalized preflight and project only bounded comparison inputs."""

    _require_current_acceptance_source_set(acceptance_source_set_sha256)
    encoded = _read_preflight_report_bytes(round_name)
    try:
        payload = json.loads(
            encoded.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_json_float,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        raise RuntimeError("matrix preflight receipt is unavailable") from None
    try:
        sections = _validated_preflight_report_sections(payload)
        receipt_limits = _validated_receipt_requested_limits(
            payload.get("requested_limits")
        )
        if (
            payload.get("profile") != PROFILE
            or payload.get("round") != round_name
            or payload.get("mode") != "preflight"
            or payload.get("status") != "ready"
            or payload.get("uses_real_llm") is not False
            or payload.get("model") != model
            or payload.get("reasoning_effort") != effort
            or payload.get("harness_sha256") != harness_sha256
            or not _receipt_sha256(harness_sha256)
            or receipt_limits != {"timeout_seconds": _LOGICAL_TURN_TIMEOUT_MAX_SECONDS}
            or payload.get("generation_budget_profile")
            != SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY
        ):
            raise ValueError("preflight identity mismatch")
        _validated_database_cleanup_receipt(sections.get("database_cleanup"))
        _validated_resolver_cleanup_receipt(
            sections.get(_RESOLVER_CLEANUP_SECTION_NAME)
        )
        _validated_candidate_reset_receipt(sections.get("candidate_reset"))
        resolver_config = _validated_receipt_resolver_config_generation(
            sections.get(_RESOLVER_CONFIG_SECTION_NAME)
        )
        _validated_receipt_resolver_observation(
            sections.get(_RESOLVER_OBSERVATION_SECTION_NAME),
            config_generation=resolver_config,
        )
        fingerprint = _matrix_input_fingerprint_from_sections(
            sections,
            codex_inheritance_hmac_sha256=(
                _capture_current_codex_inheritance_hmac_sha256(
                    seal_key=codex_inheritance_seal_key,
                )
            ),
            acceptance_source_set_sha256=acceptance_source_set_sha256,
        )
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("matrix preflight receipt is unavailable") from None
    _require_current_acceptance_source_set(acceptance_source_set_sha256)
    return fingerprint


def _capture_current_matrix_input_fingerprint(
    *,
    codex_inheritance_seal_key: bytes,
    acceptance_source_set_sha256: str,
) -> _MatrixInputFingerprint:
    """Freshly rebuild both model-input trees without exposing their content."""

    from webarchiver.site_ai.agent_reference import (
        build_agent_reference_tree,
        validate_agent_reference_tree,
    )
    from webarchiver.site_ai.review_assets import (
        capture_approved_knowledge_snapshot,
    )

    forbidden = (
        TARGET_APEX,
        TARGET_SUBJECT,
        PROXY_URL,
        "127.0.0.1:20171",
        *TARGET_ENTRY_URLS,
    )
    _require_current_acceptance_source_set(acceptance_source_set_sha256)
    try:
        with tempfile.TemporaryDirectory(
            prefix="webarchiver-site-ai-matrix-input-"
        ) as raw_root:
            reference_root = Path(raw_root) / "reference"
            manifest = build_agent_reference_tree(
                REPO_ROOT,
                reference_root,
                forbidden_literals=forbidden,
            )
            validated = validate_agent_reference_tree(
                reference_root,
                expected_sha256=str(manifest["sha256"]),
                forbidden_literals=forbidden,
            )
            reference = {
                "status": "ready",
                "profile": manifest.get("profile"),
                "file_count": manifest.get("file_count"),
                "bytes": manifest.get("total_bytes"),
                "aggregate_sha256": validated.get("sha256"),
                "model_binding": "not_invoked",
            }
            knowledge_snapshot = capture_approved_knowledge_snapshot()
            knowledge = _approved_knowledge_preflight(snapshot=knowledge_snapshot)
            knowledge["runtime_binding"] = "verified"
            fingerprint = _matrix_input_fingerprint_from_sections(
                {
                    "reference": reference,
                    "approved_knowledge": knowledge,
                },
                codex_inheritance_hmac_sha256=(
                    _capture_current_codex_inheritance_hmac_sha256(
                        seal_key=codex_inheritance_seal_key,
                    )
                ),
                acceptance_source_set_sha256=acceptance_source_set_sha256,
            )
    except BaseException as exc:
        if not isinstance(exc, Exception):
            raise
        raise RuntimeError("matrix input fingerprint is unavailable") from None
    _require_current_acceptance_source_set(acceptance_source_set_sha256)
    return fingerprint


def _require_matrix_input_consistency(
    baseline: _MatrixInputFingerprint,
    observed: _MatrixInputFingerprint,
) -> None:
    if (
        type(baseline) is not _MatrixInputFingerprint
        or type(observed) is not _MatrixInputFingerprint
        or observed != baseline
    ):
        raise RuntimeError("matrix model inputs changed between combinations")
    _require_current_acceptance_source_set(
        baseline.acceptance_source_set_sha256
    )


def _bounded_matrix_count(value: object, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum or value > _ROUND_METRIC_COUNTER_MAX:
        raise RuntimeError("matrix generation scalar projection is unavailable")
    return value


def _bounded_matrix_number(value: object) -> float:
    if (
        type(value) not in {int, float}
        or isinstance(value, bool)
        or float(value) < 0.0
        or not math.isfinite(float(value))
    ):
        raise RuntimeError("matrix generation scalar projection is unavailable")
    return float(value)


def _project_matrix_generation_scalars(
    projection: object,
    *,
    round_name: str,
    model: str,
    effort: str,
) -> _MatrixGenerationScalars:
    """Copy only fixed scalar fields from a detached safe report projection."""

    from webarchiver.site_ai.safe_report_projection import (
        SAFE_REPORT_PROJECTION_PROFILE,
    )

    if type(projection) is not dict or projection.get("profile") != (
        SAFE_REPORT_PROJECTION_PROFILE
    ):
        # Pre-admission projections are intentionally infrastructure failures:
        # no model sample or complete usage exists to compare.
        raise RuntimeError("matrix generation safe projection is unavailable")
    run = projection.get("run")
    workflow = projection.get("workflow")
    if type(run) is not dict or type(workflow) is not dict:
        raise RuntimeError("matrix generation safe projection is unavailable")
    run_status = run.get("status")
    candidate_outcome = run.get("candidate_outcome")
    elapsed_seconds = run.get("elapsed_seconds")
    if (
        run.get("round") != round_name
        or run.get("mode") != "run"
        or run.get("model") != model
        or run.get("reasoning_effort") != effort
        or run.get("generation_budget_profile") != "time_only"
        or run.get("uses_real_llm") is not True
        or type(run.get("requested_limits")) is not dict
        or run["requested_limits"]
        != {"timeout_seconds": _LOGICAL_TURN_TIMEOUT_MAX_SECONDS}
        or type(run_status) is not str
        or run_status not in {"complete", "failed"}
        or type(candidate_outcome) is not str
        or candidate_outcome
        not in {
            "awaiting_review",
            "failed_no_candidate",
            "failed_with_audited_draft",
            "refused_no_candidate",
            "refused_with_audited_draft",
        }
        or (
            run_status == "complete"
            and candidate_outcome
            not in {
                "awaiting_review",
                "refused_no_candidate",
                "refused_with_audited_draft",
            }
        )
        or (
            run_status == "failed"
            and candidate_outcome
            not in {"failed_no_candidate", "failed_with_audited_draft"}
        )
    ):
        raise RuntimeError("matrix generation safe projection is unavailable")
    wall_elapsed_seconds = _bounded_matrix_number(elapsed_seconds)
    workflow_status = workflow.get("status")
    host_validation_retries = workflow.get("host_validation_retries")
    if workflow_status is not None and (
        type(workflow_status) is not str
        or workflow_status not in {"awaiting_review", "failed", "refused"}
    ):
        raise RuntimeError("matrix generation safe projection is unavailable")
    if host_validation_retries is not None:
        host_validation_retries = _bounded_matrix_count(host_validation_retries)

    if projection.get("generation_usage_status") != "valid":
        raise RuntimeError("matrix generation usage is incomplete")
    usage_envelope = projection.get("generation_usage")
    if type(usage_envelope) is not dict:
        raise RuntimeError("matrix generation usage is incomplete")
    model_calls = _bounded_matrix_count(
        usage_envelope.get("model_calls"),
        minimum=1,
    )
    codex_turns = _bounded_matrix_count(
        usage_envelope.get("codex_turns"),
        minimum=1,
    )
    invocations = usage_envelope.get("invocations")
    telemetry_complete = usage_envelope.get("telemetry_complete")
    if (
        type(invocations) is not list
        or len(invocations) != model_calls
        or codex_turns < model_calls
        or type(telemetry_complete) is not bool
    ):
        raise RuntimeError("matrix generation usage is incomplete")
    usage_complete = bool(
        invocations
        and all(
            type(invocation) is dict and invocation.get("usage_delta_complete") is True
            for invocation in invocations
        )
    )
    telemetry_complete = bool(
        telemetry_complete
        and all(
            type(invocation) is dict and invocation.get("complete") is True
            for invocation in invocations
        )
    )
    if not usage_complete or not telemetry_complete:
        raise RuntimeError("matrix generation usage is incomplete")
    usage = usage_envelope.get("usage")
    if type(usage) is not dict:
        raise RuntimeError("matrix generation usage is incomplete")
    model_elapsed_seconds = _bounded_matrix_number(usage.get("model_elapsed_seconds"))
    tool_calls = _bounded_matrix_count(usage.get("tool_calls"))
    exec_attempts = _bounded_matrix_count(usage.get("exec_attempts"))
    total_tokens = _bounded_matrix_count(usage.get("total_tokens"))
    uncached_tokens = _bounded_matrix_count(usage.get("uncached_tokens"))
    if uncached_tokens > total_tokens:
        raise RuntimeError("matrix generation usage is incomplete")

    failure_phase: str | None = None
    failure_classification: str | None = None
    if run_status == "failed":
        failure = projection.get("failure")
        if type(failure) is not dict or set(failure) != {
            "phase",
            "classification",
        }:
            raise RuntimeError("matrix generation failure is unclassified")
        failure_phase = failure.get("phase")
        failure_classification = failure.get("classification")
        if type(failure_phase) is not str or type(failure_classification) is not str:
            raise RuntimeError("matrix generation failure is unclassified")
        if failure_classification in (_MATRIX_INFRASTRUCTURE_FAILURE_CLASSIFICATIONS):
            raise RuntimeError(
                "matrix generation stopped on infrastructure failure: "
                + failure_classification
            )
        if failure_classification not in _MATRIX_NORMAL_FAILURE_CLASSIFICATIONS:
            raise RuntimeError("matrix generation failure is unclassified")
    elif "failure" in projection:
        raise RuntimeError("matrix generation safe projection is unavailable")

    return _MatrixGenerationScalars(
        run_status=run_status,
        candidate_outcome=candidate_outcome,
        failure_phase=failure_phase,
        failure_classification=failure_classification,
        workflow_status=workflow_status,
        host_validation_retries=host_validation_retries,
        wall_elapsed_seconds=wall_elapsed_seconds,
        usage_complete=usage_complete,
        telemetry_complete=telemetry_complete,
        model_calls=model_calls,
        codex_turns=codex_turns,
        model_elapsed_seconds=model_elapsed_seconds,
        tool_calls=tool_calls,
        exec_attempts=exec_attempts,
        total_tokens=total_tokens,
        uncached_tokens=uncached_tokens,
    )


def _load_matrix_generation_scalars(
    *,
    round_name: str,
    model: str,
    effort: str,
    acceptance_source_set_sha256: str,
) -> _MatrixGenerationScalars:
    from webarchiver.site_ai.safe_report_projection import (
        load_and_project_finalized_real_generation_report,
    )

    _require_current_acceptance_source_set(acceptance_source_set_sha256)
    try:
        projection = load_and_project_finalized_real_generation_report(
            _matrix_report_path(round_name),
            expected_round=round_name,
            expected_model=model,
            expected_effort=effort,
            expected_timeout_seconds=_LOGICAL_TURN_TIMEOUT_MAX_SECONDS,
        )
        scalars = _project_matrix_generation_scalars(
            projection,
            round_name=round_name,
            model=model,
            effort=effort,
        )
    except BaseException as exc:
        if not isinstance(exc, Exception):
            raise
        if isinstance(exc, RuntimeError) and str(exc).startswith(
            "matrix generation stopped on infrastructure failure:"
        ):
            raise
        raise RuntimeError("matrix generation safe projection is unavailable") from None
    _require_current_acceptance_source_set(acceptance_source_set_sha256)
    return scalars


def _acceptance_not_run(*, quality_verdict: str) -> _MatrixAcceptanceScalars:
    return _MatrixAcceptanceScalars(
        production_smoke="not_run",
        business_oracle="not_run",
        candidate_review="not_run",
        quality_verdict=quality_verdict,
        acceptance_status="not_run",
        acceptance_verdict="not_run",
        acceptance_outcome_classification="not_run",
        acceptance_observations=tuple(),
    )


def _project_matrix_acceptance_receipt(
    receipt: object,
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_harness_sha256: str,
    expected_acceptance_source_set_sha256: str,
    qualification_callbacks: int,
    qualification_consumptions: int,
) -> _MatrixAcceptanceScalars:
    """Discard authority/bindings and copy only bounded acceptance scalars."""

    _require_current_acceptance_source_set(
        expected_acceptance_source_set_sha256
    )

    from webarchiver.site_ai.disposable_acceptance import (
        DISPOSABLE_ACCEPTANCE_PROFILE,
        DISPOSABLE_CLEANUP_PROFILE,
        ACCEPTANCE_WALL_SECONDS,
        CLEANUP_SECONDS,
        GENERATION_TIMEOUT_SECONDS,
        QUALIFICATION_PLAN_PROBE_ATTEMPTS,
        QUALIFICATION_PLAN_PROBES_PER_ENTRY,
        SLICE_WALL_SECONDS,
    )

    required_top_level = {
        "profile",
        "status",
        "verdict",
        "binding",
        "limits",
        "execution",
        "checks",
        "observations",
        "cleanup",
        "production_attestation",
        "formal_acceptance_performed",
        "publication_exercised",
        "outcome_classification",
    }
    if type(receipt) is not dict or set(receipt) != required_top_level:
        raise RuntimeError("matrix production acceptance receipt is invalid")
    verdict = receipt.get("verdict")
    status = receipt.get("status")
    outcome_classification = receipt.get("outcome_classification")
    if (
        receipt.get("profile") != DISPOSABLE_ACCEPTANCE_PROFILE
        or type(status) is not str
        or type(verdict) is not str
        or type(outcome_classification) is not str
        or outcome_classification
        not in (
            _MATRIX_ACCEPTANCE_CONTINUABLE_OUTCOMES
            | _MATRIX_ACCEPTANCE_INFRASTRUCTURE_OUTCOMES
        )
        or receipt.get("production_attestation") != "verified"
        or receipt.get("formal_acceptance_performed") is not False
        or receipt.get("publication_exercised") is not False
    ):
        raise RuntimeError("matrix production acceptance is inconclusive")
    if outcome_classification in _MATRIX_ACCEPTANCE_INFRASTRUCTURE_OUTCOMES:
        raise RuntimeError(
            "matrix production acceptance stopped on infrastructure failure: "
            + outcome_classification
        )
    expected_pair = {
        "qualified": ("complete", "qualified"),
        "candidate_not_qualified": ("complete", "not_qualified"),
        "candidate_failure": ("failed", "inconclusive"),
    }[outcome_classification]
    if (status, verdict) != expected_pair:
        raise RuntimeError("matrix production acceptance receipt is invalid")
    expected_consumptions = 1 if outcome_classification == "qualified" else 0
    if (
        qualification_callbacks != expected_consumptions
        or qualification_consumptions != expected_consumptions
    ):
        raise RuntimeError("matrix production qualification was inconsistent")

    binding = receipt.get("binding")
    binding_keys = {
        "generation_report_sha256",
        "generation_round",
        "model",
        "reasoning_effort",
        "generation_timeout_seconds",
        "candidate_digest",
        "candidate_file_count",
        "candidate_bytes",
        "harness_sha256",
        "target_spec_sha256",
        "acceptance_source_set_sha256",
    }
    if (
        type(binding) is not dict
        or set(binding) != binding_keys
        or not _receipt_sha256(binding.get("generation_report_sha256"))
        or binding.get("generation_round") != expected_round
        or binding.get("model") != expected_model
        or binding.get("reasoning_effort") != expected_effort
        or binding.get("generation_timeout_seconds") != GENERATION_TIMEOUT_SECONDS
        or not _receipt_sha256(binding.get("candidate_digest"))
        or not _receipt_count(
            binding.get("candidate_file_count"),
            minimum=1,
            maximum=_PREFLIGHT_RECEIPT_MAX_FILES,
        )
        or not _receipt_count(
            binding.get("candidate_bytes"),
            minimum=1,
            maximum=_PREFLIGHT_RECEIPT_MAX_CONTENT_BYTES,
        )
        or binding.get("harness_sha256") != expected_harness_sha256
        or not _receipt_sha256(binding.get("harness_sha256"))
        or binding.get("target_spec_sha256") != _target_spec_sha256()
        or binding.get("acceptance_source_set_sha256")
        != expected_acceptance_source_set_sha256
        or not _receipt_sha256(binding.get("acceptance_source_set_sha256"))
    ):
        raise RuntimeError("matrix production acceptance receipt is invalid")

    limits = receipt.get("limits")
    if (
        type(limits) is not dict
        or set(limits)
        != {
            "qualification_plan_probe_attempts",
            "qualification_plan_probes_per_entry",
            "max_seconds",
            "max_seconds_per_slice",
            "cleanup_seconds",
        }
        or limits.get("qualification_plan_probe_attempts")
        != QUALIFICATION_PLAN_PROBE_ATTEMPTS
        or limits.get("qualification_plan_probes_per_entry")
        != QUALIFICATION_PLAN_PROBES_PER_ENTRY
        or limits.get("max_seconds") != ACCEPTANCE_WALL_SECONDS
        or limits.get("max_seconds_per_slice") != SLICE_WALL_SECONDS
        or limits.get("cleanup_seconds") != CLEANUP_SECONDS
    ):
        raise RuntimeError("matrix production acceptance receipt is invalid")

    execution = receipt.get("execution")
    if type(execution) is not dict or set(execution) != {
        "started_at",
        "finished_at",
        "elapsed_seconds",
        "invocations",
        "qualification_plan_probe_attempts",
        "successful_qualification_plan_probe_attempts",
        "budget_exhausted",
        "budget_exhausted_reason",
    }:
        raise RuntimeError("matrix production acceptance receipt is invalid")
    try:
        execution_elapsed = _bounded_matrix_number(execution.get("elapsed_seconds"))
        execution_invocations = _bounded_matrix_count(execution.get("invocations"))
        probe_attempts = _bounded_matrix_count(
            execution.get("qualification_plan_probe_attempts")
        )
        successful_probes = _bounded_matrix_count(
            execution.get("successful_qualification_plan_probe_attempts")
        )
    except RuntimeError:
        raise RuntimeError("matrix production acceptance receipt is invalid") from None
    budget_exhausted = execution.get("budget_exhausted")
    budget_reason = execution.get("budget_exhausted_reason")
    if (
        type(execution.get("started_at")) is not str
        or not execution["started_at"]
        or type(execution.get("finished_at")) is not str
        or not execution["finished_at"]
        or execution_elapsed > ACCEPTANCE_WALL_SECONDS
        or execution_invocations > 1
        or probe_attempts > QUALIFICATION_PLAN_PROBE_ATTEMPTS
        or successful_probes > probe_attempts
        or type(budget_exhausted) is not bool
        or (
            budget_reason is not None
            and (
                type(budget_reason) is not str
                or re.fullmatch(r"[a-z][a-z0-9_]{0,63}\Z", budget_reason) is None
            )
        )
        or (budget_exhausted is False and budget_reason is not None)
    ):
        raise RuntimeError("matrix production acceptance receipt is invalid")
    if outcome_classification == "qualified" and (
        execution_invocations != 1
        or probe_attempts != QUALIFICATION_PLAN_PROBE_ATTEMPTS
        or successful_probes != QUALIFICATION_PLAN_PROBE_ATTEMPTS
        or budget_exhausted is not False
    ):
        raise RuntimeError("matrix production acceptance receipt is invalid")

    cleanup = receipt.get("cleanup")
    cleanup_bool_names = {
        "database_absent",
        "roles_absent",
        "candidate_absent",
        "release_absent",
        "runtime_root_absent",
        "invocation_root_absent",
        "artifact_root_absent",
        "cgroup_empty",
        "processes_absent",
        "sockets_absent",
        "accepted_ref_unchanged",
        "runtime_pointer_unchanged",
    }
    if (
        type(cleanup) is not dict
        or set(cleanup)
        != cleanup_bool_names
        | {"profile", "status", "verified_role_count", "elapsed_seconds"}
        or cleanup.get("profile") != DISPOSABLE_CLEANUP_PROFILE
        or cleanup.get("status") != "ready"
        or cleanup.get("verified_role_count") != 4
        or any(cleanup.get(name) is not True for name in cleanup_bool_names)
    ):
        raise RuntimeError("matrix production acceptance cleanup is inconclusive")
    try:
        cleanup_elapsed = _bounded_matrix_number(cleanup.get("elapsed_seconds"))
    except RuntimeError:
        raise RuntimeError(
            "matrix production acceptance cleanup is inconclusive"
        ) from None
    if cleanup_elapsed > CLEANUP_SECONDS:
        raise RuntimeError("matrix production acceptance cleanup is inconclusive")

    checks = receipt.get("checks")
    if type(checks) is not list or len(checks) != len(_MATRIX_ACCEPTANCE_CHECK_NAMES):
        raise RuntimeError("matrix production acceptance receipt is invalid")
    check_status: dict[str, str] = {}
    for expected_name, check in zip(_MATRIX_ACCEPTANCE_CHECK_NAMES, checks):
        if (
            type(check) is not dict
            or set(check) != {"name", "status"}
            or check.get("name") != expected_name
            or check.get("status") not in {"pass", "fail", "not_observed"}
        ):
            raise RuntimeError("matrix production acceptance receipt is invalid")
        check_status[expected_name] = str(check["status"])

    observations = receipt.get("observations")
    if type(observations) is not dict or set(observations) != set(
        _MATRIX_ACCEPTANCE_OBSERVATION_NAMES
    ):
        raise RuntimeError("matrix production acceptance receipt is invalid")
    projected_observations: list[tuple[str, int]] = []
    for name in _MATRIX_ACCEPTANCE_OBSERVATION_NAMES:
        try:
            count = _bounded_matrix_count(observations.get(name))
        except RuntimeError:
            raise RuntimeError(
                "matrix production acceptance receipt is invalid"
            ) from None
        projected_observations.append((name, count))
    observation_map = dict(projected_observations)
    if (
        observation_map["target_count"] != len(TARGET_ENTRY_URLS)
        or observation_map["targets_exercised"] > observation_map["target_count"]
    ):
        raise RuntimeError("matrix production acceptance receipt is invalid")

    def grouped_status(names: tuple[str, ...]) -> str:
        statuses = tuple(check_status[name] for name in names)
        if all(value == "pass" for value in statuses):
            return "passed"
        if any(value == "fail" for value in statuses):
            return "failed"
        return "not_observed"

    production_smoke = grouped_status(
        (
            "production_runtime",
            "target_coverage",
            "qualification_plan_probes",
        )
    )
    business_oracle = grouped_status(("durable_content", "fetch_time"))
    if outcome_classification == "qualified" and (
        production_smoke != "passed" or business_oracle != "passed"
    ):
        raise RuntimeError("matrix production acceptance receipt is invalid")
    projected = _MatrixAcceptanceScalars(
        production_smoke=production_smoke,
        business_oracle=business_oracle,
        candidate_review=(
            "pending_host_review"
            if outcome_classification == "qualified"
            else "not_qualified"
        ),
        quality_verdict=(
            "pending_host_review"
            if outcome_classification == "qualified"
            else "not_qualified"
        ),
        acceptance_status=status,
        acceptance_verdict=str(verdict),
        acceptance_outcome_classification=outcome_classification,
        acceptance_observations=tuple(projected_observations),
    )
    _require_current_acceptance_source_set(
        expected_acceptance_source_set_sha256
    )
    return projected


def _evaluate_matrix_combination_acceptance(
    *,
    report_path: Path,
    round_name: str,
    model: str,
    effort: str,
    harness_sha256: str,
    acceptance_source_set_sha256: str,
) -> _MatrixAcceptanceScalars:
    """Evaluate one exact candidate and destructively consume its authority."""

    from webarchiver.site_ai.disposable_acceptance import (
        AcceptanceIdentity,
        _consume_production_qualification,
        _evaluate_production_disposable_acceptance,
    )

    _require_current_acceptance_source_set(acceptance_source_set_sha256)
    qualification_callbacks = 0
    qualification_consumptions = 0

    def on_qualified(qualification: object) -> None:
        nonlocal qualification_callbacks, qualification_consumptions
        if qualification_callbacks:
            raise RuntimeError("matrix production qualification callback repeated")
        qualification_callbacks += 1

        def mark_once(callback_binding: object) -> None:
            nonlocal qualification_consumptions
            if qualification_consumptions:
                raise RuntimeError("matrix production qualification was repeated")
            projected_binding = _binding_from_production_qualification(
                callback_binding
            )
            if (
                projected_binding.acceptance_source_set_sha256
                != acceptance_source_set_sha256
            ):
                raise RuntimeError(
                    "matrix production qualification source set changed"
                )
            qualification_consumptions += 1

        _consume_production_qualification(qualification, mark_once)
        if qualification_consumptions != 1:
            raise RuntimeError("matrix production qualification was not consumed")

    receipt = _evaluate_production_disposable_acceptance(
        report_path,
        identity=AcceptanceIdentity(
            round=round_name,
            model=model,
            reasoning_effort=effort,
        ),
        on_qualified=on_qualified,
    )
    return _project_matrix_acceptance_receipt(
        receipt,
        expected_round=round_name,
        expected_model=model,
        expected_effort=effort,
        expected_harness_sha256=harness_sha256,
        expected_acceptance_source_set_sha256=acceptance_source_set_sha256,
        qualification_callbacks=qualification_callbacks,
        qualification_consumptions=qualification_consumptions,
    )


def _matrix_baseline_document(
    fingerprint: _MatrixInputFingerprint,
) -> dict[str, object]:
    if (
        type(fingerprint) is not _MatrixInputFingerprint
        or not _receipt_sha256(fingerprint.reference_aggregate_sha256)
        or not _receipt_sha256(fingerprint.approved_knowledge_aggregate_sha256)
        or not _receipt_sha256(fingerprint.codex_inheritance_hmac_sha256)
        or not _receipt_sha256(fingerprint.acceptance_source_set_sha256)
        or not _receipt_count(
            fingerprint.reference_file_count,
            minimum=1,
            maximum=_PREFLIGHT_RECEIPT_MAX_FILES,
        )
        or not _receipt_count(
            fingerprint.reference_bytes,
            minimum=1,
            maximum=_PREFLIGHT_RECEIPT_MAX_CONTENT_BYTES,
        )
        or not _receipt_count(
            fingerprint.approved_knowledge_file_count,
            minimum=1,
            maximum=_PREFLIGHT_RECEIPT_MAX_FILES,
        )
        or not _receipt_count(
            fingerprint.approved_knowledge_bytes,
            minimum=1,
            maximum=_PREFLIGHT_RECEIPT_MAX_CONTENT_BYTES,
        )
    ):
        raise RuntimeError("matrix input baseline is invalid")
    return {
        "profile": _MATRIX_BASELINE_PROFILE,
        "comparison_scope": _MATRIX_COMPARISON_SCOPE,
        "cost_scope": _MATRIX_COST_SCOPE,
        "transport_scope": _MATRIX_TRANSPORT_SCOPE,
        "samples_per_supported_combination": 1,
        "combination_order": "fixed",
        "randomized": False,
        "replicated": False,
        "acceptance_source_set_sha256": (
            fingerprint.acceptance_source_set_sha256
        ),
        "reference": {
            "aggregate_sha256": fingerprint.reference_aggregate_sha256,
            "file_count": fingerprint.reference_file_count,
            "bytes": fingerprint.reference_bytes,
        },
        "approved_knowledge": {
            "aggregate_sha256": (fingerprint.approved_knowledge_aggregate_sha256),
            "file_count": fingerprint.approved_knowledge_file_count,
            "bytes": fingerprint.approved_knowledge_bytes,
        },
        "codex_inheritance": {
            "profile": _MATRIX_CODEX_INHERITANCE_PROFILE,
            "opaque_hmac_sha256": fingerprint.codex_inheritance_hmac_sha256,
            "hmac_key_persisted": False,
            "model_and_effort_excluded": True,
            "provider_transport_included": True,
            "authentication_inputs_included": True,
            "native_runtime_identity_included": True,
            "native_runtime_elf_count": 3,
        },
    }


def _matrix_result_document(
    result: _MatrixCombinationResult,
) -> dict[str, object]:
    if (
        type(result) is not _MatrixCombinationResult
        or result.comparison_scope != _MATRIX_COMPARISON_SCOPE
        or result.cost_scope != _MATRIX_COST_SCOPE
        or result.transport_scope != _MATRIX_TRANSPORT_SCOPE
        or not _receipt_sha256(result.acceptance_source_set_sha256)
        or result.samples_per_combination not in {0, 1}
        or result.input_consistency not in {"verified", "not_applicable"}
        or result.model not in _MATRIX_MODELS
        or result.effort not in _MATRIX_EFFORTS
        or type(result.preflight_round) is not str
        or ROUND_RE.fullmatch(result.preflight_round) is None
        or type(result.run_round) is not str
        or ROUND_RE.fullmatch(result.run_round) is None
        or result.support_status not in {"supported", "unsupported"}
        or result.preflight_status not in {"ready", "unsupported_not_run"}
        or result.run_status not in {"complete", "failed", "unsupported_not_run"}
        or result.production_smoke
        not in {"not_run", "passed", "failed", "not_observed"}
        or result.business_oracle not in {"not_run", "passed", "failed", "not_observed"}
        or result.candidate_review
        not in {"not_run", "not_qualified", "pending_host_review"}
        or result.quality_verdict
        not in {"not_run", "not_qualified", "pending_host_review"}
        or result.acceptance_status not in {"not_run", "complete", "failed"}
        or result.acceptance_verdict
        not in {"not_run", "qualified", "not_qualified", "inconclusive"}
        or result.acceptance_outcome_classification
        not in {"not_run"} | _MATRIX_ACCEPTANCE_CONTINUABLE_OUTCOMES
    ):
        raise TypeError("matrix result is invalid")
    expected_pairs = tuple(
        (model, effort)
        for model in _MATRIX_MODEL_ORDER
        for effort in _MATRIX_EFFORT_ORDER
    )
    if (
        type(result.index) is not int
        or not 1 <= result.index <= len(expected_pairs)
        or expected_pairs[result.index - 1] != (result.model, result.effort)
    ):
        raise TypeError("matrix result is invalid")
    slug = _matrix_round_slug(result.model, result.effort)
    preflight_suffix = f"-{result.index:02d}-{slug}-p"
    run_suffix = f"-{result.index:02d}-{slug}-r"
    if (
        not result.preflight_round.endswith(preflight_suffix)
        or not result.run_round.endswith(run_suffix)
        or result.preflight_round[: -len(preflight_suffix)]
        != result.run_round[: -len(run_suffix)]
        or _MATRIX_ROUND_PREFIX_RE.fullmatch(
            result.preflight_round[: -len(preflight_suffix)]
        )
        is None
    ):
        raise TypeError("matrix result is invalid")
    unsupported = result.support_status == "unsupported"
    if unsupported != (
        result.samples_per_combination == 0
        and result.input_consistency == "not_applicable"
        and result.preflight_status == "unsupported_not_run"
        and result.run_status == "unsupported_not_run"
        and result.candidate_outcome == "unsupported_not_run"
        and result.acceptance_outcome_classification == "not_run"
    ):
        raise TypeError("matrix result is invalid")
    if not unsupported and (
        result.samples_per_combination != 1
        or result.input_consistency != "verified"
        or result.preflight_status != "ready"
        or result.run_status not in {"complete", "failed"}
    ):
        raise TypeError("matrix result is invalid")
    if unsupported:
        if (
            result.failure_phase is not None
            or result.failure_classification is not None
            or result.workflow_status is not None
            or result.host_validation_retries is not None
            or result.wall_elapsed_seconds != 0.0
            or result.usage_complete is not False
            or result.telemetry_complete is not False
            or any(
                value != 0
                for value in (
                    result.model_calls,
                    result.codex_turns,
                    result.model_elapsed_seconds,
                    result.tool_calls,
                    result.exec_attempts,
                    result.total_tokens,
                    result.uncached_tokens,
                )
            )
            or result.production_smoke != "not_run"
            or result.business_oracle != "not_run"
            or result.candidate_review != "not_run"
            or result.quality_verdict != "not_run"
        ):
            raise TypeError("matrix result is invalid")
    else:
        candidate_outcomes = {
            "awaiting_review",
            "failed_no_candidate",
            "failed_with_audited_draft",
            "refused_no_candidate",
            "refused_with_audited_draft",
        }
        if (
            result.candidate_outcome not in candidate_outcomes
            or type(result.wall_elapsed_seconds) not in {int, float}
            or isinstance(result.wall_elapsed_seconds, bool)
            or not math.isfinite(float(result.wall_elapsed_seconds))
            or result.wall_elapsed_seconds < 0
            or result.usage_complete is not True
            or result.telemetry_complete is not True
            or type(result.model_calls) is not int
            or result.model_calls < 1
            or type(result.codex_turns) is not int
            or result.codex_turns < result.model_calls
            or type(result.model_elapsed_seconds) not in {int, float}
            or isinstance(result.model_elapsed_seconds, bool)
            or not math.isfinite(float(result.model_elapsed_seconds))
            or result.model_elapsed_seconds < 0
            or any(
                type(value) is not int or value < 0 or value > _ROUND_METRIC_COUNTER_MAX
                for value in (
                    result.tool_calls,
                    result.exec_attempts,
                    result.total_tokens,
                    result.uncached_tokens,
                )
            )
            or result.uncached_tokens > result.total_tokens
            or (
                result.host_validation_retries is not None
                and (
                    type(result.host_validation_retries) is not int
                    or not 0
                    <= result.host_validation_retries
                    <= _ROUND_METRIC_COUNTER_MAX
                )
            )
        ):
            raise TypeError("matrix result is invalid")
        if result.run_status == "complete":
            if (
                result.failure_phase is not None
                or result.failure_classification is not None
                or result.candidate_outcome
                not in {
                    "awaiting_review",
                    "refused_no_candidate",
                    "refused_with_audited_draft",
                }
                or result.workflow_status
                != (
                    "awaiting_review"
                    if result.candidate_outcome == "awaiting_review"
                    else "refused"
                )
            ):
                raise TypeError("matrix result is invalid")
        elif (
            type(result.failure_phase) is not str
            or not result.failure_phase
            or result.failure_classification
            not in _MATRIX_NORMAL_FAILURE_CLASSIFICATIONS
            or result.candidate_outcome
            not in {"failed_no_candidate", "failed_with_audited_draft"}
            or result.workflow_status not in {None, "failed"}
        ):
            raise TypeError("matrix result is invalid")
        if (result.candidate_outcome == "awaiting_review") is not (
            result.acceptance_outcome_classification != "not_run"
        ):
            raise TypeError("matrix result is invalid")
    expected_acceptance_pair = {
        "not_run": ("not_run", "not_run"),
        "qualified": ("complete", "qualified"),
        "candidate_not_qualified": ("complete", "not_qualified"),
        "candidate_failure": ("failed", "inconclusive"),
    }[result.acceptance_outcome_classification]
    if (result.acceptance_status, result.acceptance_verdict) != (
        expected_acceptance_pair
    ):
        raise TypeError("matrix result is invalid")
    if result.acceptance_outcome_classification == "not_run":
        if (
            result.production_smoke != "not_run"
            or result.business_oracle != "not_run"
            or result.candidate_review != "not_run"
            or result.quality_verdict != ("not_run" if unsupported else "not_qualified")
        ):
            raise TypeError("matrix result is invalid")
    elif result.acceptance_outcome_classification == "qualified":
        if (
            result.production_smoke != "passed"
            or result.business_oracle != "passed"
            or result.candidate_review != "pending_host_review"
            or result.quality_verdict != "pending_host_review"
        ):
            raise TypeError("matrix result is invalid")
    elif (
        result.candidate_review != "not_qualified"
        or result.quality_verdict != "not_qualified"
    ):
        raise TypeError("matrix result is invalid")
    observation_names = tuple(name for name, _count in result.acceptance_observations)
    if observation_names != (
        tuple()
        if result.acceptance_outcome_classification == "not_run"
        else _MATRIX_ACCEPTANCE_OBSERVATION_NAMES
    ) or any(
        type(count) is not int or count < 0 or count > _ROUND_METRIC_COUNTER_MAX
        for _name, count in result.acceptance_observations
    ):
        raise TypeError("matrix result is invalid")
    return {
        "profile": _MATRIX_RESULT_PROFILE,
        "comparison_scope": result.comparison_scope,
        "cost_scope": result.cost_scope,
        "transport_scope": result.transport_scope,
        "acceptance_source_set_sha256": result.acceptance_source_set_sha256,
        "samples_per_combination": result.samples_per_combination,
        "input_consistency": result.input_consistency,
        "index": result.index,
        "model": result.model,
        "effort": result.effort,
        "support_status": result.support_status,
        "preflight_round": result.preflight_round,
        "run_round": result.run_round,
        "preflight_status": result.preflight_status,
        "run_status": result.run_status,
        "candidate_outcome": result.candidate_outcome,
        "failure_phase": result.failure_phase,
        "failure_classification": result.failure_classification,
        "workflow_status": result.workflow_status,
        "host_validation_retries": result.host_validation_retries,
        "wall_elapsed_seconds": result.wall_elapsed_seconds,
        "usage_complete": result.usage_complete,
        "telemetry_complete": result.telemetry_complete,
        "model_calls": result.model_calls,
        "codex_turns": result.codex_turns,
        "model_elapsed_seconds": result.model_elapsed_seconds,
        "tool_calls": result.tool_calls,
        "exec_attempts": result.exec_attempts,
        "total_tokens": result.total_tokens,
        "uncached_tokens": result.uncached_tokens,
        "production_smoke": result.production_smoke,
        "business_oracle": result.business_oracle,
        "candidate_review": result.candidate_review,
        "quality_verdict": result.quality_verdict,
        "acceptance_status": result.acceptance_status,
        "acceptance_verdict": result.acceptance_verdict,
        "acceptance_outcome_classification": (result.acceptance_outcome_classification),
        "acceptance_observations": dict(result.acceptance_observations),
    }


def _require_bounded_matrix_document(
    document: object,
    *,
    max_bytes: int,
) -> None:
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("matrix document bound is invalid")
    try:
        payload = json.dumps(
            document,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeEncodeError):
        raise RuntimeError("matrix document is invalid") from None
    if not payload or len(payload) > max_bytes:
        raise RuntimeError("matrix document exceeds its fixed bound")


def _matrix_round_prefix_from_anchor(matrix_anchor_round: str) -> str:
    first_suffix = "-01-luna-low-p"
    if (
        type(matrix_anchor_round) is not str
        or ROUND_RE.fullmatch(matrix_anchor_round) is None
        or not matrix_anchor_round.endswith(first_suffix)
    ):
        raise RuntimeError("matrix result receipt identity is invalid")
    prefix = matrix_anchor_round[: -len(first_suffix)]
    if _MATRIX_ROUND_PREFIX_RE.fullmatch(prefix) is None:
        raise RuntimeError("matrix result receipt identity is invalid")
    return prefix


def _matrix_result_receipt_location(
    result: _MatrixCombinationResult,
    *,
    matrix_anchor_round: str,
) -> tuple[str, str]:
    if type(result) is not _MatrixCombinationResult:
        raise RuntimeError("matrix result receipt identity is invalid")
    prefix = _matrix_round_prefix_from_anchor(matrix_anchor_round)
    expected_pairs = tuple(
        (model, effort)
        for model in _MATRIX_MODEL_ORDER
        for effort in _MATRIX_EFFORT_ORDER
    )
    if (
        type(result.index) is not int
        or not 1 <= result.index <= len(expected_pairs)
        or expected_pairs[result.index - 1] != (result.model, result.effort)
    ):
        raise RuntimeError("matrix result receipt identity is invalid")
    slug = _matrix_round_slug(result.model, result.effort)
    expected_preflight_round = f"{prefix}-{result.index:02d}-{slug}-p"
    expected_run_round = f"{prefix}-{result.index:02d}-{slug}-r"
    if (
        result.preflight_round != expected_preflight_round
        or result.run_round != expected_run_round
    ):
        raise RuntimeError("matrix result receipt identity is invalid")
    if result.support_status == "supported":
        return expected_run_round, "matrix-result.json"
    if result.support_status == "unsupported":
        return (
            matrix_anchor_round,
            f"matrix-result-{result.index:02d}"
            f"-{_matrix_round_slug(result.model, result.effort)}-unsupported.json",
        )
    raise RuntimeError("matrix result receipt identity is invalid")


def _matrix_receipt_path(round_name: str, filename: str) -> Path:
    if (
        type(round_name) is not str
        or ROUND_RE.fullmatch(round_name) is None
        or type(filename) is not str
        or not filename
        or Path(filename).name != filename
        or filename in {".", ".."}
    ):
        raise RuntimeError("matrix receipt identity is invalid")
    return _matrix_report_path(round_name).with_name(filename)


def _read_exact_persisted_matrix_document(
    *,
    round_name: str,
    filename: str,
    expected_document: dict[str, object],
    max_bytes: int,
) -> tuple[dict[str, object], str]:
    """Read one exact exclusive receipt without trusting its path or JSON.

    The pretty on-disk encoding is itself canonical. Requiring exact bytes in
    addition to a duplicate-key/non-finite rejecting parse prevents JSON type
    equality tricks, alternate encodings and post-persistence rewriting from
    entering the completed summary.
    """

    from webarchiver.site_ai.disposable_acceptance import canonical_receipt_json

    _matrix_receipt_path(round_name, filename)
    if type(expected_document) is not dict:
        raise RuntimeError("persisted matrix document is invalid")
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("matrix document bound is invalid")
    try:
        expected_payload = (
            canonical_receipt_json(expected_document, pretty=True) + "\n"
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeEncodeError):
        raise RuntimeError("persisted matrix document is invalid") from None
    if not expected_payload or len(expected_payload) > max_bytes:
        raise RuntimeError("persisted matrix document exceeds its fixed bound")

    required_open_flags = ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")
    if any(not hasattr(os, name) for name in required_open_flags):
        raise RuntimeError("strict matrix receipt traversal is unavailable")

    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
    )
    file_flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
    )
    directories: list[int] = []
    descriptor: int | None = None
    try:
        current = os.open(REPO_ROOT, directory_flags)
        directories.append(current)
        for component in (".artifacts", "site-ai-real-generation", round_name):
            current = os.open(component, directory_flags, dir_fd=current)
            directories.append(current)
        descriptor = os.open(filename, file_flags, dir_fd=current)
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_nlink != 1
            or before.st_size <= 0
            or before.st_size > max_bytes
        ):
            raise ValueError("persisted matrix receipt is not a bounded regular file")

        def read_once() -> bytes:
            payload = bytearray()
            while len(payload) <= max_bytes:
                chunk = os.read(
                    descriptor,
                    min(64 * 1024, max_bytes + 1 - len(payload)),
                )
                if not chunk:
                    break
                payload.extend(chunk)
            return bytes(payload)

        payload = read_once()
        os.lseek(descriptor, 0, os.SEEK_SET)
        confirmed = read_once()
        after = os.fstat(descriptor)
        identity = lambda item: (
            item.st_dev,
            item.st_ino,
            item.st_mode,
            item.st_uid,
            item.st_nlink,
            item.st_size,
            item.st_mtime_ns,
            item.st_ctime_ns,
        )
        if (
            payload != confirmed
            or len(payload) != before.st_size
            or len(payload) > max_bytes
            or identity(before) != identity(after)
        ):
            raise ValueError("persisted matrix receipt changed while it was read")
        document = json.loads(
            payload.decode("ascii"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_json_float,
        )
        if (
            type(document) is not dict
            or document != expected_document
            or payload != expected_payload
            or (
                canonical_receipt_json(document, pretty=True) + "\n"
            ).encode("ascii")
            != payload
        ):
            raise ValueError("persisted matrix receipt does not match")
        return document, hashlib.sha256(payload).hexdigest()
    except (
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
        TypeError,
        ValueError,
    ):
        raise RuntimeError(
            "persisted matrix document is unavailable or invalid"
        ) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        for directory in reversed(directories):
            os.close(directory)


def _persist_matrix_input_baseline(
    *,
    first_preflight_round: str,
    fingerprint: _MatrixInputFingerprint,
) -> None:
    from webarchiver.site_ai.disposable_acceptance import (
        write_receipt_exclusive,
    )

    _require_current_acceptance_source_set(
        fingerprint.acceptance_source_set_sha256
    )
    document = _matrix_baseline_document(fingerprint)
    _require_bounded_matrix_document(
        document,
        max_bytes=_MATRIX_BASELINE_MAX_BYTES,
    )
    path = _matrix_receipt_path(
        first_preflight_round,
        "matrix-input-baseline.json",
    )
    try:
        write_receipt_exclusive(
            path,
            document,
            pretty=True,
        )
    except (OSError, TypeError, ValueError):
        raise RuntimeError("matrix input baseline could not be persisted") from None
    _require_current_acceptance_source_set(
        fingerprint.acceptance_source_set_sha256
    )


def _persist_matrix_combination_result(
    result: _MatrixCombinationResult,
    *,
    matrix_anchor_round: str,
) -> None:
    from webarchiver.site_ai.disposable_acceptance import (
        write_receipt_exclusive,
    )

    _require_current_acceptance_source_set(
        result.acceptance_source_set_sha256
    )
    document = _matrix_result_document(result)
    _require_bounded_matrix_document(
        document,
        max_bytes=_MATRIX_RESULT_MAX_BYTES,
    )
    receipt_round, receipt_name = _matrix_result_receipt_location(
        result,
        matrix_anchor_round=matrix_anchor_round,
    )
    path = _matrix_receipt_path(receipt_round, receipt_name)
    try:
        write_receipt_exclusive(
            path,
            document,
            pretty=True,
        )
    except (OSError, TypeError, ValueError):
        raise RuntimeError("matrix combination result could not be persisted") from None
    _require_current_acceptance_source_set(
        result.acceptance_source_set_sha256
    )


def _load_persisted_matrix_summary_inputs(
    *,
    first_preflight_round: str,
    fingerprint: _MatrixInputFingerprint,
    results: tuple[_MatrixCombinationResult, ...],
) -> tuple[
    dict[str, object],
    str,
    tuple[dict[str, object], ...],
    tuple[dict[str, object], ...],
]:
    _require_current_acceptance_source_set(
        fingerprint.acceptance_source_set_sha256
    )
    if any(
        result.acceptance_source_set_sha256
        != fingerprint.acceptance_source_set_sha256
        for result in results
    ):
        raise RuntimeError("matrix acceptance source set binding is inconsistent")
    expected_baseline = _matrix_baseline_document(fingerprint)
    baseline, baseline_sha256 = _read_exact_persisted_matrix_document(
        round_name=first_preflight_round,
        filename="matrix-input-baseline.json",
        expected_document=expected_baseline,
        max_bytes=_MATRIX_BASELINE_MAX_BYTES,
    )
    rows: list[dict[str, object]] = []
    bindings: list[dict[str, object]] = []
    for result in results:
        expected_row = _matrix_result_document(result)
        receipt_round, receipt_name = _matrix_result_receipt_location(
            result,
            matrix_anchor_round=first_preflight_round,
        )
        row, row_sha256 = _read_exact_persisted_matrix_document(
            round_name=receipt_round,
            filename=receipt_name,
            expected_document=expected_row,
            max_bytes=_MATRIX_RESULT_MAX_BYTES,
        )
        rows.append(row)
        bindings.append(
            {
                "index": result.index,
                "model": result.model,
                "effort": result.effort,
                "row_sha256": row_sha256,
            }
        )
    _require_current_acceptance_source_set(
        fingerprint.acceptance_source_set_sha256
    )
    return baseline, baseline_sha256, tuple(rows), tuple(bindings)


def _persist_completed_matrix_summary(
    *,
    first_preflight_round: str,
    fingerprint: _MatrixInputFingerprint,
    results: tuple[_MatrixCombinationResult, ...],
) -> None:
    """Exclusive-create the only document that claims all 18 cells exist."""

    from webarchiver.site_ai.disposable_acceptance import (
        write_receipt_exclusive,
    )

    expected = tuple(
        (model, effort)
        for model in _MATRIX_MODEL_ORDER
        for effort in _MATRIX_EFFORT_ORDER
    )
    if (
        type(results) is not tuple
        or len(results) != len(expected)
        or any(type(item) is not _MatrixCombinationResult for item in results)
        or tuple((item.model, item.effort) for item in results) != expected
        or tuple(item.index for item in results) != tuple(range(1, 19))
        or sum(item.samples_per_combination for item in results) != 17
        or tuple(item.index for item in results if item.support_status == "unsupported")
        != (6,)
        or first_preflight_round != results[0].preflight_round
        or len({item.preflight_round for item in results}) != 18
        or len({item.run_round for item in results}) != 18
        or not _receipt_sha256(fingerprint.acceptance_source_set_sha256)
        or any(
            item.acceptance_source_set_sha256
            != fingerprint.acceptance_source_set_sha256
            for item in results
        )
    ):
        raise RuntimeError("matrix summary requires all fixed combinations")
    try:
        for item in results:
            _matrix_result_receipt_location(
                item,
                matrix_anchor_round=first_preflight_round,
            )
    except (RuntimeError, TypeError, ValueError):
        raise RuntimeError("matrix summary requires all fixed combinations") from None
    _require_current_acceptance_source_set(
        fingerprint.acceptance_source_set_sha256
    )
    persisted = _load_persisted_matrix_summary_inputs(
        first_preflight_round=first_preflight_round,
        fingerprint=fingerprint,
        results=results,
    )

    def summary_document(
        values: tuple[
            dict[str, object],
            str,
            tuple[dict[str, object], ...],
            tuple[dict[str, object], ...],
        ],
    ) -> dict[str, object]:
        baseline, baseline_sha256, rows, row_bindings = values
        return {
            "profile": _MATRIX_SUMMARY_PROFILE,
            "comparison_scope": _MATRIX_COMPARISON_SCOPE,
            "cost_scope": _MATRIX_COST_SCOPE,
            "transport_scope": _MATRIX_TRANSPORT_SCOPE,
            "samples_per_supported_combination": 1,
            "combination_order": "fixed",
            "randomized": False,
            "replicated": False,
            "complete": True,
            "combination_count": 18,
            "executed_sample_count": 17,
            "unsupported_count": 1,
            "post_matrix_report_bound_review_required": True,
            "acceptance_source_set_sha256": (
                fingerprint.acceptance_source_set_sha256
            ),
            "receipt_digest_encoding": _MATRIX_RECEIPT_DIGEST_ENCODING,
            "baseline_sha256": baseline_sha256,
            "baseline": baseline,
            "result_receipts": list(row_bindings),
            "results": list(rows),
        }

    document = summary_document(persisted)
    _require_bounded_matrix_document(
        document,
        max_bytes=_MATRIX_SUMMARY_MAX_BYTES,
    )
    # Re-open every durable input immediately before the summary's exclusive
    # create. A row or baseline changed during summary construction invalidates
    # the whole completion claim instead of producing a split-brain artifact.
    confirmed = _load_persisted_matrix_summary_inputs(
        first_preflight_round=first_preflight_round,
        fingerprint=fingerprint,
        results=results,
    )
    confirmed_document = summary_document(confirmed)
    if confirmed != persisted or confirmed_document != document:
        raise RuntimeError("persisted matrix inputs changed before summary")
    _require_bounded_matrix_document(
        confirmed_document,
        max_bytes=_MATRIX_SUMMARY_MAX_BYTES,
    )
    _require_current_acceptance_source_set(
        fingerprint.acceptance_source_set_sha256
    )
    path = _matrix_receipt_path(first_preflight_round, "matrix-summary.json")
    try:
        write_receipt_exclusive(path, confirmed_document, pretty=True)
    except (OSError, TypeError, ValueError):
        raise RuntimeError("matrix summary could not be persisted") from None


def _run_matrix_locked(
    capability: _MatrixUnlockCapability,
    *,
    round_prefix: str,
) -> tuple[_MatrixCombinationResult, ...]:
    """Run every comparable pair, stopping only on infrastructure uncertainty.

    Raw round return values are deliberately ignored.  A preflight advances
    only through its strict finalized receipt; a generation advances only
    through ``load_and_project_finalized_real_generation_report`` followed by
    the scalar projector above.  Model/business terminal outcomes are durable
    one-shot descriptive samples and do not prevent later combinations.
    """

    matrix = _consume_matrix_unlock_capability(capability)
    with _MATRIX_CAPABILITY_LOCK:
        if id(matrix) in _ACTIVE_MATRIX_STATES:
            raise RuntimeError("matrix unlock state is already active")
        _ACTIVE_MATRIX_STATES.add(id(matrix))
    try:
        combinations = tuple(
            (model, effort)
            for model in _MATRIX_MODEL_ORDER
            for effort in _MATRIX_EFFORT_ORDER
        )
        if len(combinations) != 18 or len(set(combinations)) != 18:
            raise RuntimeError("benchmark matrix contract is invalid")
        results: list[_MatrixCombinationResult] = []
        input_baseline: _MatrixInputFingerprint | None = None
        matrix_anchor_round: str | None = None
        codex_inheritance_seal_key = secrets.token_bytes(32)
        for index, (model, effort) in enumerate(combinations, start=1):
            slug = _matrix_round_slug(model, effort)
            preflight_round = f"{round_prefix}-{index:02d}-{slug}-p"
            generation_round = f"{round_prefix}-{index:02d}-{slug}-r"
            if (
                ROUND_RE.fullmatch(preflight_round) is None
                or ROUND_RE.fullmatch(generation_round) is None
            ):
                raise RuntimeError("matrix round identity is invalid")
            if not _matrix_pair_is_supported(model, effort):
                if input_baseline is None or matrix_anchor_round is None:
                    raise RuntimeError("matrix unsupported cell precedes its baseline")
                if _stable_harness_sha256() != matrix.binding.harness_sha256:
                    raise RuntimeError("matrix harness changed between combinations")
                _require_current_acceptance_source_set(
                    matrix.binding.acceptance_source_set_sha256
                )
                unsupported = _unsupported_matrix_combination_result(
                    index=index,
                    model=model,
                    effort=effort,
                    preflight_round=preflight_round,
                    run_round=generation_round,
                    acceptance_source_set_sha256=(
                        matrix.binding.acceptance_source_set_sha256
                    ),
                )
                _persist_matrix_combination_result(
                    unsupported,
                    matrix_anchor_round=matrix_anchor_round,
                )
                results.append(unsupported)
                continue
            preflight_capability = _issue_matrix_round_capability(
                matrix,
                round_name=preflight_round,
                mode="preflight",
                model=model,
                effort=effort,
                timeout_seconds=_LOGICAL_TURN_TIMEOUT_MAX_SECONDS,
                preflight_round=None,
            )
            try:
                _run_round_locked(
                    round_name=preflight_round,
                    mode="preflight",
                    model=model,
                    effort=effort,
                    timeout_seconds=_LOGICAL_TURN_TIMEOUT_MAX_SECONDS,
                    _matrix_round_capability=preflight_capability,
                )
            finally:
                _revoke_matrix_round_capability(preflight_capability)
            observed_inputs = _load_matrix_preflight_input_fingerprint(
                round_name=preflight_round,
                model=model,
                effort=effort,
                harness_sha256=matrix.binding.harness_sha256,
                codex_inheritance_seal_key=codex_inheritance_seal_key,
                acceptance_source_set_sha256=(
                    matrix.binding.acceptance_source_set_sha256
                ),
            )
            if input_baseline is None:
                input_baseline = observed_inputs
                matrix_anchor_round = preflight_round
                _persist_matrix_input_baseline(
                    first_preflight_round=preflight_round,
                    fingerprint=input_baseline,
                )
            else:
                _require_matrix_input_consistency(
                    input_baseline,
                    observed_inputs,
                )

            run_capability = _issue_matrix_round_capability(
                matrix,
                round_name=generation_round,
                mode="run",
                model=model,
                effort=effort,
                timeout_seconds=_LOGICAL_TURN_TIMEOUT_MAX_SECONDS,
                preflight_round=preflight_round,
            )
            try:
                _run_round_locked(
                    round_name=generation_round,
                    mode="run",
                    model=model,
                    effort=effort,
                    timeout_seconds=_LOGICAL_TURN_TIMEOUT_MAX_SECONDS,
                    preflight_round=preflight_round,
                    _matrix_round_capability=run_capability,
                )
            finally:
                _revoke_matrix_round_capability(run_capability)
            generation = _load_matrix_generation_scalars(
                round_name=generation_round,
                model=model,
                effort=effort,
                acceptance_source_set_sha256=(
                    matrix.binding.acceptance_source_set_sha256
                ),
            )
            if generation.candidate_outcome == "awaiting_review":
                acceptance = _evaluate_matrix_combination_acceptance(
                    report_path=_matrix_report_path(generation_round),
                    round_name=generation_round,
                    model=model,
                    effort=effort,
                    harness_sha256=matrix.binding.harness_sha256,
                    acceptance_source_set_sha256=(
                        matrix.binding.acceptance_source_set_sha256
                    ),
                )
            else:
                acceptance = _acceptance_not_run(quality_verdict="not_qualified")

            # Rebuild the actual current inputs after generation, acceptance,
            # rollback and cleanup.  This final check is required for the last
            # matrix cell too; relying on the next preflight would miss drift
            # caused by cell 18.
            assert input_baseline is not None
            if _stable_harness_sha256() != matrix.binding.harness_sha256:
                raise RuntimeError("matrix harness changed during combination")
            _require_matrix_input_consistency(
                input_baseline,
                _capture_current_matrix_input_fingerprint(
                    codex_inheritance_seal_key=codex_inheritance_seal_key,
                    acceptance_source_set_sha256=(
                        matrix.binding.acceptance_source_set_sha256
                    ),
                ),
            )
            result = _MatrixCombinationResult(
                index=index,
                model=model,
                effort=effort,
                support_status="supported",
                preflight_round=preflight_round,
                run_round=generation_round,
                preflight_status="ready",
                run_status=generation.run_status,
                candidate_outcome=generation.candidate_outcome,
                failure_phase=generation.failure_phase,
                failure_classification=generation.failure_classification,
                workflow_status=generation.workflow_status,
                host_validation_retries=generation.host_validation_retries,
                wall_elapsed_seconds=generation.wall_elapsed_seconds,
                usage_complete=generation.usage_complete,
                telemetry_complete=generation.telemetry_complete,
                model_calls=generation.model_calls,
                codex_turns=generation.codex_turns,
                model_elapsed_seconds=generation.model_elapsed_seconds,
                tool_calls=generation.tool_calls,
                exec_attempts=generation.exec_attempts,
                total_tokens=generation.total_tokens,
                uncached_tokens=generation.uncached_tokens,
                production_smoke=acceptance.production_smoke,
                business_oracle=acceptance.business_oracle,
                candidate_review=acceptance.candidate_review,
                quality_verdict=acceptance.quality_verdict,
                acceptance_status=acceptance.acceptance_status,
                acceptance_verdict=acceptance.acceptance_verdict,
                acceptance_outcome_classification=(
                    acceptance.acceptance_outcome_classification
                ),
                acceptance_observations=acceptance.acceptance_observations,
                comparison_scope=_MATRIX_COMPARISON_SCOPE,
                cost_scope=_MATRIX_COST_SCOPE,
                transport_scope=_MATRIX_TRANSPORT_SCOPE,
                acceptance_source_set_sha256=(
                    matrix.binding.acceptance_source_set_sha256
                ),
                samples_per_combination=1,
                input_consistency="verified",
            )
            # Persist before advancing so a later infrastructure fail-fast
            # cannot erase already comparable samples.
            assert matrix_anchor_round is not None
            _persist_matrix_combination_result(
                result,
                matrix_anchor_round=matrix_anchor_round,
            )
            results.append(result)
        if len(results) != len(combinations):
            raise RuntimeError("matrix result set is incomplete")
        assert input_baseline is not None
        completed = tuple(results)
        _persist_completed_matrix_summary(
            first_preflight_round=completed[0].preflight_round,
            fingerprint=input_baseline,
            results=completed,
        )
        return completed
    finally:
        with _MATRIX_CAPABILITY_LOCK:
            _ACTIVE_MATRIX_STATES.discard(id(matrix))


def _run_matrix_after_production_qualification(
    production_qualification: object,
    *,
    round_prefix: str,
) -> tuple[_MatrixCombinationResult, ...]:
    """Run the fixed 18 combinations only from the production callback."""

    if (
        type(round_prefix) is not str
        or _MATRIX_ROUND_PREFIX_RE.fullmatch(round_prefix) is None
    ):
        raise ValueError("matrix round prefix is invalid")
    from webarchiver.site_ai.disposable_acceptance import (
        _consume_production_qualification,
    )

    callback_called = False
    result: tuple[_MatrixCombinationResult, ...] | None = None

    def on_qualified(binding: object) -> None:
        nonlocal callback_called, result
        if callback_called:
            raise RuntimeError("production qualification callback was repeated")
        callback_called = True
        capability = _issue_matrix_unlock_capability(binding)
        try:
            with _exclusive_round_lock():
                result = _run_matrix_locked(
                    capability,
                    round_prefix=round_prefix,
                )
        finally:
            _revoke_matrix_unlock_capability(capability)

    _consume_production_qualification(production_qualification, on_qualified)
    if not callback_called or result is None:
        raise RuntimeError("production qualification callback was not completed")
    return result


def _evaluate_production_acceptance_then_matrix(
    report_path: str | Path,
    *,
    identity: object,
    round_prefix: str,
) -> tuple[
    dict[str, object],
    tuple[_MatrixCombinationResult, ...] | None,
]:
    """Evaluate one exact report and run the matrix only in its callback.

    This is deliberately a private, in-process orchestration boundary.  A
    report path, receipt, identity value or boolean is never matrix authority:
    the excluded production evaluator must first consume its exact disposable
    evidence seal and synchronously issue an opaque qualification.  The
    qualification is passed directly into the existing one-use consumer and
    is neither returned nor stored by this function.

    A non-qualified acceptance returns its value-free receipt and ``None``.
    Once the callback starts, any matrix failure propagates; it cannot be
    converted into a successful acceptance-and-matrix result.
    """

    if (
        type(round_prefix) is not str
        or _MATRIX_ROUND_PREFIX_RE.fullmatch(round_prefix) is None
    ):
        # Reject before building disposable resources or consuming admission.
        raise ValueError("matrix round prefix is invalid")

    from webarchiver.site_ai.disposable_acceptance import (
        AcceptanceIdentity,
        _evaluate_production_disposable_acceptance,
    )

    if type(identity) is not AcceptanceIdentity:
        raise TypeError("production acceptance identity is invalid")

    callback_called = False
    matrix_result: tuple[_MatrixCombinationResult, ...] | None = None

    def on_qualified(qualification: object) -> None:
        nonlocal callback_called, matrix_result
        if callback_called:
            raise RuntimeError("production acceptance callback was repeated")
        callback_called = True
        matrix_result = _run_matrix_after_production_qualification(
            qualification,
            round_prefix=round_prefix,
        )

    receipt = _evaluate_production_disposable_acceptance(
        report_path,
        identity=identity,
        on_qualified=on_qualified,
    )
    if type(receipt) is not dict:
        raise RuntimeError("production acceptance receipt is invalid")
    verdict = receipt.get("verdict")
    attestation = receipt.get("production_attestation")
    if callback_called:
        if verdict != "qualified" or attestation != "verified" or matrix_result is None:
            raise RuntimeError("production acceptance callback was inconsistent")
    elif verdict == "qualified":
        raise RuntimeError("production qualification callback was not completed")
    return receipt, matrix_result


def _run_round_namespace_body(
    *,
    report: dict[str, object],
    fixture: DatabaseFixture,
    paths: RoundPaths,
    mode: str,
    timeout_seconds: int,
    harness_sha256: str,
    prepared_receipt: PreparedPreflightReceipt | None,
    resolver_boundary: object,
    resolver_observation: dict[str, object],
) -> dict[str, object]:
    resolver_config_generation = _validated_receipt_resolver_config_generation(
        getattr(resolver_boundary, "config_generation", None)
    )
    resolver_observation = _validated_receipt_resolver_observation(
        resolver_observation,
        config_generation=resolver_config_generation,
    )
    report["sections"][_RESOLVER_CONFIG_SECTION_NAME] = resolver_config_generation
    report["sections"][_RESOLVER_OBSERVATION_SECTION_NAME] = resolver_observation
    runtime: Any | None = None
    time_only_generator: _TimeOnlyGenerator | None = None
    apex_id: int | None = None
    prepared_reference: PreparedReferenceSnapshot | None = None
    approved_knowledge_snapshot: object | None = None
    model_generator: object | None = None
    candidate_knowledge_capture: _CandidateKnowledgeReviewCapture | None = None
    primary_base_exception: BaseException | None = None
    try:
        report["sections"]["migration"] = _run_migrations()
        report["sections"]["candidate_reset"] = _validated_candidate_reset_receipt(
            _reset_candidate_notes()
        )
        from webarchiver.site_ai.review_assets import (
            capture_approved_knowledge_snapshot,
            ensure_global_knowledge,
        )

        ensure_global_knowledge()
        approved_knowledge_snapshot = capture_approved_knowledge_snapshot()
        report["sections"]["approved_knowledge"] = _approved_knowledge_preflight(
            snapshot=approved_knowledge_snapshot
        )
        apex_id = _seed_database(fixture)
        report["apex_id"] = apex_id
        prepared_reference = _reference_preflight(paths)
        report["sections"]["reference"] = prepared_reference.section

        from webarchiver.site_ai.runtime_composition import (
            build_production_site_ai_runtime,
        )

        report["sections"]["agent_preflight"] = _agent_preflight(
            fixture.data_url,
            prepared_reference,
        )
        runtime = build_production_site_ai_runtime(
            agent_reference_root=prepared_reference.root,
            agent_reference_sha256=prepared_reference.sha256,
            approved_knowledge_snapshot=approved_knowledge_snapshot,
        )
        model_generator = runtime.runner.generator
        used_approved = getattr(
            model_generator,
            "approved_knowledge_snapshot",
            None,
        )
        approved_section = report["sections"]["approved_knowledge"]
        if (
            used_approved is not approved_knowledge_snapshot
            or not isinstance(approved_section, dict)
            or getattr(used_approved, "sha256", None)
            != approved_section.get("aggregate_sha256")
        ):
            raise RuntimeError("runtime used a different approved knowledge snapshot")
        approved_section["runtime_binding"] = "verified"
        final_harness_sha256 = _stable_harness_sha256()
        if final_harness_sha256 != harness_sha256:
            receipt_section = report["sections"].get("preflight_receipt")
            if isinstance(receipt_section, dict):
                receipt_section["status"] = "failed"
                receipt_section["binding"] = "failed"
            raise RuntimeError("benchmark harness changed during round preparation")
        if prepared_receipt is not None:
            _verify_preflight_receipt_binding(
                prepared_receipt,
                report["sections"],
                harness_sha256=final_harness_sha256,
            )
        report["sections"]["runtime"] = {"status": "ready"}
        report["sections"]["network"] = _runtime_preflight(runtime, apex_id)
        baseline = _table_snapshot(runtime)
        report["database_before"] = baseline
        failures = [
            name
            for name, section in report["sections"].items()
            if name != _RESOLVER_CLEANUP_SECTION_NAME
            and isinstance(section, dict)
            and section.get("status") not in {"ready", "ok"}
        ]
        if failures:
            report["status"] = "not_ready"
            report["failed_sections"] = failures
            return report
        if mode == "preflight":
            report["status"] = "ready"
            return report

        report["uses_real_llm"] = True
        prepared_reference.section["model_binding"] = "not_attested"
        time_only_generator = _TimeOnlyGenerator(
            runtime.runner.generator,
            timeout_seconds=timeout_seconds,
        )
        generation_delegate: object = time_only_generator
        candidate_knowledge_capture = _CandidateKnowledgeReviewCapture(paths)
        workflow = _run_workflow_with_generator_restore(
            runtime,
            apex_id,
            paths,
            generation_delegate,
            host_validation_retry_limit=None,
            candidate_knowledge_capture=candidate_knowledge_capture,
        )
        report["workflow"] = workflow
        candidate_outcome = _candidate_outcome(workflow)
        report["candidate_outcome"] = candidate_outcome
        after_counts = _table_snapshot(runtime)
        before_tables = set(baseline["tables"])
        new_tables = set(after_counts["tables"]) - before_tables
        report["database_after"] = _table_snapshot(runtime, samples=new_tables)
        report["new_tables"] = sorted(new_tables)
        report["status"] = (
            "complete"
            if candidate_outcome
            in {
                "awaiting_review",
                "refused_no_candidate",
                "refused_with_audited_draft",
            }
            else "failed"
        )
        return report
    except Exception as exc:
        try:
            _update_report_from_failure(report, exc)
        except BaseException as report_exc:
            primary_base_exception = report_exc
            raise
        return report
    except BaseException as exc:
        primary_base_exception = exc
        raise
    finally:
        deferred_base_exception: BaseException | None = None
        try:
            if mode == "run" and "candidate_outcome" not in report:
                workflow_report = report.get("workflow")
                report["candidate_outcome"] = _candidate_outcome(
                    workflow_report
                    if isinstance(workflow_report, dict)
                    else {"status": "failed"}
                )
        except BaseException as exc:
            _mark_finalization_failure(report, "ReportFinalizationFailure")
            if primary_base_exception is None and not isinstance(exc, Exception):
                deferred_base_exception = exc

        try:
            _attest_reference_snapshot_use_for_report(
                report,
                prepared_reference,
                model_generator,
            )
            if time_only_generator is not None:
                _attach_time_only_generation_report(
                    report,
                    time_only_generator,
                )
            _finalize_candidate_knowledge_review(
                report,
                paths,
                apex_domain_id=apex_id,
                capture=candidate_knowledge_capture,
            )
        except BaseException as exc:
            _mark_finalization_failure(report, "ReportFinalizationFailure")
            if (
                primary_base_exception is None
                and not isinstance(exc, Exception)
                and deferred_base_exception is None
            ):
                deferred_base_exception = exc

        runtime = None
        try:
            gc.collect()
        except BaseException as exc:
            _mark_finalization_failure(report, "ReportFinalizationFailure")
            if (
                primary_base_exception is None
                and not isinstance(exc, Exception)
                and deferred_base_exception is None
            ):
                deferred_base_exception = exc
        try:
            from webarchiver.db.session import engine

            engine.dispose()
        except BaseException as exc:
            if not isinstance(exc, Exception):
                _mark_finalization_failure(report, "ReportFinalizationFailure")
                if primary_base_exception is None and deferred_base_exception is None:
                    deferred_base_exception = exc
        if primary_base_exception is None:
            if deferred_base_exception is not None:
                raise deferred_base_exception


class _BenchmarkArgumentParser(argparse.ArgumentParser):
    def parse_args(
        self,
        args: Sequence[str] | None = None,
        namespace: argparse.Namespace | None = None,
    ) -> argparse.Namespace:
        parsed = super().parse_args(args, namespace)
        if parsed.run and parsed.preflight_round is None:
            self.error("--run requires --preflight-round")
        if not parsed.run and parsed.preflight_round is not None:
            self.error("--preflight-round is only valid with --run")
        if ROUND_RE.fullmatch(parsed.round) is None:
            self.error("--round is invalid")
        if (
            parsed.preflight_round is not None
            and ROUND_RE.fullmatch(parsed.preflight_round) is None
        ):
            self.error("--preflight-round is invalid")
        if parsed.preflight_round == parsed.round:
            self.error("--round and --preflight-round must differ")
        try:
            _require_initial_experiment_contract(
                model=parsed.model,
                effort=parsed.effort,
                timeout_seconds=parsed.timeout_seconds,
            )
        except ValueError as exc:
            self.error(str(exc))
        return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = _BenchmarkArgumentParser(
        description="Run a fresh isolated real Site-AI Codex generation round."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--run", action="store_true")
    parser.add_argument("--round", default="r30")
    parser.add_argument("--preflight-round")
    parser.add_argument("--model", default="gpt-5.6-luna")
    parser.add_argument("--effort", default="max")
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=_LOGICAL_TURN_TIMEOUT_MAX_SECONDS,
    )
    parser.add_argument("--compact", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_round(
        round_name=args.round,
        mode="run" if args.run else "preflight",
        model=args.model,
        effort=args.effort,
        timeout_seconds=args.timeout_seconds,
        preflight_round=args.preflight_round,
    )
    # A run report contains host-only execution details and is persisted by
    # ``run_round`` for capability-gated review.  Keep the run-mode process
    # boundary value-free: callers use the exit status, never stdout, to
    # determine success.  Preflight remains human-readable because it does not
    # contain candidate or generation-run material.
    if not args.run:
        print(_json(report, pretty=not args.compact))
    return 0 if report["status"] in {"ready", "complete"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
