"""Resident package processes: a Cell runs one package revision's calls in order.

The host keeps every resource. A Cell is forked from the warm template, imports
one exact package source once and then executes calls one at a time; each call
has its own host transaction, scratch directory and token. Stopping a call
terminates the Cell's process tree, and the host cleans that call's resources
before it reports the stop.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from multiprocessing.connection import Connection
import os
from pathlib import Path
import select
import signal
import socket
import sys
from threading import RLock, Thread
import time
import traceback

from site_package_sdk.rpc import (
    Call, RpcClient, bind_call, bind_client, error_message, raise_remote, receive, send,
)

from aichiver.packages.contracts import (
    CallObservations, CancellationSignal, Invocation, PackageCallCancelled,
    PackageCallFailed, PackageCallTimedOut, PackageCellCrashed, PackageContractError,
)
from aichiver.packages.loader import PackageLoader
from aichiver.packages.rpc import RunScope
from aichiver.packages.source.contracts import RuntimeSnapshot

_POLL_SECONDS = 0.02
_TRACEBACK_LIMIT = 16_384
_MESSAGE_LIMIT = 4_096
CURRENT_CANCELLATION: ContextVar[CancellationSignal | None] = ContextVar(
    "aichiver_package_cancellation", default=None,
)


class RunCancellation:
    """Arbitrate a call's cancellation and its final transaction commit."""

    def __init__(self, upstream: CancellationSignal | None = None) -> None:
        self.deadline: float | None = None
        self.upstream = upstream
        self._lock = RLock()
        self._failure: BaseException | None = None
        self._committed = False

    def is_set(self) -> bool:
        return not self._committed and (
            self._failure is not None or self.remaining_seconds() == 0
            or self.upstream is not None and self.upstream.is_set()
        )

    def remaining_seconds(self) -> float | None:
        return None if self.deadline is None else max(0.0, self.deadline - time.monotonic())

    def raise_if_cancelled(self) -> None:
        if self._committed:
            return
        if self._failure is not None:
            raise self._failure
        if self.remaining_seconds() == 0:
            raise PackageCallTimedOut("package call deadline expired")
        if self.upstream is not None and self.upstream.is_set():
            raise PackageCallCancelled("package call was cancelled")

    def stop(self, failure: BaseException) -> None:
        with self._lock:
            if not self._committed and self._failure is None:
                self._failure = failure

    def stop_if_expired(self) -> bool:
        """Stop for an expired deadline or a cancelled ancestor; report stopping."""
        if self.upstream is not None and self.upstream.is_set():
            self.stop(PackageCallCancelled("package call was cancelled"))
        elif self.remaining_seconds() == 0:
            self.stop(PackageCallTimedOut("package call deadline expired"))
        return self._failure is not None

    @contextmanager
    def commit_scope(self):
        with self._lock:
            self.raise_if_cancelled()
            yield
            self._committed = True


