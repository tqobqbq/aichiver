from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time
from threading import Lock, Thread, current_thread
from typing import Iterator, Mapping, Sequence

from webarchiver.site_ai.admitted_run_receipt import (
    admitted_run_receipt_is_verified,
)
from webarchiver.site_ai.package_tree import (
    PackageTree,
    PackageTreeEntry,
    PackageTreeError,
    normalize_tree_path,
)
from webarchiver.site_ai.resolver_boundary import (
    safe_resolver_cleanup_receipt,
    safe_resolver_config_generation_sha256,
    safe_resolver_observation_sha256,
)

REAL_GENERATION_REPORT_PROFILE = "webarchiver-site-ai-real-generation-v1"
AWAITING_CANDIDATE_READ_PROFILE = "webarchiver-site-ai-awaiting-candidate-read-v1"
AWAITING_CANDIDATE_READ_MAX_BYTES = 20_000
REVIEW_CANDIDATE_ROOT_ENV = "WEBARCHIVER_SITE_AI_REVIEW_CANDIDATE_ROOT"
REVIEW_ISOLATION_PROFILE_ENV = "WEBARCHIVER_SITE_AI_REVIEW_ISOLATION_PROFILE"
_REPORT_MAX_BYTES = 8 * 1024 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_SCOPE_UNIT_RE = re.compile(r"webarchiver-site-ai-review-[0-9]+-[0-9a-f]{16}\.scope\Z")
_CANDIDATE_NAMES = frozenset({"candidate", "candidate-after-review"})
_DATABASE_CLEANUP_PROFILE = "webarchiver-site-ai-database-cleanup-v1"
_DATABASE_CLEANUP_KEYS = frozenset(
    {
        "profile",
        "status",
        "database_absent",
        "roles_absent",
        "verified_role_count",
    }
)
REVIEW_EXECUTION_ISOLATION_PROFILE = (
    "bubblewrap-filesystem-process-resource-network-isolated-v1"
)
REVIEW_EXECUTION_NETWORK_ALLOWED_PROFILE = (
    "bubblewrap-filesystem-process-resource-host-network-explicit-high-risk-v1"
)
DEFAULT_REVIEW_TIMEOUT_SECONDS = 300.0
MAX_REVIEW_TIMEOUT_SECONDS = 3600.0
_TERMINATION_GRACE_SECONDS = 5.0
_SCOPE_STATUS_TIMEOUT_SECONDS = 2.0
_BWRAP_PATH = Path("/usr/bin/bwrap")
_PRLIMIT_PATH = Path("/usr/bin/prlimit")
_SYSTEMD_RUN_PATH = Path("/usr/bin/systemd-run")
_SYSTEMCTL_PATH = Path("/usr/bin/systemctl")
_BWRAP_RUNTIME_ROOTS = (Path("/usr"), Path("/lib"), Path("/lib64"))
_BWRAP_OPTIONAL_FILE_BINDS = ((Path("/etc/ld.so.cache"), Path("/etc/ld.so.cache")),)
_BWRAP_OPTIONAL_DIRECTORY_BINDS = (
    (Path("/etc/ca-certificates"), Path("/etc/ca-certificates")),
    (Path("/etc/ssl/certs"), Path("/etc/ssl/certs")),
)
_FIXED_HOSTNAME = "webarchiver-review"
_FIXED_HOSTS = (
    f"127.0.0.1 {_FIXED_HOSTNAME} localhost\n" f"::1 {_FIXED_HOSTNAME} localhost\n"
)
_FIXED_NSSWITCH = "hosts: files dns\n"
_RESOLVER_MAX_BYTES = 64 * 1024
_RESOLVER_MAX_NAMESERVERS = 3
_TMPFS_BYTES = 128 * 1024 * 1024
_RESOURCE_ADDRESS_SPACE_BYTES = 1024 * 1024 * 1024
_RESOURCE_CPU_SECONDS = 120
_RESOURCE_FILE_BYTES = 64 * 1024 * 1024
_RESOURCE_OPEN_FILES = 256
_RESOURCE_TASKS = 32
_RESOURCE_NPROC = 64
_RESOURCE_MEMORY_BYTES = 1024 * 1024 * 1024
_CAPABILITY_ISSUER = object()
_CAPABILITY_LOCK = Lock()
_ACTIVE_CAPABILITIES: dict["CandidateReviewCapability", "_CapabilityState"] = {}
_READ_CAPABILITY_ISSUER = object()
_READ_CAPABILITY_LOCK = Lock()
_ACTIVE_READ_CAPABILITIES: dict[
    "AwaitingCandidateReadCapability", "_AwaitingReadCapabilityState"
] = {}
_SAFE_PATH_PARTS = (
    os.fspath(Path(sys.executable).resolve().parent),
    "/usr/local/bin",
    "/usr/bin",
    "/bin",
)


class CandidateReviewIsolationError(RuntimeError):
    """A report candidate cannot be admitted to an isolated review."""


class CandidateReviewSourceChanged(CandidateReviewIsolationError):
    """The durable report candidate changed during an isolated review."""


class CandidateReviewReportChanged(CandidateReviewIsolationError):
    """The durable report changed during an isolated review."""


class CandidateReviewCopyChanged(CandidateReviewIsolationError):
    """The disposable review copy changed during command execution."""


class CandidateReviewCapabilityError(CandidateReviewIsolationError):
    """A review command did not present a live one-use capability."""


class AwaitingCandidateCapabilityError(CandidateReviewIsolationError):
    """A read did not present a live awaiting-candidate capability."""


class CandidateReviewExecutionError(CandidateReviewIsolationError):
    """A host-owned review command could not be started safely."""


class CandidateReviewExecutionTimeout(CandidateReviewExecutionError):
    """A bounded review command exceeded its host-owned deadline."""


class CandidateReviewOsIsolationUnavailable(CandidateReviewIsolationError):
    """A requested OS sandbox is not implemented by this review entrypoint."""


