"""Keep a package lease outside one cgroup-contained model process tree.

The host first attaches this guardian to a dedicated ``guard`` leaf.  Only
after that readback succeeds does the guardian fork a model child which blocks
before ``exec``.  The host attaches that exact PID to the sibling ``model``
leaf and releases the second gate.  Thus no model instruction can execute in
the parent cgroup, and the guardian can kill the model leaf without killing
itself.
"""

from __future__ import annotations

import argparse
from contextlib import suppress
import ctypes
import fcntl
import importlib
import os
from pathlib import Path
import select
import signal
import stat
import sys
import time
from collections.abc import Sequence

_PR_SET_CHILD_SUBREAPER = 36
_TERMINATE_REQUESTED = False


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--lock-fd", type=int, required=True)
    parser.add_argument("--guard-gate-fd", type=int, required=True)
    parser.add_argument("--model-gate-fd", type=int, required=True)
    parser.add_argument("--owner-fd", type=int, required=True)
    parser.add_argument("--status-fd", type=int, required=True)
    parser.add_argument("--cgroup-root", required=True)
    parser.add_argument("--cgroup-invocation", required=True)
    parser.add_argument("--cgroup-worker", required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser


def _fifo_access(fd: int, expected: int, label: str) -> None:
    metadata = os.fstat(fd)
    access = fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE
    if not stat.S_ISFIFO(metadata.st_mode) or access != expected:
        raise ValueError(f"authoring lock guard {label} is invalid")


def _validated_command(
    argv: Sequence[str] | None,
) -> tuple[int, int, int, int, int, str, str, str, list[str]]:
    parsed = _parser().parse_args(argv)
    descriptors = (
        int(parsed.lock_fd),
        int(parsed.guard_gate_fd),
        int(parsed.model_gate_fd),
        int(parsed.owner_fd),
        int(parsed.status_fd),
    )
    command = list(parsed.command)
    if command[:1] == ["--"]:
        command = command[1:]
    if (
        any(fd <= 2 for fd in descriptors)
        or len(set(descriptors)) != len(descriptors)
        or not command
        or any(not item or "\x00" in item for item in command)
    ):
        raise ValueError("authoring lock guard arguments are invalid")
    lock_fd, guard_gate_fd, model_gate_fd, owner_fd, status_fd = descriptors
    metadata = os.fstat(lock_fd)
    access_mode = fcntl.fcntl(lock_fd, fcntl.F_GETFL) & os.O_ACCMODE
    if not stat.S_ISREG(metadata.st_mode) or access_mode != os.O_RDWR:
        raise ValueError("authoring lock guard descriptor is invalid")
    _fifo_access(guard_gate_fd, os.O_RDONLY, "guardian gate")
    _fifo_access(model_gate_fd, os.O_RDONLY, "model gate")
    _fifo_access(owner_fd, os.O_RDONLY, "owner channel")
    _fifo_access(status_fd, os.O_WRONLY, "status channel")
    return (
        lock_fd,
        guard_gate_fd,
        model_gate_fd,
        owner_fd,
        status_fd,
        str(parsed.cgroup_root),
        str(parsed.cgroup_invocation),
        str(parsed.cgroup_worker),
        command,
    )


def _enable_child_subreaper() -> None:
    if not sys.platform.startswith("linux"):
        raise OSError("authoring child subreaper is unavailable")
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "authoring child subreaper unavailable")


def _request_termination(_signum: int, _frame: object) -> None:
    global _TERMINATE_REQUESTED
    _TERMINATE_REQUESTED = True


def _await_gate(fd: int) -> None:
    try:
        token = os.read(fd, 2)
    finally:
        os.close(fd)
    if token != b"G":
        raise OSError("authoring launch gate rejected")


def _await_guard_gate(guard_gate_fd: int, owner_fd: int) -> None:
    """Wait for host GO without outliving an owner which dies beforehand."""

    try:
        while True:
            if _TERMINATE_REQUESTED:
                raise OSError("authoring owner ended before guardian launch")
            try:
                readable, _, _ = select.select(
                    (owner_fd, guard_gate_fd),
                    (),
                    (),
                    0.05,
                )
            except InterruptedError:
                continue
            # Owner death wins a simultaneous readiness race.  Starting a new
            # model after the launcher has gone would leave no host observer.
            if owner_fd in readable:
                try:
                    owner_token = os.read(owner_fd, 1)
                except InterruptedError:
                    continue
                if not owner_token:
                    raise OSError("authoring owner ended before guardian launch")
                raise OSError("authoring owner channel is malformed")
            if guard_gate_fd in readable:
                token = os.read(guard_gate_fd, 2)
                if token != b"G":
                    raise OSError("authoring launch gate rejected")
                return
    finally:
        os.close(guard_gate_fd)


def _fork_gated_model(
    command: list[str],
    *,
    model_gate_fd: int,
    close_fds: tuple[int, ...],
) -> int:
    """Fork one exact PID which cannot execute the command before host GO."""

    pid = os.fork()
    if pid != 0:
        os.close(model_gate_fd)
        return pid
    try:
        for descriptor in close_fds:
            with suppress(OSError):
                os.close(descriptor)
        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, signal.SIG_DFL)
        _await_gate(model_gate_fd)
        os.execvpe(command[0], command, os.environ)
    except BaseException:
        with suppress(OSError):
            os.write(2, b"authoring model launch failed\n")
        os._exit(126)
    raise AssertionError("unreachable")


def _write_model_pid(status_fd: int, pid: int) -> None:
    payload = f"{pid}\n".encode("ascii")
    try:
        if os.write(status_fd, payload) != len(payload):
            raise OSError("authoring status short write")
    finally:
        os.close(status_fd)


