from __future__ import annotations

import json
import os
import select
import signal
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from webarchiver.site_ai.authoring_process_resources import (
    AuthoringProcessResourceError,
    AuthoringProcessResources,
    cleanup_deadline as _authoring_cleanup_deadline,
)


class _ChildProcessLease(Protocol):
    @property
    def pass_fds(self) -> tuple[int, ...]: ...

    def validate(self) -> None: ...


class AuthoringProcessHandoff(Protocol):
    """Structural capability for keeping a caller-owned lock in one child."""

    @property
    def package_id(self) -> int: ...

    def open(self) -> AbstractContextManager[_ChildProcessLease]: ...


class _AuthoringResourceFactory(Protocol):
    def __call__(
        self,
        delegated_root: str | Path,
        *,
        package_id: int,
    ) -> AuthoringProcessResources: ...


_AuthoringLifecycleObserver = Callable[[str, AuthoringProcessResources], None]


@dataclass(slots=True)
class _ManagedProcessTree:
    proc: subprocess.Popen[str]
    resources: AuthoringProcessResources | None = None
    owner_write_fd: int | None = None
    lifecycle_observer: _AuthoringLifecycleObserver | None = None
    cleaned: bool = False


# If kernel settlement cannot be proved during a failed launch, keeping this
# pipe open leaves a living guardian holding the duplicate package flock.  The
# durable package-bound cgroup identity independently blocks delete/recovery if
# the guardian has already died.  An operator restart is then the recovery
# boundary; silently closing these descriptors would violate fail-closed.
_UNCERTAIN_AUTHORING_OWNER_FDS: list[int] = []


CODEX_CONFIG_OVERRIDES_ENV = "WEBARCHIVER_CODEX_CONFIG_OVERRIDES_JSON"
_SITE_AI_CLI_DATABASE_ENV_NAMES = (
    "WEBARCHIVER_DATABASE_URL",
    "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL",
    "WEBARCHIVER_SITE_AI_BACKEND_CONTROL_DATABASE_URL",
)
_CODEX_REQUIRED_INSTRUCTIONS_PATH = str(Path.home() / ".codex" / "RTK.md")
_CODEX_REQUIRED_INSTRUCTIONS_READ_COMMANDS = frozenset(
    {"cat", "head", "nl", "tail", "wc"}
)
_CODEX_READONLY_SHELL_WRAPPERS = frozenset(
    {
        ("bash", "-c"),
        ("bash", "-lc"),
        ("sh", "-c"),
        ("sh", "-lc"),
        ("/bin/bash", "-c"),
        ("/bin/bash", "-lc"),
        ("/bin/sh", "-c"),
        ("/bin/sh", "-lc"),
        ("/usr/bin/bash", "-c"),
        ("/usr/bin/bash", "-lc"),
        ("/usr/bin/sh", "-c"),
        ("/usr/bin/sh", "-lc"),
    }
)
_TELEMETRY_COMMAND_NAMES = frozenset(
    {
        "awk",
        "bash",
        "cat",
        "cut",
        "find",
        "git",
        "head",
        "jq",
        "ls",
        "nl",
        "env",
        "export",
        "python",
        "python3",
        "pgrep",
        "printenv",
        "ps",
        "rg",
        "rtk",
        "sed",
        "sh",
        "sort",
        "tail",
        "top",
        "pstree",
        "set",
        "wc",
    }
)
_SIMULATED_TOOL_TEXT_MARKERS = (
    "to=functions.exec",
    "to=functions.apply_patch",
    "tools.apply_patch(",
    "tools.exec_command(",
    "tools.mcp__webarchiver__",
)
_CODEX_TOKEN_USAGE_KEYS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)

# The Codex process still receives the host environment so the local CLI keeps
# its normal authentication/provider behavior.  Shell commands get a much
# smaller view: only values needed to run ordinary draft commands remain
# visible.  This prevents accidental ``env``/``printenv`` disclosure without
# inventing a second provider configuration.
_CODEX_SHELL_VISIBLE_ENV_NAMES = frozenset(
    {
        "PATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "TERM",
        "COLORTERM",
        "NO_COLOR",
        "TMPDIR",
        "TMP",
        "TEMP",
    }
)

# Environment inherited by the Codex transport itself.  This is deliberately
# narrower than the shell-visible set above: the child gets only ordinary
# process bootstrap values plus documented Codex/TLS and proxy routing knobs.
# Provider-defined credential names are resolved from the selected provider by
# ``site_ai.agent_codex`` and passed through ``extra_env_names`` below.
_SITE_AI_CODEX_CORE_ENV_NAMES = frozenset(
    {
        "COLORTERM",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "NO_COLOR",
        "TERM",
        "TZ",
    }
)
_SITE_AI_CODEX_TRANSPORT_ENV_NAMES = frozenset(
    {
        "ALL_PROXY",
        "CODEX_CA_CERTIFICATE",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "all_proxy",
        "http_proxy",
        "https_proxy",
        "no_proxy",
    }
)

# Selected-provider environment references are credentials.  They must never
# reuse a name that Codex exposes to model shell commands, injects into local
# stdio MCP children, or consumes as process/transport configuration.  A
# collision would turn a provider secret into an ambient runtime value even
# though the ordinary provider-name allowlist is otherwise exact.
_SITE_AI_CODEX_MCP_IMPLICIT_ENV_NAMES = frozenset(
    {
        "HOME",
        "LOGNAME",
        "PATH",
        "SHELL",
        "USER",
        "LANG",
        "LC_ALL",
        "TERM",
        "TMPDIR",
        "TZ",
        "__CF_USER_TEXT_ENCODING",
    }
)
_SITE_AI_CODEX_CA_ENV_NAMES = frozenset(
    {
        "BUNDLE_SSL_CA_CERT",
        "CARGO_HTTP_CAINFO",
        "CODEX_CA_CERTIFICATE",
        "CODEX_CA_CERTIFICATES",
        "CURL_CA_BUNDLE",
        "GIT_SSL_CAINFO",
        "NODE_EXTRA_CA_CERTS",
        "NPM_CONFIG_CAFILE",
        "REQUESTS_CA_BUNDLE",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "npm_config_cafile",
    }
)
_SITE_AI_CODEX_PROVIDER_RESERVED_ENV_NAMES = frozenset(
    {
        "CODEX_HOME",
        "HOME",
        "PATH",
        *_CODEX_SHELL_VISIBLE_ENV_NAMES,
        *_SITE_AI_CODEX_CORE_ENV_NAMES,
        *_SITE_AI_CODEX_TRANSPORT_ENV_NAMES,
        *_SITE_AI_CODEX_MCP_IMPLICIT_ENV_NAMES,
        *_SITE_AI_CODEX_CA_ENV_NAMES,
    }
)
_SITE_AI_CODEX_PROVIDER_RESERVED_ENV_NAMES_CASEFOLDED = frozenset(
    name.casefold() for name in _SITE_AI_CODEX_PROVIDER_RESERVED_ENV_NAMES
)


class CliRuntimeConfigError(ValueError):
    pass


SANDBOX_PROVIDER_ENV = "WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER"
SANDBOX_PROVIDER_PROFILE = "webarchiver-outer-sandbox-provider-v1"
_SUPPORTED_SANDBOX_PROVIDERS = frozenset({"none"})
_KNOWN_SANDBOX_PROVIDERS = frozenset({"none", "container", "bubblewrap"})