class CandidateReviewCapability:
    """Opaque, process-local authority to execute one isolated review command.

    Capabilities are issued only by :func:`isolated_report_candidate`, are bound
    to the issuing thread and context lifetime, and are consumed before command
    validation or execution.  They deliberately expose no candidate path.
    """

    __slots__ = ("_issuer",)

    def __init__(self, issuer: object = None) -> None:
        if issuer is not _CAPABILITY_ISSUER:
            raise CandidateReviewCapabilityError(
                "candidate review capability is unavailable"
            )
        self._issuer = issuer

    def __repr__(self) -> str:
        return "<CandidateReviewCapability>"

    def __reduce__(self) -> object:
        raise CandidateReviewCapabilityError(
            "candidate review capability is unavailable"
        )


class AwaitingCandidateReadCapability:
    """Opaque, thread-bound authority to list or read one final candidate.

    This capability deliberately cannot be passed to the isolated command
    executor.  It carries no command, process, network, database or write
    authority and remains live only inside :func:`open_awaiting_report_candidate`.
    """

    __slots__ = ("_issuer",)

    def __init__(self, issuer: object = None) -> None:
        if issuer is not _READ_CAPABILITY_ISSUER:
            raise AwaitingCandidateCapabilityError(
                "awaiting-candidate read capability is unavailable"
            )
        self._issuer = issuer

    def __repr__(self) -> str:
        return "<AwaitingCandidateReadCapability>"

    def __reduce__(self) -> object:
        raise AwaitingCandidateCapabilityError(
            "awaiting-candidate read capability is unavailable"
        )


@dataclass(frozen=True, slots=True)
class AwaitingCandidateFile:
    path: str
    mode: int
    byte_count: int


@dataclass(frozen=True, slots=True)
class AwaitingCandidateListing:
    profile: str
    file_count: int
    total_bytes: int
    files: tuple[AwaitingCandidateFile, ...]


@dataclass(frozen=True, slots=True)
class _CandidateInventory:
    digest: str
    file_count: int
    total_bytes: int
    files: tuple[str, ...]

    @classmethod
    def from_tree(cls, tree: PackageTree) -> "_CandidateInventory":
        return cls(
            digest=tree.digest,
            file_count=len(tree.entries),
            total_bytes=sum(len(entry.data) for entry in tree.entries),
            files=tuple(entry.path for entry in tree.entries),
        )


@dataclass(frozen=True, slots=True)
class _LoadedReport:
    document: Mapping[str, object]
    sha256: str


@dataclass(frozen=True, slots=True)
class _CapabilityState:
    owner_thread: Thread
    report: Path
    report_sha256: str
    source: Path
    source_tree: PackageTree
    source_inventory: _CandidateInventory
    review_root: Path
    temporary_root: Path
    hosts_file: Path
    nsswitch_file: Path
    resolv_file: Path


@dataclass(frozen=True, slots=True)
class _AwaitingReadCapabilityState:
    owner_thread: Thread
    report: Path
    report_sha256: str
    source: Path
    source_tree: PackageTree
    source_inventory: _CandidateInventory


@contextmanager
def isolated_report_candidate(
    report_path: str | Path,
    *,
    candidate_name: str | None = None,
    temporary_parent: str | Path | None = None,
) -> Iterator[CandidateReviewCapability]:
    """Issue one capability for a report-declared candidate review command.

    The report must prove a completed ``awaiting_review`` workflow, bind the
    selected candidate digest to the coordinated job and reviewed proof, and
    contain a successful evaluation-database cleanup receipt.  Its inventory
    and source :class:`PackageTree` must then agree exactly before an opaque
    capability is issued.  The durable path and disposable path are never
    returned to the caller.  The capability is process-local,
    issuing-thread-bound, valid only inside this context, and consumed by the
    first call to :func:`execute_isolated_report_candidate`.

    This boundary provides digest verification, environment minimization and a
    disposable working copy.  The only public execution function always uses
    the bubblewrap and cgroup boundary; there is no host-execution mode.
    """

    report = Path(report_path).expanduser().absolute()
    loaded = _load_report(report)
    selected_name, declaration = _select_candidate_declaration(
        loaded.document,
        candidate_name=candidate_name,
    )
    expected = _declared_inventory(declaration)
    _require_review_ready_report(
        loaded.document,
        candidate_digest=expected.digest,
    )
    source = report.parent / selected_name
    before = _capture_tree_or_fixed_error(
        source,
        CandidateReviewIsolationError,
        "report candidate is not a clean package tree",
    )
    observed = _CandidateInventory.from_tree(before)
    if observed != expected:
        raise CandidateReviewIsolationError(
            "report candidate does not match its declared inventory"
        )

    parent = None if temporary_parent is None else Path(temporary_parent)
    with tempfile.TemporaryDirectory(
        prefix="webarchiver-site-ai-review-",
        dir=parent,
    ) as raw_temporary:
        temporary = Path(raw_temporary)
        review_root = temporary / "candidate"
        network_root = temporary / "network"
        hosts_file = network_root / "hosts"
        nsswitch_file = network_root / "nsswitch.conf"
        resolv_file = network_root / "resolv.conf"
        setup_failed = False
        try:
            _materialize_tree(before, review_root)
            network_root.mkdir(mode=0o700)
            _write_private_config(hosts_file, _FIXED_HOSTS)
            _write_private_config(nsswitch_file, _FIXED_NSSWITCH)
            _write_private_config(resolv_file, _sanitized_resolver_config())
        except OSError:
            setup_failed = True
        if setup_failed:
            raise CandidateReviewIsolationError(
                "isolated candidate copy could not be created"
            )
        copied = _capture_tree_or_fixed_error(
            review_root,
            CandidateReviewIsolationError,
            "isolated candidate copy is not a clean package tree",
        )
        if copied != before or _CandidateInventory.from_tree(copied) != observed:
            raise CandidateReviewIsolationError(
                "isolated candidate copy does not match the report candidate"
            )
        state = _CapabilityState(
            owner_thread=current_thread(),
            report=report,
            report_sha256=loaded.sha256,
            source=source,
            source_tree=before,
            source_inventory=observed,
            review_root=review_root,
            temporary_root=temporary,
            hosts_file=hosts_file,
            nsswitch_file=nsswitch_file,
            resolv_file=resolv_file,
        )
        capability = _issue_capability(state)
        try:
            yield capability
        finally:
            _revoke_capability(capability)
            _require_report_unchanged(report, loaded.sha256)
            _require_source_unchanged(source, before, observed)
            _require_review_copy_unchanged(review_root, before, observed)