class Cell:
    """Host handle of one resident package process and its supervisor thread."""

    def __init__(
        self, snapshot: RuntimeSnapshot, *, template: object, pycache: Path,
        startup_timeout: float, shutdown_timeout: float,
    ) -> None:
        self.snapshot = snapshot
        self.package_id = snapshot.package_id
        self.revision = snapshot.revision
        self.pid: int | None = None
        self.calls = 0
        self.state = "starting"
        self._template = template
        self._pycache = pycache
        self._startup_timeout = startup_timeout
        self._shutdown_timeout = shutdown_timeout
        self._connection: Connection | None = None
        self._pidfd: int | None = None
        self._wake = os.eventfd(0, os.EFD_CLOEXEC | os.EFD_NONBLOCK)
        self._lock = RLock()
        self._active: tuple[RunCancellation, object] | None = None
        self._scope: RunScope | None = None
        self._exited = False
        self._terminated = False
        self._closed = False
        self._pending = False
        self._cgroup_root = _current_cgroup()
        self._cgroup: Path | None = None
        self._supervisor: Thread | None = None
        self._supervisor_failure: BaseException | None = None

    @property
    def alive(self) -> bool:
        with self._lock:
            return self.pid is not None and not (self._exited or self._terminated or self._closed)

    @property
    def reusable(self) -> bool:
        """Alive and not left waiting in the middle of an unfinished call."""
        return self.alive and not self._pending

    def interrupt(self) -> None:
        """Let the supervisor act on a stop request without waiting for its poll."""
        self._wake_supervisor()

    def status(self) -> dict[str, object]:
        return {
            "package_id": self.package_id, "revision": self.revision, "pid": self.pid,
            "state": self.state, "calls": self.calls,
        }

    def start(self, control: RunCancellation) -> None:
        """Fork from the template and wait until the package router is imported."""
        host, child = socket.socketpair()
        try:
            self.pid, self._pidfd = self._template.fork(
                (self.snapshot, str(self._pycache), self._cgroup_root), child.fileno(),
            )
        except BaseException:
            host.close()
            raise
        finally:
            child.close()
        self._connection = Connection(host.detach())
        if self._cgroup_root is not None:
            self._cgroup = self._cgroup_root / f"aichiver-cell-{self.pid}"
        self._supervisor = Thread(target=self._supervise, name=f"package-cell-{self.pid}", daemon=True)
        self._supervisor.start()
        deadline = time.monotonic() + self._startup_timeout
        if control.deadline is not None:
            deadline = min(deadline, control.deadline)
        message = self._read(control, deadline=deadline)
        if message[0] == "error":
            _raise_remote(*message[1:])
        self.state = "idle"

    def run(
        self, invocation: Invocation, environment: object, control: RunCancellation,
        observations: CallObservations,
    ) -> object:
        """Execute one call inside its host transaction and return its result."""
        with self._lock:
            self.calls += 1
            token = self.calls
            self._active = (control, environment)
            self.state = "busy"
        self._wake_supervisor()
        try:
            with environment.operation(invocation, control, self._admit, observations) as context:
                self._scope = RunScope(token, context, control)
                self._pending = True
                self._send(("call", invocation, _call_facts(token, context, invocation)), control)
                result = self._conversation("result", control)
                control.raise_if_cancelled()
                environment.after_call(result)
            return result
        finally:
            self._scope = None
            with self._lock:
                self._active = None
                if self.state == "busy":
                    self.state = "idle"
            self._wake_supervisor()

    def close(self) -> None:
        """Retire the Cell: stop its process tree and release every handle."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.state = "closed"
        failures: list[BaseException] = []
        try:
            self._terminate()
        except BaseException as failure:
            failures.append(failure)
        self._wake_supervisor()
        if self._supervisor is not None:
            self._supervisor.join()
        if self._supervisor_failure is not None:
            failures.append(self._supervisor_failure)
        if self._connection is not None:
            self._connection.close()
        for descriptor in (self._pidfd, self._wake):
            if descriptor is not None:
                os.close(descriptor)
        self._pidfd = None
        try:
            self._remove_cgroup()
        except BaseException as failure:
            failures.append(failure)
        if failures:
            raise BaseExceptionGroup("package Cell cleanup failed", failures)

    def _admit(self, urls: list[str]) -> list[bool]:
        """Ask this Cell's own router to decide a batch of same-package URLs."""
        control = self._active[0]
        self._send(("callback", list(urls)), control)
        return self._conversation("ok", control)

    def _conversation(self, terminal: str, control: RunCancellation) -> object:
        while True:
            message = self._read(control)
            kind = message[0]
            if kind == "service":
                self._serve(message, control)
            elif kind == terminal:
                if terminal == "result":
                    self._pending = False
                return message[1]
            elif kind == "error":
                if len(message) == 3:
                    raise_remote(message)
                # A call's final error record: the Cell has finished the call.
                self._pending = False
                _raise_remote(*message[1:])
            else:
                raise PackageCellCrashed(f"unexpected package response: {kind!r}")

    def _serve(self, message: tuple, control: RunCancellation) -> None:
        _, method, args, kwargs, token = message
        try:
            result = self._scope.call(method, args, kwargs, token)
            control.raise_if_cancelled()
            self._send(("ok", result), control)
        except Exception as failure:
            control.raise_if_cancelled()
            self._send(error_message(failure), control)

    def _read(self, control: RunCancellation, *, deadline: float | None = None) -> object:
        """Wait for the next message.

        During a call the supervisor ends the process on a stop. Startup
        (``deadline`` given) is unsupervised, so it polls the stop itself.
        """
        while True:
            control.raise_if_cancelled()
            timeout = None if deadline is None else min(_POLL_SECONDS, max(0.0, deadline - time.monotonic()))
            readable = select.select([self._connection.fileno(), self._pidfd], [], [], timeout)[0]
            if readable:
                break
            if time.monotonic() >= deadline:
                raise PackageCallTimedOut("package process startup deadline expired")
        if self._connection.fileno() in readable:
            try:
                return receive(self._connection)
            except (EOFError, OSError) as exc:
                control.raise_if_cancelled()
                raise PackageCellCrashed("package connection ended before its result") from exc
        control.raise_if_cancelled()
        raise PackageCellCrashed("package process exited before its result")

    def _send(self, message: object, control: RunCancellation) -> None:
        control.raise_if_cancelled()
        try:
            send(self._connection, message)
        except (EOFError, OSError) as exc:
            control.raise_if_cancelled()
            raise PackageCellCrashed("package connection ended before its result") from exc

    def _supervise(self) -> None:
        """Interrupt the running call when it is stopped, expires or loses its process."""
        try:
            while True:
                with self._lock:
                    active = self._active
                    if self._closed and active is None:
                        return
                watched = [self._wake] if self._exited else [self._wake, self._pidfd]
                readable = select.select(watched, [], [], None if active is None else _POLL_SECONDS)[0]
                if self._wake in readable:
                    try:
                        os.eventfd_read(self._wake)
                    except BlockingIOError:
                        pass
                if not self._exited and self._pidfd in readable:
                    with self._lock:
                        self._exited = True
                    if active is not None:
                        active[0].stop(PackageCellCrashed("package process exited during a call"))
                if active is None:
                    if self._exited:
                        return
                    continue
                control, environment = active
                if control.stop_if_expired():
                    self._terminate()
                    # A driver cancellation can race with a query starting. Keep
                    # interrupting the host operation until the call unwinds.
                    environment.cancel()
        except BaseException as failure:
            self._supervisor_failure = failure

    def _wake_supervisor(self) -> None:
        try:
            os.eventfd_write(self._wake, 1)
        except OSError:
            pass

    def _terminate(self) -> None:
        """SIGTERM the process group, then SIGKILL it; later calls do nothing."""
        with self._lock:
            if self._terminated or self._pidfd is None:
                return
            self._terminated = True
        self._signal(signal.SIGTERM)
        exited = _wait_readable(self._pidfd, self._shutdown_timeout)
        if self._cgroup is not None:
            try:
                (self._cgroup / "cgroup.kill").write_text("1", encoding="ascii")
            except FileNotFoundError:
                pass
        self._signal(signal.SIGKILL)
        if not exited and not _wait_readable(self._pidfd, self._shutdown_timeout):
            raise PackageCellCrashed("package process did not exit after SIGKILL")
        with self._lock:
            self._exited = True

    def _signal(self, signum: int) -> None:
        try:
            signal.pidfd_send_signal(self._pidfd, signum)
        except ProcessLookupError:
            pass
        try:
            os.killpg(self.pid, signum)
        except (ProcessLookupError, PermissionError):
            pass

    def _remove_cgroup(self) -> None:
        if self._cgroup is None:
            return
        deadline = time.monotonic() + self._shutdown_timeout
        while self._cgroup.exists():
            try:
                self._cgroup.rmdir()
            except FileNotFoundError:
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)