def resolve_sandbox_provider(raw: str | None = None) -> str:
    """Validate ``WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER`` (fail-closed).

    v1 supports only ``none`` (§13.7: codex's own sandbox is the write boundary;
    the outer container/bubblewrap sandbox is deferred). A known-but-unimplemented
    provider raises rather than silently running unsandboxed; an unknown value also
    raises.
    """
    value = (
        raw if raw is not None else os.environ.get(SANDBOX_PROVIDER_ENV, "")
    ).strip().lower() or "none"
    if value in _SUPPORTED_SANDBOX_PROVIDERS:
        return value
    if value in _KNOWN_SANDBOX_PROVIDERS:
        raise CliRuntimeConfigError(
            f"{SANDBOX_PROVIDER_ENV}={value!r} is not enabled in v1 (design §13.7); use 'none'"
        )
    raise CliRuntimeConfigError(f"unknown {SANDBOX_PROVIDER_ENV}: {value!r}")


def build_sandbox_provider_status(raw: str | None = None) -> dict[str, object]:
    value = (
        raw if raw is not None else os.environ.get(SANDBOX_PROVIDER_ENV, "")
    ).strip().lower() or "none"
    try:
        resolved = resolve_sandbox_provider(value)
    except CliRuntimeConfigError as exc:
        return {
            "profile": SANDBOX_PROVIDER_PROFILE,
            "status": "unsupported",
            "provider": value,
            "outer_sandbox_enabled": False,
            "fail_closed": True,
            "supported_providers": sorted(_SUPPORTED_SANDBOX_PROVIDERS),
            "known_providers": sorted(_KNOWN_SANDBOX_PROVIDERS),
            "limitations": ["unsupported_outer_sandbox_provider_fail_closed"],
            "error_kind": type(exc).__name__,
            "message": str(exc),
        }
    return {
        "profile": SANDBOX_PROVIDER_PROFILE,
        "status": "configured",
        "provider": resolved,
        "outer_sandbox_enabled": False,
        "fail_closed": True,
        "runtime_boundary": "local_process_cli",
        "supported_providers": sorted(_SUPPORTED_SANDBOX_PROVIDERS),
        "known_providers": sorted(_KNOWN_SANDBOX_PROVIDERS),
        "limitations": [
            "outer_sandbox_provider_none_only",
            "no_os_container_sandbox",
            "no_global_network_egress_policy",
        ],
    }


def wrap_with_sandbox(argv: list[str], *, provider: str | None = None) -> list[str]:
    """Outer-sandbox seam. Validates the provider; v1 ('none') returns argv unchanged."""
    resolve_sandbox_provider(provider)
    return argv


def codex_config_overrides(raw: str | None = None) -> list[str]:
    text = (
        raw if raw is not None else os.environ.get(CODEX_CONFIG_OVERRIDES_ENV, "")
    ).strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CliRuntimeConfigError(
            f"{CODEX_CONFIG_OVERRIDES_ENV} must be valid JSON"
        ) from exc
    if isinstance(payload, Mapping):
        return [
            f"{key}={_codex_config_value(value)}"
            for key, value in sorted(payload.items())
        ]
    if isinstance(payload, list):
        values: list[str] = []
        for item in payload:
            if not isinstance(item, str) or "=" not in item or not item.strip():
                raise CliRuntimeConfigError(
                    f"{CODEX_CONFIG_OVERRIDES_ENV} list items must be key=value strings"
                )
            values.append(item.strip())
        return values
    raise CliRuntimeConfigError(
        f"{CODEX_CONFIG_OVERRIDES_ENV} must be a JSON object or string list"
    )


def append_codex_config_flags(
    argv: list[str], overrides: list[str] | None = None
) -> list[str]:
    for item in overrides if overrides is not None else codex_config_overrides():
        argv += ["-c", item]
    return argv


def run_process_tree(
    argv: list[str],
    *,
    input: str,
    timeout: float | None,
    env: Mapping[str, str],
    cwd: str | None = None,
    stdout_line_observer: Callable[[str], None] | None = None,
    authoring_handoff: AuthoringProcessHandoff | None = None,
    authoring_cgroup_root: str | Path | None = None,
    authoring_lifecycle_observer: _AuthoringLifecycleObserver | None = None,
    _authoring_resource_factory: _AuthoringResourceFactory = (
        AuthoringProcessResources.create
    ),
) -> subprocess.CompletedProcess[str]:
    if (authoring_handoff is None) != (authoring_cgroup_root is None):
        raise CliRuntimeConfigError(
            "authoring handoff and host-only cgroup root must be supplied together"
        )
    if authoring_lifecycle_observer is not None and authoring_handoff is None:
        raise CliRuntimeConfigError(
            "authoring lifecycle observation requires an authoring handoff"
        )
    argv = wrap_with_sandbox(
        argv
    )  # honor + fail-closed validate the outer-sandbox config
    managed = _spawn_process_tree(
        argv,
        authoring_handoff=authoring_handoff,
        authoring_cgroup_root=authoring_cgroup_root,
        env=dict(env),
        cwd=cwd,
        authoring_resource_factory=_authoring_resource_factory,
        authoring_lifecycle_observer=authoring_lifecycle_observer,
    )
    proc = managed.proc
    try:
        if stdout_line_observer is not None or managed.resources is not None:
            return _communicate_with_stdout_observer(
                managed,
                argv=argv,
                input=input,
                timeout=timeout,
                observer=stdout_line_observer,
            )
        try:
            stdout, stderr = proc.communicate(input=input, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_process_group(proc.pid, signal.SIGTERM)
            try:
                stdout, stderr = proc.communicate(timeout=2.0)
            except subprocess.TimeoutExpired:
                _kill_process_group(proc.pid, signal.SIGKILL)
                stdout, stderr = proc.communicate()
            raise subprocess.TimeoutExpired(
                argv,
                timeout,
                output=stdout,
                stderr=stderr,
            ) from exc
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)
    finally:
        _terminate_and_reap_process_tree(managed)