def _returncode(status: int) -> int:
    if os.WIFEXITED(status):
        return os.WEXITSTATUS(status)
    if os.WIFSIGNALED(status):
        return -os.WTERMSIG(status)
    return 126


def _monitor_model(child_pid: int, owner_fd: int) -> int:
    """Wait for model exit or an explicit guardian termination request.

    Launcher death is not authority to kill the model tree.  The guardian is
    the durable package-lock holder after an abrupt owner exit, so owner EOF
    only disables the liveness channel.  It must keep the flock until the
    already-running model exits (or a trusted host/recovery path explicitly
    terminates the guardian after proving the model cgroup empty).
    """

    owner_alive = True

    while True:
        try:
            observed, status = os.waitpid(child_pid, os.WNOHANG)
        except InterruptedError:
            continue
        if observed == child_pid:
            return _returncode(status)
        if _TERMINATE_REQUESTED:
            return -signal.SIGTERM
        if not owner_alive:
            time.sleep(0.05)
            continue
        try:
            readable, _, _ = select.select((owner_fd,), (), (), 0.05)
        except InterruptedError:
            continue
        if readable:
            try:
                value = os.read(owner_fd, 4096)
            except InterruptedError:
                continue
            if not value:
                owner_alive = False


def _settle_model_cgroup(*, root: str, invocation_id: str, worker_id: str) -> None:
    module_path = Path(__file__).resolve(strict=True)
    expected_suffix = ("aichiver", "site_ai", "authoring", "process", "lock_guard.py")
    if tuple(module_path.parts[-len(expected_suffix) :]) != expected_suffix:
        raise OSError("authoring lock guard package binding is invalid")
    package_root = module_path.parents[4]
    expected_resources = package_root / (
        "aichiver/site_ai/authoring/process/resources.py"
    )
    package_root_text = os.fspath(package_root)
    sys.path.insert(0, package_root_text)
    try:
        resources_module = importlib.import_module(
            "aichiver.site_ai.authoring.process.resources"
        )
    finally:
        if not sys.path or sys.path[0] != package_root_text:
            raise OSError("authoring lock guard import path changed unexpectedly")
        del sys.path[0]
    origin = getattr(resources_module, "__file__", None)
    if not isinstance(origin, str) or Path(origin).resolve(
        strict=True
    ) != expected_resources.resolve(strict=True):
        raise OSError("authoring lock guard resource binding is invalid")
    AuthoringProcessResources = resources_module.AuthoringProcessResources
    cleanup_deadline = resources_module.cleanup_deadline

    resources = AuthoringProcessResources.open(
        root,
        invocation_id=invocation_id,
        worker_id=worker_id,
    )
    resources.settle_model(deadline=cleanup_deadline())


def _retain_lock_forever_after_uncertain_settlement() -> None:
    """Fail closed: an unproved-empty model tree must retain the asset lock."""

    with suppress(OSError):
        os.write(2, b"authoring model settlement failed\n")
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    while True:
        time.sleep(3600)


def _reap_descendants() -> None:
    while True:
        try:
            os.wait()
        except InterruptedError:
            continue
        except ChildProcessError:
            return


def _exit_like_child(returncode: int) -> None:
    if returncode >= 0:
        raise SystemExit(returncode)
    signum = -returncode
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    raise SystemExit(128 + signum)


def main(argv: Sequence[str] | None = None) -> None:
    child_pid: int | None = None
    returncode = 126
    lock_fd: int | None = None
    owner_fd: int | None = None
    status_fd: int | None = None
    model_gate_fd: int | None = None
    identity: tuple[str, str, str] | None = None
    try:
        (
            lock_fd,
            guard_gate_fd,
            model_gate_fd,
            owner_fd,
            status_fd,
            cgroup_root,
            invocation_id,
            worker_id,
            command,
        ) = _validated_command(argv)
        identity = (cgroup_root, invocation_id, worker_id)
        _enable_child_subreaper()
        for descriptor in (
            lock_fd,
            guard_gate_fd,
            model_gate_fd,
            owner_fd,
            status_fd,
        ):
            os.set_inheritable(descriptor, False)
        signal.signal(signal.SIGTERM, _request_termination)
        _await_guard_gate(guard_gate_fd, owner_fd)
        child_pid = _fork_gated_model(
            command,
            model_gate_fd=model_gate_fd,
            close_fds=(lock_fd, owner_fd, status_fd),
        )
        model_gate_fd = None
        # Publish the exact still-gated PID.  The trusted host is the sole
        # authority which attaches/readbacks the model leaf before GO2.
        _write_model_pid(status_fd, child_pid)
        status_fd = None
        returncode = _monitor_model(child_pid, owner_fd)
    except (OSError, ValueError):
        with suppress(OSError):
            os.write(2, b"authoring lock guard failed\n")
    finally:
        for descriptor in (status_fd, model_gate_fd):
            if descriptor is not None:
                with suppress(OSError):
                    os.close(descriptor)
        if child_pid is not None and identity is not None:
            try:
                _settle_model_cgroup(
                    root=identity[0],
                    invocation_id=identity[1],
                    worker_id=identity[2],
                )
            except BaseException:
                _retain_lock_forever_after_uncertain_settlement()
            _reap_descendants()
        if owner_fd is not None:
            with suppress(OSError):
                os.close(owner_fd)
        # Releasing this descriptor is the package-lock release event.  Keep it
        # explicit and strictly after the model-empty proof and descendant reap
        # so the ordering is both auditable and testable.
        if lock_fd is not None:
            with suppress(OSError):
                os.close(lock_fd)
    _exit_like_child(returncode)


if __name__ == "__main__":  # pragma: no cover - exercised as a subprocess
    main()
