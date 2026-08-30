"""Bounded authoring subprocess trees and fail-closed settlement."""

from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from aichiver.site_ai.authoring.process.resources import (
    AuthoringProcessResourceError,
    AuthoringProcessResources,
    cleanup_deadline as _authoring_cleanup_deadline,
)
from aichiver.site_ai.authoring.process.runtime import (
    CliRuntimeConfigError,
    wrap_with_sandbox,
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
    guard = Path(__file__).with_name("lock_guard.py").resolve(strict=True)
    if guard.is_symlink() or not guard.is_file():
        raise CliRuntimeConfigError("authoring lock guard is unavailable")
    return [
        sys.executable,
        "-I",
        "-S",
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