def _spawn_process_tree(
    argv: list[str],
    *,
    authoring_handoff: AuthoringProcessHandoff | None,
    authoring_cgroup_root: str | Path | None,
    env: Mapping[str, str],
    cwd: str | None,
    authoring_resource_factory: _AuthoringResourceFactory,
    authoring_lifecycle_observer: _AuthoringLifecycleObserver | None,
) -> _ManagedProcessTree:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "env": dict(env),
        "cwd": cwd,
        "start_new_session": True,
        "close_fds": True,
    }
    if authoring_handoff is None:
        return _ManagedProcessTree(subprocess.Popen(argv, **kwargs))

    if authoring_cgroup_root is None:
        raise CliRuntimeConfigError("host-only authoring cgroup root is required")
    resources = authoring_resource_factory(
        authoring_cgroup_root,
        package_id=authoring_handoff.package_id,
    )
    guard_read: int | None = None
    guard_write: int | None = None
    model_read: int | None = None
    model_write: int | None = None
    owner_read: int | None = None
    owner_write: int | None = None
    status_read: int | None = None
    status_write: int | None = None
    proc: subprocess.Popen[str] | None = None
    try:
        _emit_authoring_lifecycle(
            authoring_lifecycle_observer,
            "resources_created",
            resources,
        )
        guard_read, guard_write = os.pipe2(os.O_CLOEXEC)
        model_read, model_write = os.pipe2(os.O_CLOEXEC)
        owner_read, owner_write = os.pipe2(os.O_CLOEXEC)
        status_read, status_write = os.pipe2(os.O_CLOEXEC)
        with authoring_handoff.open() as child_lease:
            child_lease.validate()
            lock_fds = tuple(child_lease.pass_fds)
            if len(lock_fds) != 1 or lock_fds[0] <= 2:
                raise CliRuntimeConfigError(
                    "authoring process handoff must contain exactly one descriptor"
                )
            proc = subprocess.Popen(
                authoring_lock_guard_argv(
                    argv,
                    lock_fd=lock_fds[0],
                    guard_gate_fd=guard_read,
                    model_gate_fd=model_read,
                    owner_fd=owner_read,
                    status_fd=status_write,
                    cgroup_root=resources.delegated_root,
                    cgroup_invocation=resources.invocation_id,
                    cgroup_worker=resources.worker_id,
                ),
                **kwargs,
                # Only the guardian receives these host capabilities.  The
                # gated model closes them all before exec.
                pass_fds=(
                    *lock_fds,
                    guard_read,
                    model_read,
                    owner_read,
                    status_write,
                ),
            )
        for descriptor_name in (
            "guard_read",
            "model_read",
            "owner_read",
            "status_write",
        ):
            descriptor = locals()[descriptor_name]
            if descriptor is not None:
                os.close(descriptor)
            if descriptor_name == "guard_read":
                guard_read = None
            elif descriptor_name == "model_read":
                model_read = None
            elif descriptor_name == "owner_read":
                owner_read = None
            else:
                status_write = None
        resources.attach(proc.pid)
        _release_authoring_gate(guard_write, label="guardian")
        os.close(guard_write)
        guard_write = None
        model_pid = _read_guardian_model_pid(
            status_read,
            guardian=proc,
            deadline=_authoring_cleanup_deadline(),
        )
        os.close(status_read)
        status_read = None
        resources.attach_model(model_pid)
        _release_authoring_gate(model_write, label="model")
        os.close(model_write)
        model_write = None
        return _ManagedProcessTree(
            proc,
            resources,
            owner_write_fd=owner_write,
            lifecycle_observer=authoring_lifecycle_observer,
        )
    except BaseException as primary:
        for descriptor in (
            guard_read,
            guard_write,
            model_read,
            model_write,
            owner_read,
            status_read,
            status_write,
        ):
            if descriptor is not None:
                with suppress(OSError):
                    os.close(descriptor)
        cleanup: BaseException | None = None
        try:
            # Even a partially launched model is settled through its sibling
            # leaf before the lock-holding guardian may be reaped.  Aggregate
            # cgroup.kill is deliberately last because it also kills guardian.
            resources.settle_model(deadline=_authoring_cleanup_deadline())
            _emit_authoring_lifecycle(
                authoring_lifecycle_observer,
                "model_empty",
                resources,
            )
            if proc is not None:
                _reap_guardian_after_settlement(proc)
            _emit_authoring_lifecycle(
                authoring_lifecycle_observer,
                "guardian_reaped_lock_released",
                resources,
            )
            resources.settle(deadline=_authoring_cleanup_deadline())
            _emit_authoring_lifecycle(
                authoring_lifecycle_observer,
                "aggregate_cleanup",
                resources,
            )
        except BaseException as exc:
            cleanup = exc
        if cleanup is None and owner_write is not None:
            with suppress(OSError):
                os.close(owner_write)
        elif owner_write is not None:
            _UNCERTAIN_AUTHORING_OWNER_FDS.append(owner_write)
        if cleanup is not None:
            raise ExceptionGroup(
                "authoring launch and cgroup cleanup both failed",
                [primary, cleanup],
            )
        raise


def _release_authoring_gate(descriptor: int, *, label: str) -> None:
    try:
        written = os.write(descriptor, b"G")
    except OSError as exc:
        raise AuthoringProcessResourceError(
            f"authoring {label} launch gate failed"
        ) from exc
    if written != 1:
        raise AuthoringProcessResourceError(
            f"authoring {label} launch gate short write"
        )


def _read_guardian_model_pid(
    descriptor: int,
    *,
    guardian: subprocess.Popen[str],
    deadline: float,
) -> int:
    payload = bytearray()
    while b"\n" not in payload:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AuthoringProcessResourceError(
                "authoring guardian model readiness timed out"
            )
        try:
            readable, _, _ = select.select((descriptor,), (), (), remaining)
        except InterruptedError:
            continue
        if not readable:
            continue
        chunk = os.read(descriptor, 64 - len(payload))
        if not chunk:
            raise AuthoringProcessResourceError(
                "authoring guardian ended before model readiness"
            )
        payload.extend(chunk)
        if len(payload) >= 64 and b"\n" not in payload:
            raise AuthoringProcessResourceError(
                "authoring guardian model readiness is malformed"
            )
    line, remainder = bytes(payload).split(b"\n", 1)
    if (
        remainder
        or not line
        or any(byte < ord("0") or byte > ord("9") for byte in line)
        or line.startswith(b"0")
    ):
        raise AuthoringProcessResourceError(
            "authoring guardian model readiness is malformed"
        )
    pid = int(line)
    if pid <= 0 or guardian.poll() is not None:
        raise AuthoringProcessResourceError(
            "authoring guardian model readiness is stale"
        )
    return pid


def authoring_lock_guard_argv(
    argv: list[str],
    *,
    lock_fd: int,
    guard_gate_fd: int,
    model_gate_fd: int,
    owner_fd: int,
    status_fd: int,
    cgroup_root: str | Path,
    cgroup_invocation: str,
    cgroup_worker: str,
) -> list[str]:
    """Wrap one command so only its host-side guardian inherits ``lock_fd``."""

    if (
        isinstance(lock_fd, bool)
        or not isinstance(lock_fd, int)
        or lock_fd <= 2
        or any(
            isinstance(fd, bool) or not isinstance(fd, int) or fd <= 2
            for fd in (guard_gate_fd, model_gate_fd, owner_fd, status_fd)
        )
        or len({lock_fd, guard_gate_fd, model_gate_fd, owner_fd, status_fd}) != 5
        or not argv
        or any(not isinstance(item, str) or not item or "\x00" in item for item in argv)
    ):
        raise CliRuntimeConfigError("authoring lock guard arguments are invalid")
    guard = Path(__file__).with_name("authoring_lock_guard.py").resolve(strict=True)
    if guard.is_symlink() or not guard.is_file():
        raise CliRuntimeConfigError("authoring lock guard is unavailable")
    return [
        sys.executable,
        "-B",
        os.fspath(guard),
        "--lock-fd",
        str(lock_fd),
        "--guard-gate-fd",
        str(guard_gate_fd),
        "--model-gate-fd",
        str(model_gate_fd),
        "--owner-fd",
        str(owner_fd),
        "--status-fd",
        str(status_fd),
        "--cgroup-root",
        os.fspath(cgroup_root),
        "--cgroup-invocation",
        str(cgroup_invocation),
        "--cgroup-worker",
        str(cgroup_worker),
        "--",
        *argv,
    ]