@contextmanager
def open_awaiting_report_candidate(
    report_path: str | Path,
) -> Iterator[AwaitingCandidateReadCapability]:
    """Open the final awaiting-review candidate for immutable host-only reads.

    Admission is identical to isolated command review, but the issued
    capability is deliberately separate and read-only.  This context creates
    no child process, disposable executable tree, resolver configuration,
    network namespace, database connection or write authority, and it exposes
    no host path.
    """

    report = Path(report_path).expanduser().absolute()
    loaded = _load_report(report)
    selected_name, declaration = _select_candidate_declaration(
        loaded.document,
        candidate_name=None,
    )
    expected = _declared_inventory(declaration)
    _require_review_ready_report(
        loaded.document,
        candidate_digest=expected.digest,
    )
    source = report.parent / selected_name
    before = _capture_tree_or_fixed_error(
        source,
        CandidateReviewIsolationError,
        "report candidate is not a clean package tree",
    )
    observed = _CandidateInventory.from_tree(before)
    if observed != expected:
        raise CandidateReviewIsolationError(
            "report candidate does not match its declared inventory"
        )
    state = _AwaitingReadCapabilityState(
        owner_thread=current_thread(),
        report=report,
        report_sha256=loaded.sha256,
        source=source,
        source_tree=before,
        source_inventory=observed,
    )
    capability = _issue_read_capability(state)
    try:
        yield capability
    finally:
        _revoke_read_capability(capability)
        _require_report_unchanged(report, loaded.sha256)
        _require_source_unchanged(source, before, observed)


def list_awaiting_report_candidate(
    capability: AwaitingCandidateReadCapability,
) -> AwaitingCandidateListing:
    """List immutable candidate metadata without exposing a host path.

    This host-review operation shares the exact awaiting-review admission and
    immutable snapshot used by isolated command review.  It creates no new
    command, process, network, database or write authority.
    """

    state = _lookup_read_capability(capability)
    _require_awaiting_read_state_unchanged(state)
    listing = AwaitingCandidateListing(
        profile=AWAITING_CANDIDATE_READ_PROFILE,
        file_count=len(state.source_tree.entries),
        total_bytes=sum(len(entry.data) for entry in state.source_tree.entries),
        files=tuple(
            AwaitingCandidateFile(
                path=entry.path,
                mode=entry.mode,
                byte_count=len(entry.data),
            )
            for entry in state.source_tree.entries
        ),
    )
    _require_awaiting_read_state_unchanged(state)
    return listing


def read_awaiting_report_candidate(
    capability: AwaitingCandidateReadCapability,
    relative_path: str,
    *,
    offset: int,
    max_bytes: int,
) -> bytes:
    """Return one bounded immutable byte range from a declared source file."""

    if (
        type(offset) is not int
        or offset < 0
        or offset > (1 << 63) - 1
        or type(max_bytes) is not int
        or max_bytes <= 0
        or max_bytes > AWAITING_CANDIDATE_READ_MAX_BYTES
    ):
        raise CandidateReviewIsolationError(
            "awaiting-review candidate read is unavailable"
        )
    state = _lookup_read_capability(capability)
    _require_awaiting_read_state_unchanged(state)
    try:
        normalized = normalize_tree_path(relative_path)
    except (PackageTreeError, TypeError, ValueError):
        normalized = None
    entry = next(
        (
            item
            for item in state.source_tree.entries
            if normalized is not None and item.path == normalized
        ),
        None,
    )
    if entry is None:
        raise CandidateReviewIsolationError(
            "awaiting-review candidate read is unavailable"
        )
    if offset >= len(entry.data):
        result = b""
    else:
        result = bytes(entry.data[offset : offset + max_bytes])
    _require_awaiting_read_state_unchanged(state)
    return result


def execute_isolated_report_candidate(
    capability: CandidateReviewCapability,
    command: Sequence[str | os.PathLike[str]],
    *,
    allow_network: bool = False,
    timeout_seconds: float = DEFAULT_REVIEW_TIMEOUT_SECONDS,
) -> int:
    """Consume ``capability`` and run one OS-isolated host-owned command.

    The command receives a new, explicit environment rather than ``os.environ``.
    It has a temporary HOME, TMP and XDG roots, a fixed executable search path,
    Python safe-path/user-site/bytecode guards, and one opaque candidate-root
    marker.  Direct CPython commands additionally receive ``-P`` so ``-E``
    cannot restore current-working-directory import shadowing.  No proxy,
    credential, Codex, instruction, skill, plugin or hook variable is inherited.
    A nonzero child return code is returned unchanged.

    Bubblewrap constructs an empty root, read-only binds only the system runtime
    and candidate, creates private proc/dev/bounded-tmpfs mounts, fixes the UTS
    hostname, unshares user/pid/ipc/uts/cgroup namespaces, drops capabilities
    and prevents nested user namespaces.  systemd cgroup limits and hard POSIX
    rlimits bound processes, memory, CPU, files and descriptors.  Child standard
    streams are disconnected so untrusted output cannot consume unbounded host
    memory or logs.  Network is unshared by default.  ``allow_network=True`` is
    an explicit high-risk opt-in that retains the host network namespace and is
    named as such in the public profile; it does not provide destination or
    loopback filtering.  No host home, repo, docs, Codex home, instruction,
    skill, plugin or hook tree is mounted.
    """

    state = _consume_capability(capability)
    normalized_command = _normalize_command(command)
    timeout = _normalize_timeout(timeout_seconds)
    if type(allow_network) is not bool:
        raise CandidateReviewExecutionError(
            "candidate review network policy is invalid"
        )
    _require_report_unchanged(state.report, state.report_sha256)
    _require_source_unchanged(
        state.source,
        state.source_tree,
        state.source_inventory,
    )
    _require_review_copy_unchanged(
        state.review_root,
        state.source_tree,
        state.source_inventory,
    )
    argv, cwd, environment = _bubblewrap_execution(
        state,
        normalized_command,
        allow_network=allow_network,
    )
    argv, scope_unit = _resource_limited_execution(
        argv,
        timeout_seconds=timeout,
    )

    execution_error: CandidateReviewExecutionError | None = None
    returncode: int | None = None
    try:
        returncode = _run_process_group(
            argv,
            cwd=cwd,
            environment=environment,
            scope_unit=scope_unit,
            timeout_seconds=timeout,
        )
    except CandidateReviewExecutionError as exc:
        execution_error = exc

    _require_report_unchanged(state.report, state.report_sha256)
    _require_source_unchanged(
        state.source,
        state.source_tree,
        state.source_inventory,
    )
    _require_review_copy_unchanged(
        state.review_root,
        state.source_tree,
        state.source_inventory,
    )
    if execution_error is not None:
        raise execution_error
    if returncode is None:
        raise CandidateReviewExecutionError("candidate review command failed")
    return returncode


