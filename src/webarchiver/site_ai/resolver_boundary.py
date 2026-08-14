"""Fresh, observed DNS-over-HTTPS boundary for real-generation evals.

The host owns one no-cache ``dnss`` daemon per preflight or run.  Static
configuration identity is deliberately separate from the observations made for
that particular daemon and mount namespace.  Proxy coordinates reach systemd
through one root-only EnvironmentFile and are never placed in argv or reports.

This boundary controls the first application-layer ``getaddrinfo`` observation.
It does not pin the later transport connection or resolution performed by a
selected HTTP proxy, and therefore is not a connection-level SSRF closure.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import socket
import stat
import subprocess
import time
from typing import Iterator, NoReturn


RESOLVER_PROFILE = "webarchiver-site-ai-real-generation-resolver-v3"
RESOLVER_CONFIG_GENERATION_PROFILE = (
    "webarchiver-site-ai-resolver-config-generation-v1"
)
RESOLVER_OBSERVATION_PROFILE = "webarchiver-site-ai-resolver-observation-v1"
RESOLVER_CLEANUP_PROFILE = "webarchiver-site-ai-resolver-cleanup-v2"
RESOLVER_BINARY = Path("/usr/bin/dnss")
RESOLVER_DOH_UPSTREAM = "https://dns.google/dns-query"
RESOLVER_FALLBACK_UPSTREAM = "127.0.0.1:9"
RESOLVER_CONFIG_PROFILE = "dnss-doh-proxy-loopback-no-cache-v1"
RESOLVER_RESOLV_PROFILE = "glibc-loopback-nameserver-v1"
_SYSTEMD_RUN = Path("/usr/bin/systemd-run")
_SYSTEMCTL = Path("/usr/bin/systemctl")
_MOUNT = Path("/usr/bin/mount")
_DPKG_QUERY = Path("/usr/bin/dpkg-query")
_CGROUP_ROOT = Path("/sys/fs/cgroup")
_UNIT_RE = re.compile(
    r"webarchiver-site-ai-resolver-[0-9]+-[0-9a-f]{16}\.service\Z"
)
_CONTROL_GROUP_RE = re.compile(r"/(?:[-A-Za-z0-9_.:@]+/?)+\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_MAX_BINARY_BYTES = 64 * 1024 * 1024
_MAX_SYSTEMCTL_OUTPUT_BYTES = 16 * 1024
_START_TIMEOUT_SECONDS = 10.0
_STOP_TIMEOUT_SECONDS = 5.0
_ENVIRONMENT_FILE_NAME = "proxy.env"
_RESOLV_FILE_NAME = "resolv.conf"
_RUNTIME_ENTRY_NAMES = frozenset({_ENVIRONMENT_FILE_NAME, _RESOLV_FILE_NAME})
RESOLVER_NAMESPACE_ENTRY_EXIT = 120
RESOLVER_NAMESPACE_BODY_EXIT = 121
_STATIC_SYSTEMD_PROPERTIES = (
    "IPAddressDeny=any",
    # The daemon accepts queries on one randomized 127/8 address and reaches
    # only the fixed loopback proxy; it has no non-loopback egress.
    "IPAddressAllow=127.0.0.0/8",
    "IPAddressAllow=::1/128",
    "SocketBindDeny=any",
    "SocketBindAllow=ipv4:udp:53",
    "SocketBindAllow=ipv4:tcp:53",
    "AmbientCapabilities=CAP_NET_BIND_SERVICE",
    "CapabilityBoundingSet=CAP_NET_BIND_SERVICE",
    "StandardOutput=null",
    "StandardError=null",
    "ProtectProc=invisible",
    "ProcSubset=pid",
    "NoNewPrivileges=yes",
    "PrivateTmp=yes",
    "ProtectSystem=strict",
    "ProtectHome=yes",
    "PrivateDevices=yes",
    "ProtectControlGroups=yes",
    "ProtectKernelModules=yes",
    "ProtectKernelTunables=yes",
    "ProtectKernelLogs=yes",
    "ProtectClock=yes",
    "RestrictNamespaces=yes",
    "LockPersonality=yes",
    "RestrictRealtime=yes",
    "RestrictSUIDSGID=yes",
    "SystemCallArchitectures=native",
    "SystemCallFilter=@system-service",
    "MemoryMax=134217728",
    "MemorySwapMax=0",
    "TasksMax=32",
    "UMask=0077",
)
_SYSTEMD_SHOW_PROPERTIES = (
    "LoadState",
    "ActiveState",
    "SubState",
    "MainPID",
    "ControlGroup",
)


class ResolverBoundaryError(RuntimeError):
    """The resolver boundary or one of its absence proofs failed."""


class _ProcessIdentityAbsent(ResolverBoundaryError):
    """The exact procfs identity no longer exists."""


@dataclass(frozen=True, slots=True)
class _ServiceIdentity:
    main_pid: int
    main_pid_start_time: str
    control_group: str


@dataclass(frozen=True, slots=True)
class _RuntimeRootLease:
    """Open descriptors binding cleanup to the directory created by start."""

    parent_fd: int
    root_fd: int
    identity: tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class ResolverBoundary:
    """One live daemon; paths and process identities never enter reports."""

    unit: str
    address: str
    runtime_root: Path
    resolv_file: Path
    environment_file: Path
    config_generation: dict[str, object]
    activation_id_sha256: str
    owner_pid: int
    owner_mount_namespace: tuple[int, int]
    service: _ServiceIdentity
    runtime_lease: _RuntimeRootLease


def resolver_config_generation() -> dict[str, object]:
    """Return the static, value-free resolver configuration identity."""

    return {
        "status": "ready",
        "profile": RESOLVER_CONFIG_GENERATION_PROFILE,
        "implementation_sha256": _stable_binary_sha256(Path(__file__)),
        "binary_sha256": _stable_binary_sha256(RESOLVER_BINARY),
        "package_version": _installed_package_version(),
        "config_sha256": _sha256_text(_canonical_config_identity()),
        "resolv_sha256": _sha256_text(_canonical_resolv_identity()),
        "cache_enabled": False,
        "monitoring_enabled": False,
        "proxy_argument_exposed": False,
        "proxy_log_enabled": False,
        "application_dns_only": True,
        "connection_level_ssrf_closed": False,
        "proxy_secondary_resolution_pinned": False,
    }


def resolver_static_receipt() -> dict[str, object]:
    """Compatibility name for the static configuration generation."""

    return resolver_config_generation()


_CONFIG_GENERATION_KEYS = frozenset(
    {
        "status",
        "profile",
        "implementation_sha256",
        "binary_sha256",
        "package_version",
        "config_sha256",
        "resolv_sha256",
        "cache_enabled",
        "monitoring_enabled",
        "proxy_argument_exposed",
        "proxy_log_enabled",
        "application_dns_only",
        "connection_level_ssrf_closed",
        "proxy_secondary_resolution_pinned",
    }
)
_OBSERVATION_KEYS = frozenset(
    {
        "status",
        "profile",
        "config_generation_sha256",
        "activation_id_sha256",
        "fresh_daemon_observed",
        "service_active_observed",
        "main_pid_observed",
        "cgroup_membership_observed",
        "environment_file_absent_observed",
        "direct_dns_answer_observed",
        "mount_namespace_private_observed",
        "resolv_conf_read_only_observed",
        "getaddrinfo_observed",
        "application_dns_only",
        "connection_level_ssrf_closed",
        "proxy_secondary_resolution_pinned",
    }
)
_CLEANUP_KEYS = frozenset(
    {
        "status",
        "profile",
        "unit_absent",
        "main_pid_absent",
        "cgroup_processes_absent",
        "runtime_root_absent",
    }
)


def safe_resolver_config_generation_sha256(value: object) -> str | None:
    """Validate and hash a static identity without performing host I/O."""

    if type(value) is not dict or set(value) != _CONFIG_GENERATION_KEYS:
        return None
    package_version = value.get("package_version")
    digests = tuple(
        value.get(key)
        for key in (
            "implementation_sha256",
            "binary_sha256",
            "config_sha256",
            "resolv_sha256",
        )
    )
    if (
        type(value.get("status")) is not str
        or value.get("status") != "ready"
        or type(value.get("profile")) is not str
        or value.get("profile") != RESOLVER_CONFIG_GENERATION_PROFILE
        or type(package_version) is not str
        or not package_version.strip()
        or len(package_version) > 256
        or any(
            type(digest) is not str or _SHA256_RE.fullmatch(digest) is None
            for digest in digests
        )
        or value.get("cache_enabled") is not False
        or value.get("monitoring_enabled") is not False
        or value.get("proxy_argument_exposed") is not False
        or value.get("proxy_log_enabled") is not False
        or value.get("application_dns_only") is not True
        or value.get("connection_level_ssrf_closed") is not False
        or value.get("proxy_secondary_resolution_pinned") is not False
    ):
        return None
    return _canonical_json_sha256(value)


def safe_resolver_receipt_sha256(value: object) -> str | None:
    """Compatibility name for the static configuration digest."""

    return safe_resolver_config_generation_sha256(value)


def validate_resolver_config_generation(value: object) -> dict[str, object]:
    """Validate one static identity against the currently installed generation."""

    expected = resolver_config_generation()
    if type(value) is not dict or set(value) != set(expected):
        raise ResolverBoundaryError("resolver config generation is invalid")
    if value != expected or safe_resolver_config_generation_sha256(value) is None:
        raise ResolverBoundaryError(
            "resolver config generation does not match this host"
        )
    return dict(value)


def validate_resolver_receipt(value: object) -> dict[str, object]:
    """Compatibility name for static generation validation."""

    return validate_resolver_config_generation(value)


def safe_resolver_observation_sha256(
    value: object,
    *,
    config_generation_sha256: str,
) -> str | None:
    """Validate and hash one fresh, value-free round observation."""

    activation_id_sha256 = (
        value.get("activation_id_sha256") if type(value) is dict else None
    )
    if (
        type(config_generation_sha256) is not str
        or _SHA256_RE.fullmatch(config_generation_sha256) is None
        or type(value) is not dict
        or set(value) != _OBSERVATION_KEYS
    ):
        return None
    if (
        type(value.get("status")) is not str
        or value.get("status") != "ready"
        or type(value.get("profile")) is not str
        or value.get("profile") != RESOLVER_OBSERVATION_PROFILE
        or type(value.get("config_generation_sha256")) is not str
        or value.get("config_generation_sha256") != config_generation_sha256
        or type(activation_id_sha256) is not str
        or _SHA256_RE.fullmatch(activation_id_sha256) is None
        or any(
            value.get(key) is not True
            for key in (
                "fresh_daemon_observed",
                "service_active_observed",
                "main_pid_observed",
                "cgroup_membership_observed",
                "environment_file_absent_observed",
                "direct_dns_answer_observed",
                "mount_namespace_private_observed",
                "resolv_conf_read_only_observed",
                "getaddrinfo_observed",
                "application_dns_only",
            )
        )
        or value.get("connection_level_ssrf_closed") is not False
        or value.get("proxy_secondary_resolution_pinned") is not False
    ):
        return None
    return _canonical_json_sha256(value)


def validate_resolver_observation(
    value: object,
    *,
    config_generation: object,
) -> dict[str, object]:
    """Validate a round observation and its exact static-generation link."""

    config_sha256 = safe_resolver_config_generation_sha256(config_generation)
    if config_sha256 is None or safe_resolver_observation_sha256(
        value,
        config_generation_sha256=config_sha256,
    ) is None:
        raise ResolverBoundaryError("resolver observation is invalid")
    return dict(value)  # type: ignore[arg-type]


def resolver_cleanup_receipt(*, ready: bool) -> dict[str, object]:
    """Return the canonical value-free cleanup shape."""

    return {
        "status": "ready" if ready else "failed",
        "profile": RESOLVER_CLEANUP_PROFILE,
        "unit_absent": ready,
        "main_pid_absent": ready,
        "cgroup_processes_absent": ready,
        "runtime_root_absent": ready,
    }


def safe_resolver_cleanup_receipt(value: object) -> dict[str, object] | None:
    """Detach only a complete absence proof; partial cleanup is never safe."""

    if type(value) is not dict or set(value) != _CLEANUP_KEYS:
        return None
    if (
        type(value.get("status")) is not str
        or value.get("status") != "ready"
        or type(value.get("profile")) is not str
        or value.get("profile") != RESOLVER_CLEANUP_PROFILE
        or any(
            value.get(key) is not True
            for key in (
                "unit_absent",
                "main_pid_absent",
                "cgroup_processes_absent",
                "runtime_root_absent",
            )
        )
    ):
        return None
    return dict(value)


def start_resolver_boundary(
    *,
    proxy_url: str,
    runtime_root: Path,
) -> ResolverBoundary:
    """Start and observe a fresh daemon without exposing proxy coordinates."""

    _require_loopback_http_proxy(proxy_url)
    runtime_root = _validate_runtime_root_target(runtime_root)
    owner_pid = os.getpid()
    unit = (
        f"webarchiver-site-ai-resolver-{owner_pid}-{secrets.token_hex(8)}.service"
    )
    environment_file = runtime_root / _ENVIRONMENT_FILE_NAME
    resolv_file = runtime_root / _RESOLV_FILE_NAME
    config_generation = resolver_config_generation()
    service_requested = False
    service: _ServiceIdentity | None = None
    runtime_lease: _RuntimeRootLease | None = None
    try:
        runtime_lease = _create_runtime_root(runtime_root)
        _write_environment_file(runtime_root, proxy_url)
        address = _allocate_loopback_address()
        _write_resolv_file(runtime_root, address)
        argv = _systemd_start_argv(
            unit=unit,
            address=address,
            environment_file=environment_file,
        )
        if any(proxy_url in value or "20171" in value for value in argv):
            raise ResolverBoundaryError(
                "resolver command exposed proxy coordinates"
            )
        if not _snapshot_is_absent(_service_snapshot(unit)):
            raise ResolverBoundaryError("resolver unit was not fresh")
        service_requested = True
        _run_host_command(argv, timeout=_START_TIMEOUT_SECONDS)
        service = _wait_service_active(unit, timeout=_START_TIMEOUT_SECONDS)
        _unlink_runtime_entry(runtime_root, _ENVIRONMENT_FILE_NAME)
        _require_runtime_entry_absent(runtime_root, _ENVIRONMENT_FILE_NAME)
        _prove_resolver_answers(address)
        owner_mount_namespace = _mount_namespace_identity()
        activation_id_sha256 = _activation_id_sha256(
            config_generation=config_generation,
            unit=unit,
            service=service,
            owner_mount_namespace=owner_mount_namespace,
        )
        return ResolverBoundary(
            unit=unit,
            address=address,
            runtime_root=runtime_root,
            resolv_file=resolv_file,
            environment_file=environment_file,
            config_generation=dict(config_generation),
            activation_id_sha256=activation_id_sha256,
            owner_pid=owner_pid,
            owner_mount_namespace=owner_mount_namespace,
            service=service,
            runtime_lease=runtime_lease,
        )
    except BaseException as primary:
        cleanup_receipt: dict[str, object]
        cleanup_failure: BaseException | None = None
        try:
            cleanup_receipt = _cleanup_boundary_state(
                unit=unit,
                runtime_root=runtime_root,
                runtime_lease=runtime_lease,
                expected_service=service,
                service_requested=service_requested,
            )
        except BaseException as exc:
            cleanup_failure = exc
            cleanup_receipt = getattr(
                exc,
                "resolver_cleanup_receipt",
                resolver_cleanup_receipt(ready=False),
            )
        _annotate_primary_cleanup(
            primary,
            receipt=cleanup_receipt,
            failure=cleanup_failure,
        )
        raise


def run_resolver_namespace_worker(
    boundary: ResolverBoundary,
    *,
    ready: Callable[[dict[str, object]], None],
    entry_failed: Callable[[BaseException], None] | None = None,
    namespace_entered: Callable[[], None] | None = None,
) -> NoReturn:
    """Enter the namespace in a direct fork child and always end that process.

    The wrapper deliberately uses ``os._exit`` on every path.  A partial
    ``unshare``/mount sequence therefore cannot be caught and followed by more
    work in the same interpreter.  The parent remains outside the namespace and
    retains all daemon/database/final-report cleanup responsibility.
    """

    if (
        not isinstance(boundary, ResolverBoundary)
        or os.getpid() == boundary.owner_pid
        or os.getppid() != boundary.owner_pid
    ):
        os._exit(RESOLVER_NAMESPACE_ENTRY_EXIT)
    try:
        with _resolver_mount_namespace(boundary) as observation:
            if namespace_entered is not None:
                namespace_entered()
            ready(observation)
    except BaseException as exc:
        if entry_failed is not None and not getattr(
            exc, "resolver_namespace_entered", False
        ):
            try:
                entry_failed(exc)
            except BaseException:
                pass
        os._exit(
            RESOLVER_NAMESPACE_BODY_EXIT
            if getattr(exc, "resolver_namespace_entered", False)
            else RESOLVER_NAMESPACE_ENTRY_EXIT
        )
    os._exit(0)


@contextmanager
def _resolver_mount_namespace(
    boundary: ResolverBoundary,
) -> Iterator[dict[str, object]]:
    """Enter, observe, and transactionally restore one mount namespace.

    The benchmark CLI is itself a one-shot process, but this restoration also
    makes unit and embedding behavior explicit.  Every failure after
    ``unshare`` first returns through the saved namespace descriptor and proves
    the original namespace inode before it is allowed to propagate.
    """

    if not isinstance(boundary, ResolverBoundary):
        raise ResolverBoundaryError("resolver boundary is invalid")
    original_fd = _open_mount_namespace()
    original_identity = _namespace_fd_identity(original_fd)
    entered = False
    restored = False
    try:
        try:
            observation = _enter_resolver_mount_namespace_transaction(
                boundary,
                original_identity=original_identity,
            )
            entered = True
        except BaseException as primary:
            current_identity: tuple[int, int] | None = None
            identity_failure: BaseException | None = None
            try:
                current_identity = _mount_namespace_identity()
            except BaseException as probe_failure:
                identity_failure = probe_failure
                _annotate_namespace_identity_probe(primary, probe_failure)
            namespace_entered = (
                getattr(primary, "resolver_namespace_entered", False) is True
                or identity_failure is not None
                or current_identity != original_identity
            )
            if namespace_entered:
                _annotate_namespace_entered(primary)
                try:
                    _restore_mount_namespace(original_fd, original_identity)
                    restored = True
                except BaseException as rollback_failure:
                    _annotate_namespace_rollback(primary, rollback_failure)
            else:
                restored = True
            raise
        try:
            yield observation
        except BaseException as primary:
            _annotate_namespace_entered(primary)
            try:
                _restore_mount_namespace(original_fd, original_identity)
                restored = True
            except BaseException as rollback_failure:
                _annotate_namespace_rollback(primary, rollback_failure)
            raise
        else:
            try:
                _restore_mount_namespace(original_fd, original_identity)
                restored = True
            except BaseException as restore_failure:
                _annotate_namespace_entered(restore_failure)
                try:
                    setattr(
                        restore_failure,
                        "resolver_namespace_restore_failed",
                        True,
                    )
                except BaseException:
                    pass
                raise
    finally:
        os.close(original_fd)
        if entered and not restored:
            # No caller may mistake an unproved restoration for a reusable
            # interpreter.  A primary exception remains the active exception;
            # its fixed annotation lets the one-shot entrypoint fail closed.
            active = __import__("sys").exception()
            if active is None:
                raise ResolverBoundaryError(
                    "resolver mount namespace restoration was not proved"
                )


def stop_resolver_boundary(boundary: ResolverBoundary) -> dict[str, object]:
    """Collect the unit and prove every process and runtime entry absent."""

    if not isinstance(boundary, ResolverBoundary):
        raise ResolverBoundaryError("resolver boundary is invalid")
    return _cleanup_boundary_state(
        unit=boundary.unit,
        runtime_root=boundary.runtime_root,
        runtime_lease=boundary.runtime_lease,
        expected_service=boundary.service,
        service_requested=True,
    )


def _enter_resolver_mount_namespace_transaction(
    boundary: ResolverBoundary,
    *,
    original_identity: tuple[int, int],
) -> dict[str, object]:
    """Perform the irreversible namespace sequence inside the disposable child."""

    if _UNIT_RE.fullmatch(boundary.unit) is None:
        raise ResolverBoundaryError("resolver unit identity is invalid")
    _require_private_regular_file(boundary.resolv_file)
    _require_service_identity(boundary.unit, boundary.service)
    try:
        os.unshare(os.CLONE_NEWNS)
    except OSError as exc:
        raise ResolverBoundaryError(
            "resolver mount namespace is unavailable"
        ) from exc
    try:
        _run_host_command(
            (os.fspath(_MOUNT), "--make-rprivate", "/"),
            timeout=5.0,
        )
        _run_host_command(
            (
                os.fspath(_MOUNT),
                "--bind",
                os.fspath(boundary.resolv_file),
                "/etc/resolv.conf",
            ),
            timeout=5.0,
        )
        _run_host_command(
            (
                os.fspath(_MOUNT),
                "-o",
                "remount,bind,ro,nosuid,nodev,noexec",
                "/etc/resolv.conf",
            ),
            timeout=5.0,
        )
        if (
            original_identity != boundary.owner_mount_namespace
            or _mount_namespace_identity() == original_identity
        ):
            raise ResolverBoundaryError("resolver mount namespace was not isolated")
        _prove_resolv_conf_read_only(boundary.address)
        _prove_getaddrinfo_uses_boundary()
        config_sha256 = safe_resolver_config_generation_sha256(
            boundary.config_generation
        )
        if config_sha256 is None:
            raise ResolverBoundaryError("resolver config generation is invalid")
        observation = {
            "status": "ready",
            "profile": RESOLVER_OBSERVATION_PROFILE,
            "config_generation_sha256": config_sha256,
            "activation_id_sha256": boundary.activation_id_sha256,
            "fresh_daemon_observed": True,
            "service_active_observed": True,
            "main_pid_observed": True,
            "cgroup_membership_observed": True,
            "environment_file_absent_observed": True,
            "direct_dns_answer_observed": True,
            "mount_namespace_private_observed": True,
            "resolv_conf_read_only_observed": True,
            "getaddrinfo_observed": True,
            "application_dns_only": True,
            "connection_level_ssrf_closed": False,
            "proxy_secondary_resolution_pinned": False,
        }
        return validate_resolver_observation(
            observation,
            config_generation=boundary.config_generation,
        )
    except BaseException as primary:
        _annotate_namespace_entered(primary)
        raise


def _cleanup_boundary_state(
    *,
    unit: str,
    runtime_root: Path,
    runtime_lease: _RuntimeRootLease | None,
    expected_service: _ServiceIdentity | None,
    service_requested: bool,
) -> dict[str, object]:
    """Attempt independent service and filesystem cleanup, then combine proof."""

    proof = {
        "unit_absent": not service_requested,
        "main_pid_absent": expected_service is None and not service_requested,
        "cgroup_processes_absent": expected_service is None and not service_requested,
        "runtime_root_absent": False,
    }
    failures: list[BaseException] = []
    try:
        service_proof = _stop_unit_and_prove_absent(
            unit,
            expected_service=expected_service,
            service_requested=service_requested,
        )
        proof.update(service_proof)
    except BaseException as exc:
        failures.append(exc)
        partial = getattr(exc, "resolver_service_cleanup_proof", None)
        if type(partial) is dict:
            for key in (
                "unit_absent",
                "main_pid_absent",
                "cgroup_processes_absent",
            ):
                if partial.get(key) is True:
                    proof[key] = True
    if runtime_lease is None:
        try:
            runtime_root.lstat()
        except FileNotFoundError:
            proof["runtime_root_absent"] = True
        except BaseException as exc:
            failures.append(exc)
        else:
            failures.append(
                ResolverBoundaryError(
                    "resolver runtime root ownership was not acquired"
                )
            )
    else:
        try:
            _cleanup_runtime_root(runtime_root, runtime_lease=runtime_lease)
            proof["runtime_root_absent"] = True
        except BaseException as exc:
            failures.append(exc)
    ready = not failures and all(value is True for value in proof.values())
    receipt = {
        "status": "ready" if ready else "failed",
        "profile": RESOLVER_CLEANUP_PROFILE,
        **proof,
    }
    if not ready:
        error = ResolverBoundaryError("resolver daemon cleanup failed")
        error.resolver_cleanup_receipt = receipt  # type: ignore[attr-defined]
        if failures:
            raise error from failures[0]
        raise error
    validated = safe_resolver_cleanup_receipt(receipt)
    if validated is None:
        raise ResolverBoundaryError("resolver cleanup proof is invalid")
    return validated


def _stop_unit_and_prove_absent(
    unit: str,
    *,
    expected_service: _ServiceIdentity | None,
    service_requested: bool,
) -> dict[str, bool]:
    if _UNIT_RE.fullmatch(unit) is None:
        raise ResolverBoundaryError("resolver unit identity is invalid")
    observed_service = expected_service
    identity_observed = expected_service is not None or not service_requested
    failures: list[BaseException] = []
    if service_requested:
        try:
            snapshot = _service_snapshot(unit)
            if observed_service is None and _snapshot_is_active(snapshot):
                observed_service = _identity_from_active_snapshot(snapshot)
                identity_observed = True
        except BaseException as exc:
            failures.append(exc)
        _run_host_command_allow_failure(
            (os.fspath(_SYSTEMCTL), "--system", "stop", unit),
            timeout=_STOP_TIMEOUT_SECONDS,
        )
        _run_host_command_allow_failure(
            (os.fspath(_SYSTEMCTL), "--system", "reset-failed", unit),
            timeout=_STOP_TIMEOUT_SECONDS,
        )
    try:
        _wait_unit_absent(unit, timeout=_STOP_TIMEOUT_SECONDS)
    except BaseException as first_absence_error:
        if service_requested:
            _run_host_command_allow_failure(
                (
                    os.fspath(_SYSTEMCTL),
                    "--system",
                    "kill",
                    "--kill-whom=all",
                    "--signal=SIGKILL",
                    unit,
                ),
                timeout=_STOP_TIMEOUT_SECONDS,
            )
            _run_host_command_allow_failure(
                (os.fspath(_SYSTEMCTL), "--system", "stop", unit),
                timeout=_STOP_TIMEOUT_SECONDS,
            )
            _run_host_command_allow_failure(
                (os.fspath(_SYSTEMCTL), "--system", "reset-failed", unit),
                timeout=_STOP_TIMEOUT_SECONDS,
            )
        try:
            _wait_unit_absent(unit, timeout=_STOP_TIMEOUT_SECONDS)
        except BaseException:
            failures.append(first_absence_error)
    unit_absent = False
    try:
        unit_absent = _snapshot_is_absent(_service_snapshot(unit))
    except BaseException as exc:
        failures.append(exc)
    main_pid_absent = identity_observed and observed_service is None
    cgroup_processes_absent = identity_observed and observed_service is None
    if observed_service is not None:
        try:
            main_pid_absent = not _same_process_is_alive(
                observed_service.main_pid,
                observed_service.main_pid_start_time,
            )
            if not main_pid_absent:
                raise ResolverBoundaryError("resolver MainPID remained alive")
        except BaseException as exc:
            failures.append(exc)
        try:
            cgroup_processes_absent = _control_group_is_empty(
                observed_service.control_group
            )
            if not cgroup_processes_absent:
                raise ResolverBoundaryError(
                    "resolver cgroup remained populated"
                )
        except BaseException as exc:
            failures.append(exc)
    proof = {
        "unit_absent": unit_absent,
        "main_pid_absent": main_pid_absent,
        "cgroup_processes_absent": cgroup_processes_absent,
    }
    if failures or not all(proof.values()):
        error = ResolverBoundaryError("resolver service absence proof failed")
        error.resolver_service_cleanup_proof = proof  # type: ignore[attr-defined]
        if failures:
            raise error from failures[0]
        raise error
    return proof


def _canonical_config_identity() -> str:
    lines = [
        RESOLVER_CONFIG_PROFILE,
        os.fspath(RESOLVER_BINARY),
        "service-type=exec",
        "user=dnss",
        "group=dnss",
        "environment-file=root-0600-deleted-after-active",
        *[f"systemd:{value}" for value in _STATIC_SYSTEMD_PROPERTIES],
        "dnss:-dns_listen_addr=random-127/8:53",
        "dnss:-enable_dns_to_https",
        "dnss:-enable_cache=false",
        f"dnss:-https_upstream={RESOLVER_DOH_UPSTREAM}",
        f"dnss:-fallback_upstream={RESOLVER_FALLBACK_UPSTREAM}",
        "monitoring=flag-absent",
        "proxy=environment-only",
    ]
    return "\n".join(lines)


def _canonical_resolv_identity() -> str:
    return "\n".join(
        (
            RESOLVER_RESOLV_PROFILE,
            "nameserver=random-127/8:53",
            "options=timeout:5 attempts:2",
            "mount_namespace=private-disposable-child",
            "mount=read-only-observed",
        )
    )


def _systemd_start_argv(
    *,
    unit: str,
    address: str,
    environment_file: Path,
) -> tuple[str, ...]:
    if _UNIT_RE.fullmatch(unit) is None:
        raise ResolverBoundaryError("resolver unit identity is invalid")
    properties = (f"EnvironmentFile={environment_file}", *_STATIC_SYSTEMD_PROPERTIES)
    argv = [
        os.fspath(_SYSTEMD_RUN),
        "--system",
        "--quiet",
        "--collect",
        "--no-ask-password",
        "--expand-environment=no",
        "--service-type=exec",
        "--description=Webarchiver fixed resolver",
        f"--unit={unit}",
        "--uid=dnss",
        "--gid=dnss",
    ]
    argv.extend(f"--property={value}" for value in properties)
    argv.extend(
        (
            "--",
            os.fspath(RESOLVER_BINARY),
            f"-dns_listen_addr={address}:53",
            "-enable_dns_to_https",
            "-enable_cache=false",
            f"-https_upstream={RESOLVER_DOH_UPSTREAM}",
            f"-fallback_upstream={RESOLVER_FALLBACK_UPSTREAM}",
        )
    )
    return tuple(argv)


def _validate_runtime_root_target(value: Path) -> Path:
    if not isinstance(value, Path) or not value.is_absolute() or value.is_symlink():
        raise ResolverBoundaryError("resolver runtime root is invalid")
    normalized = Path(os.path.abspath(os.fspath(value)))
    if normalized != value or normalized == Path("/") or normalized.parent == normalized:
        raise ResolverBoundaryError("resolver runtime root is invalid")
    return normalized


def _create_runtime_root(root: Path) -> _RuntimeRootLease:
    try:
        root.mkdir(mode=0o700, parents=False, exist_ok=False)
    except OSError as exc:
        raise ResolverBoundaryError("resolver runtime root is unavailable") from exc
    try:
        return _open_runtime_root_lease(root)
    except BaseException as primary:
        # The directory was created by this start, but no inode-bound lease was
        # acquired.  Never reopen and mutate an unbound pathname.  A subsequent
        # operator may remove the empty root after inspecting the failure.
        raise ResolverBoundaryError(
            "resolver runtime root lease is unavailable"
        ) from primary


def _write_environment_file(root: Path, proxy_url: str) -> Path:
    payload = (
        f"HTTPS_PROXY={proxy_url}\n"
        f"HTTP_PROXY={proxy_url}\n"
        "NO_PROXY=\n"
    ).encode("ascii")
    path = _write_private_runtime_file(root, _ENVIRONMENT_FILE_NAME, payload)
    metadata = path.lstat()
    if stat.S_IMODE(metadata.st_mode) != 0o600 or metadata.st_uid != 0:
        _unlink_runtime_entry(root, _ENVIRONMENT_FILE_NAME)
        raise ResolverBoundaryError("resolver EnvironmentFile is not root-only")
    return path


def _write_resolv_file(root: Path, address: str) -> Path:
    return _write_private_runtime_file(
        root,
        _RESOLV_FILE_NAME,
        f"nameserver {address}\noptions timeout:5 attempts:2\n".encode("ascii"),
    )


def _write_private_runtime_file(root: Path, name: str, payload: bytes) -> Path:
    if name not in _RUNTIME_ENTRY_NAMES or type(payload) is not bytes or not payload:
        raise ResolverBoundaryError("resolver runtime file is invalid")
    root_fd = _open_runtime_root(root)
    descriptor: int | None = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(name, flags, 0o600, dir_fd=root_fd)
        offset = 0
        while offset < len(payload):
            written = os.write(descriptor, payload[offset:])
            if written <= 0:
                raise ResolverBoundaryError("resolver runtime file write failed")
            offset += written
        os.fsync(descriptor)
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_nlink != 1
            or metadata.st_size != len(payload)
        ):
            raise ResolverBoundaryError("resolver runtime file is invalid")
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
            descriptor = None
        try:
            os.unlink(name, dir_fd=root_fd)
        except FileNotFoundError:
            pass
        raise
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(root_fd)
    return root / name


def _open_runtime_root(root: Path) -> int:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(root, flags)
    except OSError as exc:
        raise ResolverBoundaryError("resolver runtime root is unavailable") from exc
    metadata = os.fstat(descriptor)
    if not stat.S_ISDIR(metadata.st_mode):
        os.close(descriptor)
        raise ResolverBoundaryError("resolver runtime root is invalid")
    return descriptor


def _runtime_root_identity(metadata: os.stat_result) -> tuple[int, int, int, int]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_uid,
        stat.S_IMODE(metadata.st_mode),
    )


def _open_runtime_root_lease(root: Path) -> _RuntimeRootLease:
    """Bind the created root by descriptor and its parent directory entry."""

    parent_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    parent_flags |= getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        parent_fd = os.open(root.parent, parent_flags)
    except OSError as exc:
        raise ResolverBoundaryError("resolver runtime parent is unavailable") from exc
    try:
        root_fd = _open_runtime_root(root)
    except BaseException:
        os.close(parent_fd)
        raise
    try:
        descriptor_metadata = os.fstat(root_fd)
        entry_metadata = os.stat(
            root.name,
            dir_fd=parent_fd,
            follow_symlinks=False,
        )
        identity = _runtime_root_identity(descriptor_metadata)
        if (
            identity != _runtime_root_identity(entry_metadata)
            or identity[2] != os.geteuid()
            or identity[3] != 0o700
            or not stat.S_ISDIR(descriptor_metadata.st_mode)
        ):
            raise ResolverBoundaryError("resolver runtime root identity is invalid")
    except BaseException:
        os.close(root_fd)
        os.close(parent_fd)
        raise
    return _RuntimeRootLease(
        parent_fd=parent_fd,
        root_fd=root_fd,
        identity=identity,
    )


def _close_runtime_root_lease(lease: _RuntimeRootLease) -> None:
    failures: list[OSError] = []
    for descriptor in (lease.root_fd, lease.parent_fd):
        try:
            os.close(descriptor)
        except OSError as exc:
            if exc.errno != errno.EBADF:
                failures.append(exc)
    if failures:
        raise ResolverBoundaryError("resolver runtime lease close failed") from failures[0]


def _unlink_runtime_entry(root: Path, name: str) -> None:
    if name not in _RUNTIME_ENTRY_NAMES:
        raise ResolverBoundaryError("resolver runtime entry is invalid")
    root_fd = _open_runtime_root(root)
    try:
        try:
            os.unlink(name, dir_fd=root_fd)
        except FileNotFoundError:
            pass
        try:
            os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise ResolverBoundaryError("resolver runtime entry remained present")
    finally:
        os.close(root_fd)


def _require_runtime_entry_absent(root: Path, name: str) -> None:
    if name not in _RUNTIME_ENTRY_NAMES:
        raise ResolverBoundaryError("resolver runtime entry is invalid")
    root_fd = _open_runtime_root(root)
    try:
        try:
            os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise ResolverBoundaryError("resolver runtime entry remained present")
    finally:
        os.close(root_fd)


def _cleanup_runtime_root(
    root: Path,
    *,
    runtime_lease: _RuntimeRootLease | None = None,
) -> None:
    if runtime_lease is None:
        raise ResolverBoundaryError("resolver runtime root ownership is unavailable")
    lease = runtime_lease
    root_fd = lease.root_fd
    failures: list[BaseException] = []
    try:
        try:
            descriptor_metadata = os.fstat(root_fd)
            entry_metadata = os.stat(
                root.name,
                dir_fd=lease.parent_fd,
                follow_symlinks=False,
            )
        except BaseException as exc:
            failures.append(exc)
        else:
            if (
                _runtime_root_identity(descriptor_metadata) != lease.identity
                or _runtime_root_identity(entry_metadata) != lease.identity
            ):
                failures.append(
                    ResolverBoundaryError("resolver runtime root identity changed")
                )
        try:
            names = set(os.listdir(root_fd))
        except BaseException as exc:
            names = set()
            failures.append(exc)
        unexpected = names - _RUNTIME_ENTRY_NAMES
        if unexpected:
            failures.append(
                ResolverBoundaryError("resolver runtime root contains an unknown entry")
            )
        # Each known path is attempted independently.  dir_fd + unlink never
        # follows a replacement symlink.
        for name in sorted(_RUNTIME_ENTRY_NAMES):
            try:
                os.unlink(name, dir_fd=root_fd)
            except FileNotFoundError:
                pass
            except BaseException as exc:
                failures.append(exc)
            try:
                os.stat(name, dir_fd=root_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            except BaseException as exc:
                failures.append(exc)
            else:
                failures.append(
                    ResolverBoundaryError("resolver runtime entry remained present")
                )
        try:
            remaining = os.listdir(root_fd)
        except BaseException as exc:
            failures.append(exc)
        else:
            if remaining:
                failures.append(
                    ResolverBoundaryError("resolver runtime root remained nonempty")
                )
    finally:
        pass
    if not failures:
        try:
            os.rmdir(root.name, dir_fd=lease.parent_fd)
        except BaseException as exc:
            failures.append(exc)
    try:
        os.stat(root.name, dir_fd=lease.parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        absent = True
    except BaseException as exc:
        absent = False
        failures.append(exc)
    else:
        absent = False
    if not absent:
        failures.append(ResolverBoundaryError("resolver runtime root remained present"))
    try:
        link_count = os.fstat(root_fd).st_nlink
    except BaseException as exc:
        failures.append(exc)
    else:
        if link_count != 0:
            failures.append(
                ResolverBoundaryError("original resolver runtime root remained linked")
            )
    try:
        _close_runtime_root_lease(lease)
    except BaseException as exc:
        failures.append(exc)
    if failures:
        raise ResolverBoundaryError("resolver runtime root cleanup failed") from failures[0]


def _allocate_loopback_address() -> str:
    for _attempt in range(64):
        address = (
            f"127.{secrets.randbelow(253) + 1}."
            f"{secrets.randbelow(256)}.{secrets.randbelow(253) + 1}"
        )
        if address in {"127.0.0.1", "127.0.0.53", "127.0.0.54"}:
            continue
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            udp.bind((address, 53))
            tcp.bind((address, 53))
        except OSError:
            continue
        finally:
            udp.close()
            tcp.close()
        return address
    raise ResolverBoundaryError("no private loopback resolver address is available")


def _prove_resolver_answers(address: str) -> None:
    query = _dns_query("example.com")
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.settimeout(5.0)
    try:
        udp.sendto(query, (address, 53))
        answer, peer = udp.recvfrom(4096)
    except OSError as exc:
        raise ResolverBoundaryError("fresh resolver did not answer") from exc
    finally:
        udp.close()
    if (
        peer[0] != address
        or len(answer) < 12
        or answer[:2] != query[:2]
        or answer[2] & 0x80 == 0
        or answer[3] & 0x0F != 0
        or int.from_bytes(answer[6:8], "big") < 1
    ):
        raise ResolverBoundaryError("fresh resolver answer was invalid")


def _prove_resolv_conf_read_only(address: str) -> None:
    expected = f"nameserver {address}\noptions timeout:5 attempts:2\n".encode("ascii")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open("/etc/resolv.conf", flags)
    except OSError as exc:
        raise ResolverBoundaryError("private resolv.conf is unavailable") from exc
    try:
        observed = os.read(descriptor, len(expected) + 1)
        metadata = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    if observed != expected or not stat.S_ISREG(metadata.st_mode):
        raise ResolverBoundaryError("private resolv.conf identity is invalid")
    try:
        writable = os.open(
            "/etc/resolv.conf",
            os.O_WRONLY | getattr(os, "O_CLOEXEC", 0),
        )
    except OSError as exc:
        if exc.errno not in {errno.EROFS, errno.EACCES, errno.EPERM}:
            raise ResolverBoundaryError(
                "private resolv.conf read-only proof failed"
            ) from exc
    else:
        os.close(writable)
        raise ResolverBoundaryError("private resolv.conf remained writable")


def _prove_getaddrinfo_uses_boundary() -> None:
    try:
        answers = socket.getaddrinfo(
            "example.com",
            443,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
    except OSError as exc:
        raise ResolverBoundaryError("private resolver getaddrinfo probe failed") from exc
    if not answers:
        raise ResolverBoundaryError("private resolver getaddrinfo probe was empty")


def _dns_query(hostname: str) -> bytes:
    transaction = secrets.token_bytes(2)
    labels = b"".join(
        bytes((len(label),)) + label.encode("ascii")
        for label in hostname.rstrip(".").split(".")
    )
    return (
        transaction
        + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
        + labels
        + b"\x00\x00\x01\x00\x01"
    )


def _service_snapshot(unit: str) -> dict[str, str]:
    if _UNIT_RE.fullmatch(unit) is None:
        raise ResolverBoundaryError("resolver unit identity is invalid")
    argv = [os.fspath(_SYSTEMCTL), "--system", "show", "--no-pager"]
    argv.extend(f"--property={name}" for name in _SYSTEMD_SHOW_PROPERTIES)
    argv.append(unit)
    try:
        completed = subprocess.run(
            tuple(argv),
            env=_host_environment(),
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
            timeout=1.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ResolverBoundaryError("resolver service state is unavailable") from exc
    if len(completed.stdout.encode("utf-8", "replace")) > _MAX_SYSTEMCTL_OUTPUT_BYTES:
        raise ResolverBoundaryError("resolver service state is oversized")
    parsed: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        if "=" not in line:
            raise ResolverBoundaryError("resolver service state is malformed")
        name, value = line.split("=", 1)
        if name not in _SYSTEMD_SHOW_PROPERTIES or name in parsed:
            raise ResolverBoundaryError("resolver service state is malformed")
        parsed[name] = value
    if set(parsed) != set(_SYSTEMD_SHOW_PROPERTIES):
        raise ResolverBoundaryError("resolver service state is incomplete")
    # systemctl commonly returns nonzero for a collected unit while still
    # supplying the canonical LoadState=not-found snapshot.
    if completed.returncode != 0 and not _snapshot_is_absent(parsed):
        raise ResolverBoundaryError("resolver service state query failed")
    return parsed


def _snapshot_is_active(snapshot: dict[str, str]) -> bool:
    return (
        snapshot.get("LoadState") == "loaded"
        and snapshot.get("ActiveState") == "active"
        and snapshot.get("SubState") == "running"
    )


def _snapshot_is_absent(snapshot: dict[str, str]) -> bool:
    return (
        snapshot.get("LoadState") == "not-found"
        and snapshot.get("ActiveState") == "inactive"
        and snapshot.get("MainPID") == "0"
        and snapshot.get("ControlGroup") == ""
    )


def _identity_from_active_snapshot(snapshot: dict[str, str]) -> _ServiceIdentity:
    if not _snapshot_is_active(snapshot):
        raise ResolverBoundaryError("resolver service is not active")
    raw_pid = snapshot.get("MainPID", "")
    if not raw_pid.isascii() or not raw_pid.isdecimal():
        raise ResolverBoundaryError("resolver MainPID is invalid")
    main_pid = int(raw_pid)
    if main_pid <= 1:
        raise ResolverBoundaryError("resolver MainPID is invalid")
    control_group = snapshot.get("ControlGroup", "")
    _control_group_path(control_group)
    processes = _read_control_group_processes(control_group)
    if main_pid not in processes:
        raise ResolverBoundaryError("resolver MainPID is outside its cgroup")
    return _ServiceIdentity(
        main_pid=main_pid,
        main_pid_start_time=_process_start_time(main_pid),
        control_group=control_group,
    )


def _wait_service_active(unit: str, *, timeout: float) -> _ServiceIdentity:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return _identity_from_active_snapshot(_service_snapshot(unit))
        except ResolverBoundaryError:
            if time.monotonic() >= deadline:
                raise ResolverBoundaryError(
                    "resolver active service proof timed out"
                ) from None
            time.sleep(0.05)


def _require_service_identity(unit: str, expected: _ServiceIdentity) -> None:
    observed = _identity_from_active_snapshot(_service_snapshot(unit))
    if observed != expected:
        raise ResolverBoundaryError("resolver service identity changed")


def _wait_unit_absent(unit: str, *, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while True:
        if _snapshot_is_absent(_service_snapshot(unit)):
            return
        if time.monotonic() >= deadline:
            raise ResolverBoundaryError("resolver unit absence proof timed out")
        time.sleep(0.05)


def _control_group_path(value: str) -> Path:
    if (
        type(value) is not str
        or len(value) > 512
        or _CONTROL_GROUP_RE.fullmatch(value) is None
    ):
        raise ResolverBoundaryError("resolver control group is invalid")
    pure = PurePosixPath(value)
    if (
        not pure.is_absolute()
        or pure.as_posix() != value
        or ".." in pure.parts
        or pure == PurePosixPath("/")
    ):
        raise ResolverBoundaryError("resolver control group is invalid")
    path = _CGROUP_ROOT.joinpath(*pure.parts[1:])
    current = _CGROUP_ROOT
    for part in pure.parts[1:]:
        current = current / part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(metadata.st_mode):
            raise ResolverBoundaryError("resolver control group contains a symlink")
    return path


def _read_control_group_processes(value: str) -> tuple[int, ...]:
    path = _control_group_path(value)
    try:
        raw = (path / "cgroup.procs").read_text(encoding="ascii")
    except (OSError, UnicodeError) as exc:
        raise ResolverBoundaryError("resolver cgroup processes are unreadable") from exc
    processes: list[int] = []
    for item in raw.split():
        if not item.isascii() or not item.isdecimal() or int(item) <= 0:
            raise ResolverBoundaryError("resolver cgroup processes are malformed")
        processes.append(int(item))
    return tuple(processes)


def _control_group_is_empty(value: str) -> bool:
    path = _control_group_path(value)
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    processes = _read_control_group_processes(value)
    try:
        events = (path / "cgroup.events").read_text(encoding="ascii")
    except (OSError, UnicodeError) as exc:
        raise ResolverBoundaryError("resolver cgroup state is unreadable") from exc
    populated: str | None = None
    for line in events.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "populated":
            if populated is not None:
                raise ResolverBoundaryError("resolver cgroup state is malformed")
            populated = parts[1]
    if populated not in {"0", "1"}:
        raise ResolverBoundaryError("resolver cgroup state is malformed")
    return not processes and populated == "0"


def _process_start_time(pid: int) -> str:
    try:
        payload = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except FileNotFoundError as exc:
        raise _ProcessIdentityAbsent("resolver MainPID no longer exists") from exc
    except (OSError, UnicodeError) as exc:
        raise ResolverBoundaryError("resolver MainPID identity is unavailable") from exc
    closing = payload.rfind(")")
    fields = payload[closing + 2 :].split() if closing >= 0 else []
    if len(fields) <= 19 or not fields[19].isascii() or not fields[19].isdecimal():
        raise ResolverBoundaryError("resolver MainPID identity is malformed")
    return fields[19]


def _same_process_is_alive(pid: int, start_time: str) -> bool:
    try:
        return _process_start_time(pid) == start_time
    except _ProcessIdentityAbsent:
        return False


def _mount_namespace_identity() -> tuple[int, int]:
    try:
        metadata = os.stat("/proc/self/ns/mnt")
    except OSError as exc:
        raise ResolverBoundaryError("mount namespace identity is unavailable") from exc
    return metadata.st_dev, metadata.st_ino


def _open_mount_namespace() -> int:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open("/proc/self/ns/mnt", flags)
    except OSError as exc:
        raise ResolverBoundaryError(
            "original mount namespace is unavailable"
        ) from exc
    try:
        metadata = os.fstat(descriptor)
        if metadata.st_ino <= 0:
            raise ResolverBoundaryError(
                "original mount namespace identity is invalid"
            )
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _namespace_fd_identity(descriptor: int) -> tuple[int, int]:
    try:
        metadata = os.fstat(descriptor)
    except OSError as exc:
        raise ResolverBoundaryError(
            "original mount namespace identity is unavailable"
        ) from exc
    if metadata.st_ino <= 0:
        raise ResolverBoundaryError("original mount namespace identity is invalid")
    return metadata.st_dev, metadata.st_ino


def _restore_mount_namespace(
    descriptor: int,
    expected_identity: tuple[int, int],
) -> None:
    if _namespace_fd_identity(descriptor) != expected_identity:
        raise ResolverBoundaryError("original mount namespace descriptor changed")
    try:
        os.setns(descriptor, os.CLONE_NEWNS)
    except OSError as exc:
        raise ResolverBoundaryError(
            "original mount namespace could not be restored"
        ) from exc
    if _mount_namespace_identity() != expected_identity:
        raise ResolverBoundaryError(
            "original mount namespace restoration was not proved"
        )


def _annotate_namespace_rollback(
    primary: BaseException,
    rollback_failure: BaseException,
) -> None:
    try:
        setattr(primary, "resolver_namespace_entered", True)
        setattr(primary, "resolver_namespace_restore_failed", True)
        setattr(primary, "resolver_namespace_restore_failure", rollback_failure)
        primary.add_note("resolver mount namespace restoration also failed")
    except BaseException:
        pass


def _annotate_namespace_entered(primary: BaseException) -> None:
    try:
        setattr(primary, "resolver_namespace_entered", True)
    except BaseException:
        pass


def _annotate_namespace_identity_probe(
    primary: BaseException,
    probe_failure: BaseException,
) -> None:
    """Keep the entry failure primary while retaining a bounded diagnostic."""

    try:
        setattr(primary, "resolver_namespace_identity_probe_failed", True)
        setattr(primary, "resolver_namespace_identity_probe_failure", probe_failure)
        primary.add_note("resolver mount namespace identity probe also failed")
    except BaseException:
        pass


def _activation_id_sha256(
    *,
    config_generation: object,
    unit: str,
    service: _ServiceIdentity,
    owner_mount_namespace: tuple[int, int],
) -> str:
    config_sha256 = safe_resolver_config_generation_sha256(config_generation)
    if (
        config_sha256 is None
        or _UNIT_RE.fullmatch(unit) is None
        or not isinstance(service, _ServiceIdentity)
        or type(owner_mount_namespace) is not tuple
        or len(owner_mount_namespace) != 2
        or any(type(value) is not int or value < 0 for value in owner_mount_namespace)
    ):
        raise ResolverBoundaryError("resolver activation identity is invalid")
    identity = {
        "config_generation_sha256": config_sha256,
        "unit": unit,
        "main_pid": service.main_pid,
        "main_pid_start_time": service.main_pid_start_time,
        "control_group": service.control_group,
        "owner_mount_namespace": list(owner_mount_namespace),
    }
    return _canonical_json_sha256(identity)


def _require_private_regular_file(path: Path) -> None:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise ResolverBoundaryError("resolver configuration is unavailable") from exc
    if (
        not stat.S_ISREG(metadata.st_mode)
        or stat.S_IMODE(metadata.st_mode) != 0o600
        or metadata.st_uid != os.geteuid()
        or path.is_symlink()
    ):
        raise ResolverBoundaryError("resolver configuration is invalid")


def _run_host_command_allow_failure(argv: tuple[str, ...], *, timeout: float) -> int:
    try:
        completed = subprocess.run(
            argv,
            env=_host_environment(),
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return 126
    return completed.returncode


def _run_host_command(argv: tuple[str, ...], *, timeout: float) -> None:
    if _run_host_command_allow_failure(argv, timeout=timeout) != 0:
        raise ResolverBoundaryError("resolver host command failed")


def _host_environment() -> dict[str, str]:
    return {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PATH": "/usr/bin:/bin"}


def _installed_package_version() -> str:
    try:
        completed = subprocess.run(
            (os.fspath(_DPKG_QUERY), "-W", "-f=${Version}", "dnss"),
            env=_host_environment(),
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ResolverBoundaryError("resolver package identity is unavailable") from exc
    version = completed.stdout.strip()
    if (
        completed.returncode != 0
        or not version
        or len(version) > 256
        or any(character.isspace() for character in version)
    ):
        raise ResolverBoundaryError("resolver package identity is invalid")
    return version


def _require_loopback_http_proxy(value: str) -> None:
    if value != "http://127.0.0.1:20171":
        raise ResolverBoundaryError("resolver proxy is not the fixed loopback route")


def _stable_binary_sha256(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise ResolverBoundaryError("resolver binary is unavailable") from exc
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size <= 0
            or before.st_size > _MAX_BINARY_BYTES
        ):
            raise ResolverBoundaryError("resolver binary is invalid")
        digest = hashlib.sha256()
        remaining = before.st_size
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                raise ResolverBoundaryError("resolver binary read was incomplete")
            digest.update(chunk)
            remaining -= len(chunk)
        after = os.fstat(descriptor)
        if _stat_identity(before) != _stat_identity(after):
            raise ResolverBoundaryError("resolver binary changed while reading")
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def _stat_identity(value: os.stat_result) -> tuple[int, ...]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_size,
        value.st_mtime_ns,
    )


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical_json_sha256(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _annotate_primary_cleanup(
    primary: BaseException,
    *,
    receipt: dict[str, object],
    failure: BaseException | None,
) -> None:
    # Preserve the original exception object and traceback.  Attributes are
    # host-only control data; durable reports consume only the fixed receipt.
    try:
        setattr(primary, "resolver_cleanup_receipt", dict(receipt))
        setattr(primary, "resolver_cleanup_failed", failure is not None)
        if failure is not None:
            setattr(primary, "resolver_cleanup_failure", failure)
            primary.add_note("resolver cleanup also failed")
    except BaseException:
        # Annotation failure must never replace the already-active primary.
        pass


__all__ = [
    "RESOLVER_CLEANUP_PROFILE",
    "RESOLVER_CONFIG_GENERATION_PROFILE",
    "RESOLVER_NAMESPACE_BODY_EXIT",
    "RESOLVER_NAMESPACE_ENTRY_EXIT",
    "RESOLVER_OBSERVATION_PROFILE",
    "RESOLVER_PROFILE",
    "ResolverBoundary",
    "ResolverBoundaryError",
    "resolver_cleanup_receipt",
    "resolver_config_generation",
    "resolver_static_receipt",
    "run_resolver_namespace_worker",
    "safe_resolver_cleanup_receipt",
    "safe_resolver_config_generation_sha256",
    "safe_resolver_observation_sha256",
    "safe_resolver_receipt_sha256",
    "start_resolver_boundary",
    "stop_resolver_boundary",
    "validate_resolver_config_generation",
    "validate_resolver_observation",
    "validate_resolver_receipt",
]