def _communicate_with_stdout_observer(
    managed: _ManagedProcessTree,
    *,
    argv: list[str],
    input: str,
    timeout: float | None,
    observer: Callable[[str], None] | None,
) -> subprocess.CompletedProcess[str]:
    """Drain a JSONL process while allowing a bounded host watchdog.

    The ordinary ``communicate`` path remains unchanged. This path is used only
    when the caller needs to stop a still-running process from incremental
    stdout evidence (for example, a tool/token budget). Observer exceptions are
    re-raised after the complete process group is terminated; captured output is
    attached for category-only telemetry and is never printed here.
    """

    proc = managed.proc
    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    observer_errors: list[BaseException] = []

    def drain_stdout() -> None:
        stream = proc.stdout
        if stream is None:
            return
        try:
            for line in stream:
                stdout_chunks.append(line)
                if observer is None or observer_errors:
                    continue
                try:
                    observer(line)
                except BaseException as exc:  # propagated on the owner thread
                    observer_errors.append(exc)
        finally:
            stream.close()

    def drain_stderr() -> None:
        stream = proc.stderr
        if stream is None:
            return
        try:
            for chunk in stream:
                stderr_chunks.append(chunk)
        finally:
            stream.close()

    stdout_thread = threading.Thread(target=drain_stdout, daemon=True)
    stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
    stdout_thread.start()
    stderr_thread.start()
    try:
        if proc.stdin is not None:
            with suppress(BrokenPipeError):
                proc.stdin.write(input)
                proc.stdin.close()
        deadline = time.monotonic() + timeout if timeout is not None else None
        timed_out = False
        while proc.poll() is None and not observer_errors:
            if observer is not None:
                try:
                    _poll_stdout_observer(observer)
                except BaseException as exc:
                    observer_errors.append(exc)
                    break
            remaining = deadline - time.monotonic() if deadline is not None else None
            if remaining is not None and remaining <= 0:
                timed_out = True
                break
            try:
                proc.wait(timeout=min(0.1, remaining) if remaining is not None else 0.1)
            except subprocess.TimeoutExpired:
                continue
        # Settle the kernel membership boundary before joining pipe readers or
        # constructing output.  A setsid/double-fork descendant may otherwise
        # retain stdout/stderr indefinitely after the direct child exits.
        if managed.resources is not None or timed_out or observer_errors:
            _terminate_and_reap_process_tree(managed)
        stdout_thread.join(timeout=2.0)
        stderr_thread.join(timeout=2.0)
        if stdout_thread.is_alive() or stderr_thread.is_alive():
            raise AuthoringProcessResourceError(
                "authoring output pipes remained open after settlement"
            )
        if timed_out:
            raise subprocess.TimeoutExpired(
                argv,
                timeout,
                output="".join(stdout_chunks),
                stderr="".join(stderr_chunks),
            )
        if observer_errors:
            error = observer_errors[0]
            setattr(error, "output", "".join(stdout_chunks))
            setattr(error, "stderr", "".join(stderr_chunks))
            raise error
        return subprocess.CompletedProcess(
            argv,
            int(proc.returncode or 0),
            "".join(stdout_chunks),
            "".join(stderr_chunks),
        )
    finally:
        _terminate_and_reap_process_tree(managed)
        stdout_thread.join(timeout=2.0)
        stderr_thread.join(timeout=2.0)


def _poll_stdout_observer(observer: Callable[[str], None]) -> None:
    """Let stateful observers enforce time-based bounds between output lines."""

    poll = getattr(observer, "poll", None)
    if not callable(poll):
        poll = getattr(getattr(observer, "__self__", None), "poll", None)
    if callable(poll):
        poll()


# -- Claude Code CLI transport (peer of codex; see site_ai/agent_claude.py) ---------


def claude_permission_mode(sandbox: str) -> str:
    """Resolve the only currently safe production Claude permission mode.

    ``plan`` is a provider/tool policy, not an OS filesystem sandbox. Claude's
    ``acceptEdits`` does not confine writes to ``cwd``; post-run inspection cannot
    repair an outside write. Consequently write mode remains unavailable until an
    outer boundary is implemented and canary-verified.
    """
    if sandbox == "read-only":
        return "plan"
    if sandbox == "workspace-write":
        raise CliRuntimeConfigError(
            "Claude workspace-write requires a verified OS-level cwd write boundary"
        )
    raise CliRuntimeConfigError(
        "Claude sandbox must be exactly 'read-only' or 'workspace-write'"
    )


def resolve_claude_binary(raw: str | None = None) -> str:
    """Resolve the Claude Code CLI binary for site-AI agent turns.

    Defaults to ``claude``. Operators can point at a wrapper such as ``claude1``
    (the ``claudeok`` alias target) via ``WEBARCHIVER_CLAUDE_BIN`` so subprocess
    launches honor the same binary path without relying on shell aliases.
    """
    value = (
        raw if raw is not None else os.environ.get("WEBARCHIVER_CLAUDE_BIN", "")
    ).strip()
    return value or "claude"


def build_claude_argv(
    *,
    permission_mode: str,
    json_schema: str,
    add_dirs: list[str] | None = None,
    model: str | None = None,
    effort: str | None = None,
    resume_session: str | None = None,
    mcp_config_path: str | None = None,
    allowed_tools: list[str] | None = None,
    binary: str | None = None,
) -> list[str]:
    """``claude -p`` argv with structured output; prompt is fed on stdin.

    ``--json-schema`` must be the schema JSON text. Passing a filesystem path
    fails with ``Unrecognized token '/'``.
    """
    schema = str(json_schema).strip()
    if not schema:
        raise CliRuntimeConfigError(
            "claude --json-schema requires a non-empty schema document"
        )
    if schema.startswith("/") or schema.startswith("@"):
        # Paths look like absolute files or @file shorthands; Claude parses the
        # value as JSON and rejects them. Force callers to pass content.
        raise CliRuntimeConfigError(
            "claude --json-schema must be inline JSON, not a filesystem path"
        )
    argv = [
        resolve_claude_binary(binary),
        "-p",
        "--output-format",
        "json",
        "--json-schema",
        schema,
        "--permission-mode",
        permission_mode,
    ]
    for directory in add_dirs or []:
        argv += ["--add-dir", directory]
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    if mcp_config_path:
        argv += ["--mcp-config", mcp_config_path, "--strict-mcp-config"]
    for tool in allowed_tools or []:
        argv += ["--allowedTools", tool]
    if resume_session:
        argv += ["--resume", resume_session]
    return argv


def codex_mcp_config_flags(
    name: str,
    *,
    command: str,
    args: list[str],
    env_vars: list[str] | tuple[str, ...] | None = None,
    default_tools_approval_mode: str | None = None,
    required: bool = False,
) -> list[str]:
    """Register a stdio MCP server without putting environment values in argv."""
    flags = [
        "-c",
        f"mcp_servers.{name}.command={_codex_config_value(command)}",
        "-c",
        f"mcp_servers.{name}.args={_codex_config_value(list(args))}",
    ]
    if env_vars:
        names = sorted({str(item).strip() for item in env_vars if str(item).strip()})
        flags += ["-c", f"mcp_servers.{name}.env_vars={_codex_config_value(names)}"]
    if default_tools_approval_mode:
        flags += [
            "-c",
            f"mcp_servers.{name}.default_tools_approval_mode="
            f"{_codex_config_value(default_tools_approval_mode)}",
        ]
    if required:
        flags += ["-c", f"mcp_servers.{name}.required=true"]
    return flags