def _bubblewrap_execution(
    state: _CapabilityState,
    command: tuple[str, ...],
    *,
    allow_network: bool,
) -> tuple[tuple[str, ...], Path, dict[str, str]]:
    executable = _resolve_isolated_executable(command[0])
    reviewed_command = _python_safe_command(executable, command[1:])
    if not _bounded_plain_executable(_BWRAP_PATH) or _forbidden_host_bind(
        state.review_root
    ):
        raise CandidateReviewOsIsolationUnavailable(
            "candidate review OS isolation is unavailable"
        )

    runtime_binds: list[tuple[Path, Path]] = []
    for target in _BWRAP_RUNTIME_ROOTS:
        try:
            source = target.resolve(strict=True)
        except OSError:
            source = None
        if source is None or not source.is_dir() or _forbidden_host_bind(source):
            raise CandidateReviewOsIsolationUnavailable(
                "candidate review OS isolation is unavailable"
            )
        runtime_binds.append((source, target))

    argv: list[str] = [
        os.fspath(_BWRAP_PATH),
        "--die-with-parent",
        "--new-session",
        "--unshare-user",
        "--disable-userns",
        "--assert-userns-disabled",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup",
        "--hostname",
        _FIXED_HOSTNAME,
        "--uid",
        "0",
        "--gid",
        "0",
        "--cap-drop",
        "ALL",
        "--clearenv",
    ]
    if not allow_network:
        argv += ["--unshare-net"]
    for source, target in runtime_binds:
        argv += ["--ro-bind", os.fspath(source), os.fspath(target)]
    argv += ["--dir", "/etc", "--dir", "/etc/ssl"]
    for source, target in _BWRAP_OPTIONAL_DIRECTORY_BINDS:
        resolved = _safe_optional_bind_source(source, directory=True)
        if resolved is not None:
            argv += ["--ro-bind", os.fspath(resolved), os.fspath(target)]
    for source, target in _BWRAP_OPTIONAL_FILE_BINDS:
        resolved = _safe_optional_bind_source(source, directory=False)
        if resolved is not None:
            argv += ["--ro-bind", os.fspath(resolved), os.fspath(target)]
    private_configs = [
        (state.hosts_file, Path("/etc/hosts")),
        (state.nsswitch_file, Path("/etc/nsswitch.conf")),
    ]
    if allow_network:
        private_configs.append((state.resolv_file, Path("/etc/resolv.conf")))
    for source, target in private_configs:
        if not _bounded_private_config(source) or _forbidden_host_bind(source):
            raise CandidateReviewOsIsolationUnavailable(
                "candidate review OS isolation is unavailable"
            )
        argv += ["--ro-bind", os.fspath(source), os.fspath(target)]
    argv += [
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        str(_TMPFS_BYTES),
        "--tmpfs",
        "/tmp",
        "--dir",
        "/tmp/home",
        "--dir",
        "/tmp/pycache",
        "--dir",
        "/tmp/cache",
        "--dir",
        "/tmp/config",
        "--dir",
        "/tmp/data",
        "--ro-bind",
        os.fspath(state.review_root),
        "/candidate",
        "--remount-ro",
        "/",
        "--chdir",
        "/candidate",
    ]
    child_environment = _review_command_environment(
        allow_network=allow_network,
    )
    for name, value in sorted(child_environment.items()):
        argv += ["--setenv", name, value]
    argv += ["--", *reviewed_command]
    launcher_environment = {
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PATH": os.pathsep.join(dict.fromkeys(_SAFE_PATH_PARTS)),
    }
    return tuple(argv), state.temporary_root, launcher_environment


def _python_safe_command(
    executable: str,
    arguments: tuple[str, ...],
) -> tuple[str, ...]:
    name = Path(executable).name.casefold()
    if re.fullmatch(r"python(?:[0-9]+(?:\.[0-9]+)*)?", name):
        return executable, "-P", *arguments
    return executable, *arguments