def cell_main(fd: int, snapshot: RuntimeSnapshot, pycache: str, cgroup_root: Path | None) -> None:
    """Cell process main: import one package source, then run calls in order."""
    connection = Connection(fd)
    try:
        os.setsid()
        _join_cgroup(cgroup_root)
        sys.pycache_prefix = pycache
        client = RpcClient(connection)
        bind_client(client)
        loader = PackageLoader(snapshot)
        client.callback = loader.admit
        send(connection, ("ready", os.getpid()))
        while True:
            try:
                _, invocation, facts = receive(connection)
            except (EOFError, OSError):
                return
            call = Call(**facts)
            client.active = call.token
            with bind_call(call):
                try:
                    reply = ("result", loader.invoke(invocation))
                except BaseException as failure:
                    reply = ("error", *_error_record(failure))
            with client.lock:
                client.active = None
                send(connection, reply)
    except BaseException as failure:
        try:
            send(connection, ("error", *_error_record(failure)))
        except BaseException:
            pass
    finally:
        bind_client(None)
        connection.close()


def _call_facts(token: int, context: object, invocation: Invocation) -> dict[str, object]:
    return {
        "token": token, "package_id": invocation.package_id,
        "scratch": context.scratch, "resources": context.resources,
        "deadline": invocation.deadline,
    }


def _wait_readable(descriptor: int, timeout: float) -> bool:
    return bool(select.select([descriptor], [], [], timeout)[0])


def _current_cgroup() -> Path | None:
    """Use the process's existing cgroup delegation when the OS provides it."""
    try:
        membership = Path("/proc/self/cgroup").read_text(encoding="ascii")
        name = next(line[3:] for line in membership.splitlines() if line.startswith("0::"))
        mount = Path("/sys/fs/cgroup")
        root = (mount / name.lstrip("/")).resolve()
        if root.is_relative_to(mount) and (root / "cgroup.controllers").is_file():
            return root
    except (OSError, StopIteration):
        pass
    return None


def _join_cgroup(root: Path | None) -> None:
    if root is None:
        return
    path = root / f"aichiver-cell-{os.getpid()}"
    try:
        path.mkdir()
    except OSError:
        # Most local/container deployments provide only a read-only controller.
        return
    try:
        (path / "cgroup.procs").write_text(str(os.getpid()), encoding="ascii")
    except OSError:
        path.rmdir()


def _error_record(failure: BaseException) -> tuple[str, str, str, str]:
    if isinstance(failure, PackageCallTimedOut):
        category = "timeout"
    elif isinstance(failure, PackageContractError):
        category = "contract"
    else:
        category = "execution"
    try:
        message = str(failure)
    except BaseException:
        message = "unprintable exception"
    return (
        category,
        type(failure).__name__,
        message[-_MESSAGE_LIMIT:],
        "".join(traceback.format_exception(failure))[-_TRACEBACK_LIMIT:],
    )


def _raise_remote(category: str, kind: str, message: str, remote: str) -> None:
    text = f"{kind}: {message}"
    if category == "contract":
        raise PackageContractError(text)
    if category == "timeout":
        raise PackageCallTimedOut(text)
    raise PackageCallFailed(kind, message, remote)


__all__ = ["CURRENT_CANCELLATION", "Cell", "RunCancellation", "cell_main"]