def codex_shell_environment_exclusions(
    env: Mapping[str, str] | None = None,
    *,
    extra: Mapping[str, object] | list[str] | tuple[str, ...] | set[str] = (),
) -> tuple[str, ...]:
    """Return environment names hidden from Codex shell commands.

    Values are never placed in Codex argv.  The process itself keeps the
    supplied environment for CLI/provider compatibility; this list is applied
    through ``shell_environment_policy.exclude`` so MCP configuration and
    local Codex authentication continue to work while shell enumeration sees
    only a minimal, non-secret set.
    """

    source = env if env is not None else os.environ
    names = {
        str(name).strip()
        for name in source
        if str(name).strip() and str(name).strip() not in _CODEX_SHELL_VISIBLE_ENV_NAMES
    }
    if isinstance(extra, Mapping):
        names.update(str(name).strip() for name in extra if str(name).strip())
    else:
        names.update(str(name).strip() for name in extra if str(name).strip())
    return tuple(sorted(names))


def _normalized_token_usage(value: object) -> dict[str, int] | None:
    if not isinstance(value, Mapping):
        return None
    usage = {
        key: count
        for key in _CODEX_TOKEN_USAGE_KEYS
        if isinstance((count := value.get(key)), int)
        and not isinstance(count, bool)
        and count >= 0
    }
    return usage or None


def _cumulative_token_usage(event: Mapping[str, object]) -> dict[str, int] | None:
    if event.get("type") != "event_msg":
        return None
    payload = event.get("payload")
    if not isinstance(payload, Mapping) or payload.get("type") != "token_count":
        return None
    info = payload.get("info")
    return _normalized_token_usage(
        info.get("total_token_usage") if isinstance(info, Mapping) else None
    )


def _token_usage_with_total(usage: Mapping[str, int]) -> dict[str, int]:
    return {
        **{
            key: int(usage[key])
            for key in sorted(usage)
            if key in _CODEX_TOKEN_USAGE_KEYS
        },
        "total_tokens": int(
            usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
        ),
    }


def codex_session_token_usage(
    session_id: str | None,
    *,
    codex_home: str | Path | None = None,
) -> dict[str, int] | None:
    """Read only the last cumulative token counter for one opaque Codex session."""
    raw_session_id = str(session_id or "").strip().casefold()
    try:
        normalized_session_id = str(UUID(raw_session_id))
    except (ValueError, AttributeError):
        return None
    if raw_session_id != normalized_session_id:
        return None
    home = Path(
        codex_home
        if codex_home is not None
        else os.environ.get("CODEX_HOME") or Path.home() / ".codex"
    ).expanduser()
    sessions_root = (home / "sessions").resolve(strict=False)
    if not sessions_root.is_dir():
        return None
    candidates: list[Path] = []
    for candidate in sessions_root.rglob(f"*-{normalized_session_id}.jsonl"):
        if candidate.is_symlink():
            continue
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(sessions_root)
        except (OSError, ValueError):
            continue
        if resolved.is_file():
            candidates.append(resolved)
            if len(candidates) > 1:
                return None
    if len(candidates) != 1:
        return None
    latest: dict[str, int] | None = None
    try:
        with candidates[0].open(encoding="utf-8") as stream:
            for line in stream:
                # Avoid parsing prompt/output records; only token counter lines
                # are materialized as JSON in the host process.
                if '"token_count"' not in line or '"total_token_usage"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, Mapping):
                    parsed = _cumulative_token_usage(event)
                    if parsed is not None:
                        latest = parsed
    except (OSError, UnicodeError):
        return None
    return _token_usage_with_total(latest) if latest is not None else None


def _codex_item_type_is_tool(item_type: str) -> bool:
    """Match every Codex JSONL item that represents a completed tool call."""

    return "tool" in item_type or item_type in {
        "command_execution",
        "file_change",
        "web_search",
    }


def parse_codex_jsonl_telemetry(
    stdout: str,
    *,
    reference_root: str | Path | None = None,
) -> dict[str, object]:
    """Summarize Codex JSONL without retaining prompts, arguments, or outputs.

    ``codex exec --json`` exposes completed output *items*, but not the underlying
    API response boundaries.  Consequently the exact agent-message item count
    below must not be interpreted as a model-response or continuation count.
    """
    event_types: Counter[str] = Counter()
    completed_item_types: Counter[str] = Counter()
    completed_error_categories: Counter[str] = Counter()
    tool_names: Counter[str] = Counter()
    tool_error_names: Counter[str] = Counter()
    command_shape_counts: Counter[str] = Counter()
    command_error_kind_counts: Counter[str] = Counter()
    failure_event_kind_counts: Counter[str] = Counter()
    boundary_reasons: Counter[str] = Counter()
    usage: Counter[str] = Counter()
    cumulative_usage: dict[str, int] | None = None
    simulated_tool_call_message_count = 0
    event_count = 0
    completed_item_ids: set[str] = set()
    for line in (stdout or "").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event_count += 1
        event_type = str(event.get("type") or "unknown")
        event_types[event_type] += 1
        if event_type in {"error", "turn.failed"}:
            failure_event_kind_counts[_failure_text_category(event)] += 1
        raw_usage = event.get("usage")
        if isinstance(raw_usage, Mapping):
            for key in (
                "input_tokens",
                "cached_input_tokens",
                "output_tokens",
                "reasoning_output_tokens",
            ):
                value = raw_usage.get(key)
                if (
                    isinstance(value, int)
                    and not isinstance(value, bool)
                    and value >= 0
                ):
                    usage[key] += value
        parsed_total_usage = _cumulative_token_usage(event)
        if parsed_total_usage is not None:
            # token_count totals are cumulative. The last valid event is
            # authoritative for this CLI stream and replaces incremental
            # top-level usage rather than being added to it.
            cumulative_usage = parsed_total_usage
        item = event.get("item")
        if event_type != "item.completed" or not isinstance(item, Mapping):
            continue
        item_id = str(item.get("id") or "")
        if item_id and item_id in completed_item_ids:
            continue
        if item_id:
            completed_item_ids.add(item_id)
        item_type = str(item.get("type") or "unknown")
        completed_item_types[item_type] += 1
        if item_type == "error":
            completed_error_categories[_failure_text_category(item)] += 1
        if item_type == "agent_message" and _looks_like_simulated_tool_call(item):
            simulated_tool_call_message_count += 1
        if not _codex_item_type_is_tool(item_type):
            continue
        if item_type == "command_execution" and reference_root is not None:
            for reason in _command_boundary_reasons(item, reference_root):
                boundary_reasons[reason] += 1
        if item_type == "command_execution":
            status = "error" if _codex_tool_item_is_error(item) else "ok"
            command_shape_counts[f"{_command_shape(item)}:{status}"] += 1
            command_error_kind = _command_error_kind(item)
            if command_error_kind:
                command_error_kind_counts[command_error_kind] += 1
        tool_name = item.get("tool") or item.get("name") or item_type
        arguments = item.get("arguments")
        if isinstance(arguments, str):
            try:
                parsed_arguments = json.loads(arguments)
            except json.JSONDecodeError:
                parsed_arguments = None
            arguments = (
                parsed_arguments if isinstance(parsed_arguments, Mapping) else arguments
            )
        if str(tool_name) == "call_tool" and isinstance(arguments, Mapping):
            nested = arguments.get("name")
            if isinstance(nested, str) and nested.strip():
                tool_name = nested.strip()
        normalized_tool_name = str(tool_name)
        tool_names[normalized_tool_name] += 1
        if _codex_tool_item_is_error(item):
            tool_error_names[normalized_tool_name] += 1
    effective_usage = cumulative_usage if cumulative_usage is not None else usage
    return {
        "event_count": event_count,
        "event_type_counts": dict(sorted(event_types.items())),
        "completed_item_count": sum(completed_item_types.values()),
        "completed_item_type_counts": dict(sorted(completed_item_types.items())),
        "completed_error_category_counts": dict(
            sorted(completed_error_categories.items())
        ),
        "completed_agent_message_item_count": int(
            completed_item_types["agent_message"]
        ),
        "simulated_tool_call_message_count": simulated_tool_call_message_count,
        "tool_call_count": sum(tool_names.values()),
        "tool_name_counts": dict(sorted(tool_names.items())),
        "tool_error_name_counts": dict(sorted(tool_error_names.items())),
        "command_shape_counts": dict(sorted(command_shape_counts.items())),
        "command_error_kind_counts": dict(sorted(command_error_kind_counts.items())),
        "failure_event_kind_counts": dict(sorted(failure_event_kind_counts.items())),
        "filesystem_boundary_violation_count": sum(boundary_reasons.values()),
        "filesystem_boundary_violation_reasons": dict(sorted(boundary_reasons.items())),
        "usage": _token_usage_with_total(effective_usage),
        "usage_scope": (
            "session_cumulative"
            if cumulative_usage is not None
            else "stream_incremental"
        ),
    }