def _resource_limited_execution(
    command: tuple[str, ...],
    *,
    timeout_seconds: float,
) -> tuple[tuple[str, ...], str]:
    if not all(
        _bounded_plain_executable(path)
        for path in (_SYSTEMD_RUN_PATH, _SYSTEMCTL_PATH, _PRLIMIT_PATH)
    ):
        raise CandidateReviewOsIsolationUnavailable(
            "candidate review OS isolation is unavailable"
        )
    scope_unit = (
        f"webarchiver-site-ai-review-{os.getpid()}-{secrets.token_hex(8)}.scope"
    )
    runtime_seconds = math.ceil(timeout_seconds + _TERMINATION_GRACE_SECONDS + 1.0)
    argv = (
        os.fspath(_SYSTEMD_RUN_PATH),
        "--system",
        "--scope",
        "--quiet",
        "--collect",
        "--no-ask-password",
        "--expand-environment=no",
        "--description=Webarchiver isolated candidate review",
        f"--unit={scope_unit}",
        f"--property=MemoryMax={_RESOURCE_MEMORY_BYTES}",
        "--property=MemorySwapMax=0",
        f"--property=TasksMax={_RESOURCE_TASKS}",
        "--property=CPUQuota=100%",
        f"--property=RuntimeMaxSec={runtime_seconds}s",
        "--",
        os.fspath(_PRLIMIT_PATH),
        (f"--as={_RESOURCE_ADDRESS_SPACE_BYTES}:" f"{_RESOURCE_ADDRESS_SPACE_BYTES}"),
        f"--cpu={_RESOURCE_CPU_SECONDS}:{_RESOURCE_CPU_SECONDS}",
        f"--fsize={_RESOURCE_FILE_BYTES}:{_RESOURCE_FILE_BYTES}",
        f"--nofile={_RESOURCE_OPEN_FILES}:{_RESOURCE_OPEN_FILES}",
        f"--nproc={_RESOURCE_NPROC}:{_RESOURCE_NPROC}",
        "--core=0:0",
        "--",
        *command,
    )
    return argv, scope_unit


def _resolve_isolated_executable(value: str) -> str:
    raw = Path(value)
    if raw.is_absolute():
        candidates = (raw,)
    elif len(raw.parts) == 1:
        candidates = tuple(Path(parent) / value for parent in _SAFE_PATH_PARTS)
    else:
        candidates = ()
    allowed_roots = tuple(root.resolve(strict=False) for root in _BWRAP_RUNTIME_ROOTS)
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if (
            _bounded_plain_executable(resolved)
            and any(resolved.is_relative_to(root) for root in allowed_roots)
            and not _forbidden_host_bind(resolved)
        ):
            return os.fspath(resolved)
    raise CandidateReviewExecutionError(
        "candidate review command is unavailable in the isolated runtime"
    )


def _bounded_plain_executable(path: Path) -> bool:
    try:
        observed = path.stat()
    except OSError:
        return False
    return bool(
        stat.S_ISREG(observed.st_mode)
        and observed.st_size >= 0
        and observed.st_size <= 64 * 1024 * 1024
        and os.access(path, os.X_OK)
    )


def _safe_optional_bind_source(path: Path, *, directory: bool) -> Path | None:
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    if _forbidden_host_bind(resolved):
        return None
    if directory and not resolved.is_dir():
        return None
    if not directory and not resolved.is_file():
        return None
    return resolved


def _forbidden_host_bind(path: Path) -> bool:
    resolved = path.resolve(strict=False)
    return resolved == Path("/root") or resolved.is_relative_to(Path("/root"))


def _run_process_group(
    argv: tuple[str, ...],
    *,
    cwd: Path,
    environment: Mapping[str, str],
    scope_unit: str,
    timeout_seconds: float,
) -> int:
    if _SCOPE_UNIT_RE.fullmatch(scope_unit) is None:
        raise CandidateReviewExecutionError(
            "candidate review resource scope is invalid"
        )
    spawn_failed = False
    try:
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=dict(environment),
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError):
        spawn_failed = True
        process = None
    if spawn_failed or process is None:
        raise CandidateReviewExecutionError(
            "candidate review command could not be started"
        )

    timed_out = False
    try:
        returncode = process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        returncode = None
    except BaseException as interruption:
        try:
            _terminate_process_group(process, scope_unit=scope_unit)
        except CandidateReviewExecutionError as cleanup_error:
            raise cleanup_error from None
        if isinstance(interruption, Exception):
            raise CandidateReviewExecutionError(
                "candidate review command failed"
            ) from None
        raise
    if timed_out:
        _terminate_process_group(process, scope_unit=scope_unit)
        raise CandidateReviewExecutionTimeout("candidate review command timed out")
    if returncode is None:
        _terminate_process_group(process, scope_unit=scope_unit)
        raise CandidateReviewExecutionError("candidate review command failed")
    if not _wait_resource_scope_inactive(scope_unit):
        _signal_resource_scope(scope_unit, signal.SIGTERM)
        _signal_resource_scope(scope_unit, signal.SIGKILL)
        if not _wait_resource_scope_inactive(scope_unit):
            raise CandidateReviewExecutionError(
                "candidate review resource scope could not be cleaned"
            )
        raise CandidateReviewExecutionError(
            "candidate review command left background processes"
        )
    return int(returncode)


def _terminate_process_group(
    process: subprocess.Popen[object],
    *,
    scope_unit: str,
) -> None:
    _signal_resource_scope(scope_unit, signal.SIGTERM)
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except BaseException:
        pass
    try:
        process.wait(timeout=_TERMINATION_GRACE_SECONDS / 2)
    except BaseException:
        pass
    _signal_resource_scope(scope_unit, signal.SIGKILL)
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except BaseException:
        pass
    try:
        process.wait(timeout=_TERMINATION_GRACE_SECONDS / 2)
    except BaseException:
        pass
    if not _wait_resource_scope_inactive(scope_unit):
        raise CandidateReviewExecutionError(
            "candidate review resource scope could not be cleaned"
        )


def _signal_resource_scope(scope_unit: str, sent_signal: signal.Signals) -> None:
    if _SCOPE_UNIT_RE.fullmatch(scope_unit) is None or not _bounded_plain_executable(
        _SYSTEMCTL_PATH
    ):
        return
    try:
        subprocess.run(
            (
                os.fspath(_SYSTEMCTL_PATH),
                "--system",
                "kill",
                "--kill-whom=all",
                f"--signal={sent_signal.name}",
                scope_unit,
            ),
            env={
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
            },
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            timeout=_TERMINATION_GRACE_SECONDS / 2,
            check=False,
        )
    except BaseException:
        pass


def _wait_resource_scope_inactive(scope_unit: str) -> bool:
    if _SCOPE_UNIT_RE.fullmatch(scope_unit) is None or not _bounded_plain_executable(
        _SYSTEMCTL_PATH
    ):
        return False
    deadline = time.monotonic() + _SCOPE_STATUS_TIMEOUT_SECONDS
    while True:
        try:
            result = subprocess.run(
                (
                    os.fspath(_SYSTEMCTL_PATH),
                    "--system",
                    "is-active",
                    "--quiet",
                    scope_unit,
                ),
                env={
                    "LANG": "C.UTF-8",
                    "LC_ALL": "C.UTF-8",
                    "PATH": "/usr/bin:/bin",
                },
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                timeout=min(0.5, _SCOPE_STATUS_TIMEOUT_SECONDS),
                check=False,
            )
        except BaseException:
            return False
        if result.returncode in (3, 4):
            return True
        if result.returncode != 0 or time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _issue_capability(state: _CapabilityState) -> CandidateReviewCapability:
    capability = CandidateReviewCapability(_CAPABILITY_ISSUER)
    with _CAPABILITY_LOCK:
        _ACTIVE_CAPABILITIES[capability] = state
    return capability


def _lookup_capability(
    capability: CandidateReviewCapability,
) -> _CapabilityState:
    if type(capability) is not CandidateReviewCapability:
        raise CandidateReviewCapabilityError(
            "candidate review capability is unavailable"
        )
    with _CAPABILITY_LOCK:
        state = _ACTIVE_CAPABILITIES.get(capability)
        if state is None or state.owner_thread is not current_thread():
            state = None
    if state is None:
        raise CandidateReviewCapabilityError(
            "candidate review capability is unavailable"
        )
    return state


def _issue_read_capability(
    state: _AwaitingReadCapabilityState,
) -> AwaitingCandidateReadCapability:
    capability = AwaitingCandidateReadCapability(_READ_CAPABILITY_ISSUER)
    with _READ_CAPABILITY_LOCK:
        _ACTIVE_READ_CAPABILITIES[capability] = state
    return capability


def _lookup_read_capability(
    capability: AwaitingCandidateReadCapability,
) -> _AwaitingReadCapabilityState:
    if type(capability) is not AwaitingCandidateReadCapability:
        raise AwaitingCandidateCapabilityError(
            "awaiting-candidate read capability is unavailable"
        )
    with _READ_CAPABILITY_LOCK:
        state = _ACTIVE_READ_CAPABILITIES.get(capability)
        if state is None or state.owner_thread is not current_thread():
            state = None
    if state is None:
        raise AwaitingCandidateCapabilityError(
            "awaiting-candidate read capability is unavailable"
        )
    return state


def _revoke_read_capability(
    capability: AwaitingCandidateReadCapability,
) -> None:
    with _READ_CAPABILITY_LOCK:
        _ACTIVE_READ_CAPABILITIES.pop(capability, None)


def _require_awaiting_read_state_unchanged(
    state: _AwaitingReadCapabilityState,
) -> None:
    _require_report_unchanged(state.report, state.report_sha256)
    _require_source_unchanged(
        state.source,
        state.source_tree,
        state.source_inventory,
    )


def _consume_capability(
    capability: CandidateReviewCapability,
) -> _CapabilityState:
    if type(capability) is not CandidateReviewCapability:
        raise CandidateReviewCapabilityError(
            "candidate review capability is unavailable"
        )
    with _CAPABILITY_LOCK:
        state = _ACTIVE_CAPABILITIES.get(capability)
        if state is None or state.owner_thread is not current_thread():
            state = None
        else:
            del _ACTIVE_CAPABILITIES[capability]
    if state is None:
        raise CandidateReviewCapabilityError(
            "candidate review capability is unavailable"
        )
    return state


def _revoke_capability(capability: CandidateReviewCapability) -> None:
    with _CAPABILITY_LOCK:
        _ACTIVE_CAPABILITIES.pop(capability, None)


def _normalize_command(
    command: Sequence[str | os.PathLike[str]],
) -> tuple[str, ...]:
    if isinstance(command, (str, bytes, bytearray)):
        raise CandidateReviewExecutionError("candidate review command is invalid")
    try:
        values = tuple(os.fspath(value) for value in command)
    except (TypeError, ValueError):
        values = ()
    if (
        not values
        or len(values) > 256
        or any(
            not isinstance(value, str) or not value or "\x00" in value
            for value in values
        )
    ):
        raise CandidateReviewExecutionError("candidate review command is invalid")
    if sum(len(value.encode("utf-8", "surrogatepass")) for value in values) > 64 * 1024:
        raise CandidateReviewExecutionError("candidate review command is invalid")
    return values


def _normalize_timeout(value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0
        or float(value) > MAX_REVIEW_TIMEOUT_SECONDS
    ):
        raise CandidateReviewExecutionError("candidate review timeout is invalid")
    return float(value)


def _review_command_environment(
    *,
    allow_network: bool,
) -> dict[str, str]:
    safe_path = os.pathsep.join(dict.fromkeys(_SAFE_PATH_PARTS))
    return {
        "HOME": "/tmp/home",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PATH": safe_path,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
        "PYTHONNOUSERSITE": "1",
        "PYTHONPYCACHEPREFIX": "/tmp/pycache",
        "PYTHONSAFEPATH": "1",
        REVIEW_CANDIDATE_ROOT_ENV: "/candidate",
        REVIEW_ISOLATION_PROFILE_ENV: (
            REVIEW_EXECUTION_NETWORK_ALLOWED_PROFILE
            if allow_network
            else REVIEW_EXECUTION_ISOLATION_PROFILE
        ),
        "TEMP": "/tmp",
        "TMP": "/tmp",
        "TMPDIR": "/tmp",
        "TZ": "UTC",
        "XDG_CACHE_HOME": "/tmp/cache",
        "XDG_CONFIG_HOME": "/tmp/config",
        "XDG_DATA_HOME": "/tmp/data",
    }