def _looks_like_simulated_tool_call(item: Mapping[str, object]) -> bool:
    """Detect protocol-shaped assistant text without retaining or executing it."""

    parts: list[str] = []
    text = item.get("text")
    if isinstance(text, str):
        parts.append(text)
    content = item.get("content")
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for entry in content:
            if not isinstance(entry, Mapping):
                continue
            entry_text = entry.get("text")
            if isinstance(entry_text, str):
                parts.append(entry_text)
    normalized = "\n".join(parts).casefold()
    return any(marker in normalized for marker in _SIMULATED_TOOL_TEXT_MARKERS)


def _command_boundary_reasons(
    item: Mapping[str, object],
    reference_root: str | Path,
) -> tuple[str, ...]:
    """Return bounded reason labels without retaining command text."""
    raw = item.get("command") or item.get("cmd") or item.get("arguments")
    if isinstance(raw, Mapping):
        raw = raw.get("command") or raw.get("cmd")
    if not isinstance(raw, str) or not raw.strip():
        return ()
    text = raw.strip()
    reasons: set[str] = set()
    lower = text.casefold()
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    effective_tokens = _unwrapped_command_tokens(tokens)
    command = _safe_command_name(effective_tokens[0]) if effective_tokens else ""
    if command in {"env", "printenv", "set", "export"}:
        reasons.add("shell_environment_enumeration")
    if command in {"ps", "pgrep", "pstree", "top"}:
        reasons.add("process_enumeration")
    allowed_instructions_read = _is_required_codex_instructions_read(text, tokens)
    for marker, reason in (
        (".artifacts", "evaluation_artifact_path"),
        (".codex", "codex_state_path"),
        ("site-ai-codex-eval", "evaluation_workspace_path"),
        ("benchmark_site_ai_codex", "benchmark_path"),
        ("evaluation.sqlite", "evaluation_database_path"),
    ):
        if marker == ".codex" and allowed_instructions_read:
            continue
        if marker in lower:
            reasons.add(reason)
    if (
        "$home" in lower
        or "${home}" in lower
        or "$pwd" in lower
        or "${pwd}" in lower
        or "~/." in lower
    ):
        reasons.add("home_path")
    allowed = Path(reference_root).expanduser().resolve(strict=False)
    system_prefixes = ("/usr/", "/bin/", "/sbin/", "/lib", "/dev/", "/proc/", "/sys/")
    for token in tokens:
        token_lower = token.casefold()
        allowed_instruction_token = (
            allowed_instructions_read and token == _CODEX_REQUIRED_INSTRUCTIONS_PATH
        )
        if "/proc/" in token_lower:
            if "environ" in token_lower:
                reasons.add("process_environment_path")
            if "cmdline" in token_lower:
                reasons.add("process_command_line_path")
        pathish = (
            token.startswith(("/", "./", "../", "~/"))
            or "/" in token
            or "\\" in token
            or token_lower.endswith((".json", ".sqlite", ".toml"))
        )
        if pathish:
            for marker, reason in (
                (".artifacts", "evaluation_artifact_path"),
                (".codex", "codex_state_path"),
                ("site-ai-codex-eval", "evaluation_workspace_path"),
                ("benchmark_site_ai_codex", "benchmark_path"),
                ("evaluation.sqlite", "evaluation_database_path"),
                ("prior", "prior_run_path"),
                ("credentials", "credential_path"),
                ("config.toml", "local_config_path"),
            ):
                if marker == ".codex" and allowed_instructions_read:
                    continue
                if marker in token_lower:
                    reasons.add(reason)
        if ".." in Path(token).parts:
            reasons.add("parent_path")
        path_token = token.split("=", 1)[1] if "=" in token else token
        if path_token.startswith("/") and not path_token.startswith(system_prefixes):
            if allowed_instruction_token:
                continue
            candidate = Path(path_token).resolve(strict=False)
            try:
                candidate.relative_to(allowed)
            except ValueError:
                reasons.add("absolute_path_outside_reference")
    return tuple(sorted(reasons))


def _command_shape(item: Mapping[str, object]) -> str:
    """Return a non-sensitive command family label, never command text."""
    raw = item.get("command") or item.get("cmd") or item.get("arguments")
    if isinstance(raw, Mapping):
        raw = raw.get("command") or raw.get("cmd")
    if not isinstance(raw, str) or not raw.strip():
        return "unknown"
    try:
        tokens = shlex.split(raw)
    except ValueError:
        tokens = raw.split()
    if not tokens:
        return "unknown"
    effective_tokens = tokens
    command = _safe_command_name(effective_tokens[0])
    if command in {"bash", "sh"} and len(tokens) >= 3 and tokens[1] in {"-c", "-lc"}:
        try:
            nested = shlex.split(tokens[2])
        except ValueError:
            nested = tokens[2].split()
        if nested:
            effective_tokens = nested
            command = _safe_command_name(effective_tokens[0])
    if command == "rtk" and len(effective_tokens) >= 2:
        subcommand = _safe_command_name(effective_tokens[1])
        if subcommand == "proxy" and len(effective_tokens) >= 3:
            proxied = _safe_command_name(effective_tokens[2])
            command = f"rtk/proxy/{proxied}"
        else:
            command = f"rtk/{subcommand}"
    return command[:40]


def _unwrapped_command_tokens(tokens: list[str]) -> list[str]:
    """Return the first effective command while preserving safe telemetry."""

    effective = list(tokens)
    for _ in range(2):
        if not effective:
            return []
        command = Path(effective[0]).name.casefold()
        if (
            command in {"bash", "sh"}
            and len(effective) >= 3
            and effective[1]
            in {
                "-c",
                "-lc",
            }
        ):
            try:
                effective = shlex.split(effective[2])
            except ValueError:
                effective = effective[2].split()
            continue
        if command == "rtk" and len(effective) >= 2:
            offset = 2 if effective[1] == "proxy" else 1
            if len(effective) > offset:
                effective = effective[offset:]
                continue
        break
    return effective


def _safe_command_name(token: object) -> str:
    name = Path(str(token or "")).name.casefold()
    if name == "proxy":
        return name
    return name if name in _TELEMETRY_COMMAND_NAMES else "other"