def _write_private_config(path: Path, content: str) -> None:
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o400,
    )
    try:
        payload = content.encode("ascii")
        written = 0
        while written < len(payload):
            count = os.write(descriptor, payload[written:])
            if count <= 0:
                raise OSError("short private config write")
            written += count
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sanitized_resolver_config() -> str:
    try:
        source = Path("/etc/resolv.conf").resolve(strict=True)
        payload = _read_stable_plain_file(source, max_bytes=_RESOLVER_MAX_BYTES)
        text = payload.decode("ascii")
    except (CandidateReviewIsolationError, OSError, UnicodeDecodeError):
        return ""
    nameservers: list[str] = []
    for raw_line in text.splitlines():
        fields = raw_line.split()
        if len(fields) != 2 or fields[0] != "nameserver":
            continue
        try:
            address = ipaddress.ip_address(fields[1])
        except ValueError:
            continue
        normalized = address.compressed
        if normalized not in nameservers:
            nameservers.append(normalized)
        if len(nameservers) == _RESOLVER_MAX_NAMESERVERS:
            break
    return "".join(f"nameserver {address}\n" for address in nameservers)


def _bounded_private_config(path: Path) -> bool:
    try:
        observed = path.stat(follow_symlinks=False)
    except OSError:
        return False
    return bool(
        stat.S_ISREG(observed.st_mode)
        and observed.st_size >= 0
        and observed.st_size <= _RESOLVER_MAX_BYTES
        and observed.st_nlink == 1
        and observed.st_uid == os.getuid()
        and observed.st_mode & 0o177 == 0
    )


def _load_report(path: Path) -> _LoadedReport:
    payload = _read_stable_plain_file(path, max_bytes=_REPORT_MAX_BYTES)
    malformed = False
    try:
        document = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_object_without_duplicate_keys,
        )
    except (ValueError, RecursionError, OverflowError):
        malformed = True
        document = None
    if malformed:
        raise CandidateReviewIsolationError("real-generation report is malformed")
    if (
        not isinstance(document, dict)
        or document.get("profile") != REAL_GENERATION_REPORT_PROFILE
        or not isinstance(document.get("workflow"), dict)
    ):
        raise CandidateReviewIsolationError("real-generation report is unsupported")
    return _LoadedReport(
        document=document,
        sha256=hashlib.sha256(payload).hexdigest(),
    )


def _select_candidate_declaration(
    document: Mapping[str, object],
    *,
    candidate_name: str | None,
) -> tuple[str, Mapping[str, object]]:
    if candidate_name is not None and candidate_name not in _CANDIDATE_NAMES:
        raise CandidateReviewIsolationError("candidate selector is unsupported")
    workflow = document.get("workflow")
    assert isinstance(workflow, dict)
    names = (
        (candidate_name,)
        if candidate_name is not None
        else ("candidate-after-review", "candidate")
    )
    for name in names:
        assert name is not None
        declarations: list[Mapping[str, object]] = []
        direct = workflow.get(name)
        if isinstance(direct, dict):
            declarations.append(direct)
        if name == "candidate-after-review":
            revision = workflow.get("revision")
            nested = revision.get(name) if isinstance(revision, dict) else None
            if isinstance(nested, dict):
                declarations.append(nested)
        if len(declarations) > 1:
            raise CandidateReviewIsolationError(
                "real-generation report has ambiguous candidate declarations"
            )
        if declarations:
            return name, declarations[0]
    raise CandidateReviewIsolationError(
        "real-generation report declares no reviewable candidate"
    )


def _require_review_ready_report(
    document: Mapping[str, object],
    *,
    candidate_digest: str,
) -> None:
    """Admit only a terminal report whose review proof binds this candidate.

    The report is the sole durable release record available after the
    evaluation database has been destroyed.  Every binding field is therefore
    mandatory and checked with exact JSON scalar types.  A generic fixed error
    keeps malformed or stale reports fail-closed without exposing their
    contents to a review command.
    """

    workflow = document.get("workflow")
    sections = document.get("sections")
    job = workflow.get("job") if isinstance(workflow, dict) else None
    review = job.get("review") if isinstance(job, dict) else None
    cleanup = sections.get("database_cleanup") if isinstance(sections, dict) else None
    resolver_config = (
        sections.get("resolver_config_generation")
        if isinstance(sections, dict)
        else None
    )
    resolver_observation = (
        sections.get("resolver_observation")
        if isinstance(sections, dict)
        else None
    )
    resolver_cleanup = (
        sections.get("resolver_cleanup") if isinstance(sections, dict) else None
    )
    resolver_config_sha256 = safe_resolver_config_generation_sha256(
        resolver_config
    )
    job_id = workflow.get("job_id") if isinstance(workflow, dict) else None
    nested_job_id = job.get("job_id") if isinstance(job, dict) else None
    claim_epoch = job.get("claim_epoch") if isinstance(job, dict) else None
    reviewed_epoch = review.get("reviewed_epoch") if isinstance(review, dict) else None

    ready = bool(
        admitted_run_receipt_is_verified(document)
        and document.get("uses_real_llm") is True
        and type(document.get("status")) is str
        and document.get("status") == "complete"
        and type(document.get("candidate_outcome")) is str
        and document.get("candidate_outcome") == "awaiting_review"
        and isinstance(workflow, dict)
        and type(workflow.get("status")) is str
        and workflow.get("status") == "awaiting_review"
        and type(job_id) is int
        and job_id > 0
        and isinstance(job, dict)
        and type(nested_job_id) is int
        and nested_job_id == job_id
        and type(job.get("state")) is str
        and job.get("state") == "awaiting_review"
        and job.get("candidate_digest") == candidate_digest
        and type(claim_epoch) is int
        and claim_epoch > 0
        and isinstance(review, dict)
        and review.get("candidate_digest") == candidate_digest
        and review.get("matches_candidate") is True
        and type(reviewed_epoch) is int
        and reviewed_epoch == claim_epoch
        and type(cleanup) is dict
        and set(cleanup) == _DATABASE_CLEANUP_KEYS
        and type(cleanup.get("profile")) is str
        and cleanup.get("profile") == _DATABASE_CLEANUP_PROFILE
        and type(cleanup.get("status")) is str
        and cleanup.get("status") == "ready"
        and cleanup.get("database_absent") is True
        and cleanup.get("roles_absent") is True
        and type(cleanup.get("verified_role_count")) is int
        and cleanup.get("verified_role_count") == 4
        and resolver_config_sha256 is not None
        and safe_resolver_observation_sha256(
            resolver_observation,
            config_generation_sha256=resolver_config_sha256,
        )
        is not None
        and safe_resolver_cleanup_receipt(resolver_cleanup) is not None
    )
    if not ready:
        raise CandidateReviewIsolationError(
            "real-generation report is not ready for candidate review"
        )