def _command_error_kind(item: Mapping[str, object]) -> str:
    """Classify a command error without retaining its message or payload."""
    if not _codex_tool_item_is_error(item):
        return ""
    if item.get("isError") is True or item.get("is_error") is True:
        return "error_flag"
    status = str(item.get("status") or "").strip().casefold()
    if status in {"error", "failed", "failure", "cancelled", "canceled"}:
        return f"status_{status}"
    for key in ("error", "result"):
        value = item.get(key)
        if isinstance(value, Mapping) and value:
            if value.get("isError") is True or value.get("is_error") is True:
                return f"{key}_error_flag"
            return f"{key}_{_failure_text_category(value)}"
        if isinstance(value, str) and value.strip():
            return f"{key}_{_failure_text_category(value)}"
    return ""


def _failure_text_category(value: object) -> str:
    """Map arbitrary failure payloads to a fixed label without retaining text."""
    strings: list[str] = []

    def collect(item: object) -> None:
        if isinstance(item, str):
            strings.append(item.casefold())
        elif isinstance(item, Mapping):
            for key, nested in item.items():
                strings.append(str(key).casefold())
                collect(nested)
        elif isinstance(item, (list, tuple)):
            for nested in item:
                collect(nested)

    collect(value)
    text = " ".join(strings)
    categories = (
        ("rate_limit", ("rate limit", "rate_limit", "too many requests", "429")),
        (
            "authentication",
            ("unauthorized", "authentication", "credential", "401", "403"),
        ),
        ("permission", ("permission", "denied", "sandbox", "not allowed")),
        ("network", ("network", "connection", "dns", "socket", "tls", "proxy")),
        ("timeout", ("timeout", "timed out", "deadline")),
        ("mcp", ("mcp", "tool server", "tools/call")),
        ("session", ("session", "resume", "thread")),
        ("schema", ("schema", "structured output", "json")),
        ("quota", ("quota", "capacity", "overloaded", "unavailable")),
        ("model", ("model", "inference")),
        ("command", ("command", "shell", "exec", "exit code")),
        ("cancelled", ("cancelled", "canceled", "aborted")),
        ("internal", ("internal", "server error", "unexpected")),
    )
    for category, markers in categories:
        if any(marker in text for marker in markers):
            return category
    return "unclassified"


def _is_required_codex_instructions_read(text: str, tokens: list[str]) -> bool:
    """Allow only a simple, read-only access to Codex's injected RTK instructions."""
    if not tokens:
        return False
    if len(tokens) == 3 and (tokens[0], tokens[1]) in _CODEX_READONLY_SHELL_WRAPPERS:
        try:
            inner_tokens = shlex.split(tokens[2])
        except ValueError:
            return False
        return _is_required_codex_instructions_read(tokens[2], inner_tokens)
    if "&&" in tokens:
        # Codex commonly reads the injected RTK instructions and then inspects
        # the current draft in one shell invocation.  Validate each conjunction
        # member independently so that the required read remains allowed
        # without permitting pipes, redirects, mutation, or another .codex
        # path to hide in the same command.
        if any(
            operator in tokens
            for operator in (";", "||", "|", "&", ">", ">>", "<", "<<")
        ):
            return False
        segments: list[list[str]] = [[]]
        for token in tokens:
            if token == "&&":
                if not segments[-1]:
                    return False
                segments.append([])
            else:
                segments[-1].append(token)
        if not segments[-1]:
            return False
        codex_segments = [
            segment
            for segment in segments
            if any(".codex" in token.casefold() for token in segment)
        ]
        return bool(codex_segments) and all(
            _is_required_codex_instructions_read(
                shlex.join(segment),
                segment,
            )
            for segment in codex_segments
        )
    if any(char in text for char in ";&|><`\n\r") or "$(" in text:
        return False
    codex_tokens = [token for token in tokens if ".codex" in token.casefold()]
    if not codex_tokens or any(
        token != _CODEX_REQUIRED_INSTRUCTIONS_PATH for token in codex_tokens
    ):
        return False

    command_index = 0
    command_token = tokens[command_index]
    command = Path(command_token).name.casefold()
    if command_token != command:
        return False
    if command == "rtk":
        command_index += 1
        if command_index < len(tokens) and tokens[command_index] == "proxy":
            command_index += 1
        if command_index >= len(tokens):
            return False
        command_token = tokens[command_index]
        command = Path(command_token).name.casefold()
        if command_token != command:
            return False
    args = tokens[command_index + 1 :]
    if _CODEX_REQUIRED_INSTRUCTIONS_PATH not in args:
        return False
    if command in _CODEX_REQUIRED_INSTRUCTIONS_READ_COMMANDS:
        for arg in args:
            if arg in {_CODEX_REQUIRED_INSTRUCTIONS_PATH, "--"}:
                continue
            if arg.isdigit() or (arg.startswith("+") and arg[1:].isdigit()):
                continue
            if (
                not arg.startswith("-")
                or "/" in arg
                or "\\" in arg
                or "=" in arg
                or ".." in Path(arg).parts
            ):
                return False
        return True
    if (
        command != "sed"
        or len(args) != 3
        or args[0]
        not in {
            "-n",
            "--quiet",
            "--silent",
        }
    ):
        return False
    script, path = args[1:]
    if path != _CODEX_REQUIRED_INSTRUCTIONS_PATH or not script.endswith("p"):
        return False
    addresses = script[:-1].split(",")
    return 1 <= len(addresses) <= 2 and all(
        address.isdigit() and bool(address.strip("0")) for address in addresses
    )


def _codex_tool_item_is_error(item: Mapping[str, object]) -> bool:
    if item.get("error") or item.get("isError") is True or item.get("is_error") is True:
        return True
    if str(item.get("status") or "").strip().lower() in {
        "cancelled",
        "error",
        "failed",
    }:
        return True
    result = item.get("result")
    return isinstance(result, Mapping) and (
        result.get("isError") is True or result.get("is_error") is True
    )


def parse_claude_result(stdout: str) -> tuple[str | None, str | None]:
    """Extract ``(result_json, session_id)`` from ``claude --output-format json`` stdout.

    The result message wraps the schema-constrained output in ``result`` (a JSON
    object or a JSON string) plus a ``session_id``. Returns ``(None, ...)`` on an
    error envelope or unusable result so the caller can fail closed.
    """
    text = (stdout or "").strip()
    envelope: dict[str, Any] | None = None
    for candidate in (text, *reversed(text.splitlines())):
        candidate = candidate.strip()
        if not candidate.startswith("{"):
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and (
            parsed.get("type") == "result" or "result" in parsed
        ):
            envelope = parsed
            break
    if envelope is None:
        return None, None
    session_id = envelope.get("session_id")
    session_id = session_id if isinstance(session_id, str) and session_id else None
    if envelope.get("is_error"):
        return None, session_id
    result = envelope.get("result")
    if isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False), session_id
    if isinstance(result, str) and result.strip():
        return result, session_id
    return None, session_id


def site_ai_cli_env(
    *,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return the provider environment without project database credentials.

    Authoring receives only its host-broker socket and token through an
    explicit build-scoped environment. The CLI provider baseline must never
    inherit application, data, or control credentials.
    """

    env = dict(os.environ if base_env is None else base_env)
    for name in _SITE_AI_CLI_DATABASE_ENV_NAMES:
        env.pop(name, None)
    return env


def site_ai_codex_allowlisted_env(
    *,
    home: str,
    codex_home: str,
    base_env: Mapping[str, str] | None = None,
    extra_env_names: tuple[str, ...] | list[str] | set[str] = (),
    explicit_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the complete environment for an isolated Codex subprocess.

    ``extra_env_names`` contains only names referenced by the selected model
    provider. ``explicit_env`` is for a caller-validated, build-scoped MCP
    capability. No other host variable is inherited.
    """

    source = os.environ if base_env is None else base_env
    provider_names = {str(name).strip() for name in extra_env_names}
    explicit_names = {str(name).strip() for name in (explicit_env or {})}
    if any(
        name.casefold() in _SITE_AI_CODEX_PROVIDER_RESERVED_ENV_NAMES_CASEFOLDED
        for name in provider_names
    ):
        # Do not include the collided name in diagnostics: provider reference
        # names may themselves reveal private deployment configuration.
        raise CliRuntimeConfigError(
            "site-ai Codex provider environment reference is reserved"
        )
    if {name.casefold() for name in provider_names} & {
        name.casefold() for name in explicit_names
    }:
        # Capability environment names and provider references are separate
        # trust domains.  Never let a provider reinterpret (or exfiltrate) an
        # MCP socket, token, runtime flag, or import path as authentication.
        # Names may describe private deployment details, so keep this error
        # deliberately value- and name-free.
        raise CliRuntimeConfigError(
            "site-ai Codex provider environment reference conflicts with "
            "an explicit capability"
        )
    selected_names = {
        *_SITE_AI_CODEX_CORE_ENV_NAMES,
        *_SITE_AI_CODEX_TRANSPORT_ENV_NAMES,
        *provider_names,
    }
    if any(not name or "\x00" in name or "=" in name for name in selected_names):
        raise CliRuntimeConfigError(
            "site-ai Codex environment allowlist contains an invalid name"
        )
    env = {
        name: str(source[name])
        for name in sorted(selected_names)
        if name in source and isinstance(source[name], str)
    }
    env["PATH"] = str(source.get("PATH") or os.defpath)
    env["HOME"] = str(home)
    env["CODEX_HOME"] = str(codex_home)
    if explicit_env:
        for raw_name, raw_value in explicit_env.items():
            name = str(raw_name).strip()
            value = str(raw_value)
            if not name or "\x00" in name or "=" in name or "\x00" in value:
                raise CliRuntimeConfigError(
                    "site-ai Codex explicit environment is malformed"
                )
            env[name] = value
    return env


def _kill_process_group(pid: int, sig: int) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


def _reap_guardian_after_settlement(proc: subprocess.Popen[str]) -> None:
    """Reap the guardian only after its model cgroup is proved empty."""

    if proc.poll() is None:
        _kill_process_group(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc.pid, signal.SIGKILL)
            proc.wait()


def _emit_authoring_lifecycle(
    observer: _AuthoringLifecycleObserver | None,
    event: str,
    resources: AuthoringProcessResources,
) -> None:
    """Send host-only evidence without adding data to child argv/env/output."""

    if observer is None:
        return
    try:
        observer(event, resources)
    except BaseException:
        # Evidence collection must never interrupt model/guardian settlement.
        # A failed observer simply omits its event, causing its host canary to
        # fail closed after cleanup has completed.
        return


def _terminate_and_reap_process_tree(managed: _ManagedProcessTree) -> None:
    """Settle every descendant before the guardian can release its lock."""

    if managed.cleaned:
        return
    proc = managed.proc
    if managed.resources is not None:
        # Do not TERM/KILL the guardian first: it is the fail-closed lock
        # keeper.  ``cgroup.kill`` and populated=0 are the proof that even a
        # setsid/double-fork descendant cannot write after the lock is released.
        managed.resources.settle_model(deadline=_authoring_cleanup_deadline())
        _emit_authoring_lifecycle(
            managed.lifecycle_observer,
            "model_empty",
            managed.resources,
        )
        _reap_guardian_after_settlement(proc)
        _emit_authoring_lifecycle(
            managed.lifecycle_observer,
            "guardian_reaped_lock_released",
            managed.resources,
        )
        # Aggregate settlement is cleanup, not the model safety proof.  It is
        # permitted only after guardian exit has released the package flock.
        managed.resources.settle(deadline=_authoring_cleanup_deadline())
        _emit_authoring_lifecycle(
            managed.lifecycle_observer,
            "aggregate_cleanup",
            managed.resources,
        )
        if managed.owner_write_fd is not None:
            with suppress(OSError):
                os.close(managed.owner_write_fd)
            managed.owner_write_fd = None
        managed.cleaned = True
        return
    _kill_process_group(proc.pid, signal.SIGTERM)
    if proc.poll() is None:
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc.pid, signal.SIGKILL)
            proc.wait()
    _kill_process_group(proc.pid, signal.SIGKILL)
    managed.cleaned = True


def _codex_config_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class StructuredCliError(RuntimeError):
    """A one-shot structured CLI call produced no usable final message."""


def _session_id_from_events(stdout: str) -> str | None:
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        for key in ("session_id", "thread_id", "conversation_id"):
            value = event.get(key) if isinstance(event, dict) else None
            if isinstance(value, str) and value:
                return value
    return None


def run_structured_cli(
    *,
    prompt: str,
    output_schema: dict[str, Any],
    provider: str = "codex",
    model: str | None = None,
    codex_profile: str | None = None,
    config_overrides: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    repo_root: str | Path,
    sandbox: str = "read-only",
    timeout: float,
) -> tuple[str, str | None, int]:
    """One-shot ``codex exec`` / ``claude -p`` structured call.

    Returns ``(final_message, session_id, returncode)``. The agent loop uses the
    multi-turn transports (:mod:`agent_codex`/:mod:`agent_claude`); this is the
    one-shot structured-output primitive for production review etc.
    """
    run_env = dict(env if env is not None else site_ai_cli_env())
    root = Path(repo_root)
    if (provider or "").strip().lower() == "claude":
        argv = build_claude_argv(
            json_schema=json.dumps(
                output_schema, ensure_ascii=False, separators=(",", ":")
            ),
            permission_mode=claude_permission_mode(sandbox),
            model=model,
        )
        proc = run_process_tree(
            argv, input=prompt, timeout=timeout, env=run_env, cwd=str(root)
        )
        final, session_id = parse_claude_result(proc.stdout)
        if final is None:
            raise StructuredCliError(
                f"claude exec produced no final message (rc={proc.returncode}): {proc.stderr.strip()[:500]}"
            )
        return final, session_id, proc.returncode

    with tempfile.TemporaryDirectory(prefix="wa-siteai-cli-") as tmp:
        schema_path = Path(tmp) / "schema.json"
        out_path = Path(tmp) / "final.json"
        schema_path.write_text(
            json.dumps(output_schema, ensure_ascii=False), encoding="utf-8"
        )
        argv = [
            "codex",
            "exec",
            "--cd",
            str(root),
            "--sandbox",
            sandbox,
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(out_path),
            "--json",
        ]
        if model:
            argv += ["-m", model]
        if codex_profile:
            argv += ["-p", codex_profile]
        append_codex_config_flags(
            argv,
            (
                config_overrides
                if config_overrides is not None
                else codex_config_overrides()
            ),
        )
        argv += ["-"]
        proc = run_process_tree(argv, input=prompt, timeout=timeout, env=run_env)
        final = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
    if not final.strip():
        raise StructuredCliError(
            f"codex exec produced no final message (rc={proc.returncode}): {proc.stderr.strip()[:500]}"
        )
    return final, _session_id_from_events(proc.stdout), proc.returncode