def _declared_inventory(
    declaration: Mapping[str, object],
) -> _CandidateInventory:
    digest = declaration.get("digest")
    file_count = declaration.get("file_count")
    total_bytes = declaration.get("bytes")
    raw_files = declaration.get("files")
    if (
        not isinstance(digest, str)
        or _SHA256_RE.fullmatch(digest) is None
        or isinstance(file_count, bool)
        or not isinstance(file_count, int)
        or file_count < 0
        or isinstance(total_bytes, bool)
        or not isinstance(total_bytes, int)
        or total_bytes < 0
        or not isinstance(raw_files, list)
        or len(raw_files) != file_count
        or any(not isinstance(path, str) for path in raw_files)
    ):
        raise CandidateReviewIsolationError(
            "real-generation candidate inventory is malformed"
        )
    malformed_paths = False
    try:
        files = tuple(normalize_tree_path(path) for path in raw_files)
    except PackageTreeError:
        malformed_paths = True
        files = ()
    if malformed_paths:
        raise CandidateReviewIsolationError(
            "real-generation candidate inventory is malformed"
        )
    if files != tuple(sorted(set(files), key=lambda value: value.encode("utf-8"))):
        raise CandidateReviewIsolationError(
            "real-generation candidate inventory is not canonical"
        )
    return _CandidateInventory(
        digest=digest,
        file_count=file_count,
        total_bytes=total_bytes,
        files=files,
    )


def _materialize_tree(tree: PackageTree, root: Path) -> None:
    root.mkdir(mode=0o700)
    for entry in tree.entries:
        target = root.joinpath(*entry.path.split("/"))
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _write_entry(target, entry)


def _write_entry(path: Path, entry: PackageTreeEntry) -> None:
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    try:
        handle = os.fdopen(descriptor, "wb")
        descriptor = -1
        with handle:
            handle.write(entry.data)
        path.chmod(0o700 if entry.executable else 0o600)
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _require_source_unchanged(
    source: Path,
    before: PackageTree,
    inventory: _CandidateInventory,
) -> None:
    after = _capture_tree_or_fixed_error(
        source,
        CandidateReviewSourceChanged,
        "report candidate changed during isolated review",
    )
    if (
        after != before
        or after.digest != before.digest
        or _CandidateInventory.from_tree(after) != inventory
    ):
        raise CandidateReviewSourceChanged(
            "report candidate changed during isolated review"
        )


def _require_review_copy_unchanged(
    review_root: Path,
    before: PackageTree,
    inventory: _CandidateInventory,
) -> None:
    after = _capture_tree_or_fixed_error(
        review_root,
        CandidateReviewCopyChanged,
        "isolated candidate copy changed during review",
    )
    if (
        after != before
        or after.digest != before.digest
        or _CandidateInventory.from_tree(after) != inventory
    ):
        raise CandidateReviewCopyChanged(
            "isolated candidate copy changed during review"
        )


def _require_report_unchanged(report: Path, expected_sha256: str) -> None:
    failed = False
    try:
        payload = _read_stable_plain_file(report, max_bytes=_REPORT_MAX_BYTES)
    except CandidateReviewIsolationError:
        failed = True
        payload = b""
    if failed or hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise CandidateReviewReportChanged(
            "real-generation report changed during isolated review"
        )


def _capture_tree_or_fixed_error(
    root: Path,
    error_type: type[CandidateReviewIsolationError],
    message: str,
) -> PackageTree:
    failed = False
    try:
        tree = PackageTree.capture(root)
    except (OSError, PackageTreeError):
        failed = True
        tree = None
    if failed or tree is None:
        raise error_type(message)
    return tree


def _object_without_duplicate_keys(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise CandidateReviewIsolationError(
                "real-generation report contains duplicate keys"
            )
        result[key] = value
    return result


def _read_stable_plain_file(path: Path, *, max_bytes: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    open_failed = False
    try:
        descriptor = os.open(path, flags)
    except OSError:
        open_failed = True
        descriptor = -1
    if open_failed:
        raise CandidateReviewIsolationError("real-generation report is unavailable")
    try:
        io_failed = False
        try:
            before = os.fstat(descriptor)
        except OSError:
            io_failed = True
            before = None
        if io_failed or before is None:
            raise CandidateReviewIsolationError(
                "real-generation report changed while reading"
            )
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size < 0
            or before.st_size > max_bytes
        ):
            raise CandidateReviewIsolationError(
                "real-generation report is not a bounded plain file"
            )
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            try:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
            except OSError:
                io_failed = True
                break
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        try:
            after = os.fstat(descriptor)
        except OSError:
            io_failed = True
            after = None
        if (
            io_failed
            or after is None
            or len(payload) > max_bytes
            or _stat_fingerprint(after) != _stat_fingerprint(before)
        ):
            raise CandidateReviewIsolationError(
                "real-generation report changed while reading"
            )
        lstat_failed = False
        try:
            visible = path.lstat()
        except OSError:
            lstat_failed = True
            visible = None
        if lstat_failed or visible is None:
            raise CandidateReviewIsolationError(
                "real-generation report changed while reading"
            )
        if (visible.st_dev, visible.st_ino) != (
            before.st_dev,
            before.st_ino,
        ) or _stat_fingerprint(visible) != _stat_fingerprint(before):
            raise CandidateReviewIsolationError(
                "real-generation report changed while reading"
            )
        return payload
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _stat_fingerprint(value: os.stat_result) -> tuple[int, ...]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_size,
        value.st_nlink,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )
