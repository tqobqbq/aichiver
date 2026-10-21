"""One resident event loop per package, with host-owned task transactions."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from itertools import count
from queue import Empty, Queue
import asyncio
from multiprocessing.connection import Connection
import os
from pathlib import Path
import select
import signal
import socket
import sys
from threading import Event, RLock, Thread
import time
import traceback

from site_package_sdk.rpc import (
    Call, RpcClient, bind_call, bind_client, error_message, raise_remote, receive, send,
)

from aichiver.packages.contracts import (
    CallObservations, CancellationSignal, Invocation, PackageCallCancelled,
    PackageCallFailed, PackageCallTimedOut, PackageCellCrashed, PackageContractError,
    PackageDraining, PackageRevisionChanged, PackageUnavailable,
)
from aichiver.packages.loader import PackageLoader
from aichiver.packages.failures import exception_type_name
from aichiver.packages.rpc import RunScope

_POLL_SECONDS = 0.02
_TRACEBACK_LIMIT = 16_384
_MESSAGE_LIMIT = 4_096
_REMOTE_ERRORS = {
    "timeout": PackageCallTimedOut,
    "contract": PackageContractError,
    "unavailable": PackageUnavailable,
    "draining": PackageDraining,
    "revision_changed": PackageRevisionChanged,
    "cancelled": PackageCallCancelled,
}
CURRENT_CANCELLATION: ContextVar[CancellationSignal | None] = ContextVar(
    "aichiver_package_cancellation", default=None,
)


class RunCancellation:
    """Arbitrate cancellation against stage commits and final completion."""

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
    def commit_scope(self, *, final: bool = True):
        with self._lock:
            self.raise_if_cancelled()
            yield
            if final:
                self._committed = True


@dataclass
class _Lane:
    token: int
    number: int
    invocation: Invocation
    environment: object
    control: RunCancellation
    observations: CallObservations
    queue: Queue = field(default_factory=Queue)
    finished: Event = field(default_factory=Event)
    scope: RunScope | None = None
    stop_sent: float | None = None
    context: object = field(default_factory=copy_context)


class Cell:
    """Multiplex invocation/task messages; each host lane owns one Session."""

    def __init__(self, snapshot, *, template, pycache, startup_timeout, shutdown_timeout,
                 cancellation_grace=0.5):
        self.snapshot = snapshot
        self.package_id = snapshot.package_id
        self.revision = snapshot.revision
        self.pid = None
        self.calls = 0
        self.concurrency = 1
        self.state = "starting"
        self._template, self._pycache = template, pycache
        self._startup_timeout, self._shutdown_timeout = startup_timeout, shutdown_timeout
        self._cancellation_grace = cancellation_grace
        self._connection = self._pidfd = None
        self._wake = os.eventfd(0, os.EFD_CLOEXEC | os.EFD_NONBLOCK)
        self._lock, self._write_lock = RLock(), RLock()
        self._lanes: dict[tuple[int, int], _Lane] = {}
        self._callbacks = count(1)
        self._exited = self._terminated = self._closed = False
        self._cgroup_root = _current_cgroup()
        self._cgroup = None
        self._supervisor = None
        self._supervisor_failure = None

    @property
    def alive(self):
        return self.pid is not None and not (self._exited or self._terminated or self._closed)

    @property
    def reusable(self):
        return self.alive

    def interrupt(self):
        self._wake_supervisor()

    def status(self):
        return {"package_id": self.package_id, "revision": self.revision, "pid": self.pid,
                "state": self.state, "calls": self.calls, "process_url_concurrency": self.concurrency}

    def start(self, control):
        host, child = socket.socketpair()
        try:
            self.pid, self._pidfd = self._template.fork(
                (self.snapshot, str(self._pycache), self._cgroup_root), child.fileno())
        except BaseException:
            host.close()
            raise
        finally:
            child.close()
        self._connection = Connection(host.detach())
        if self._cgroup_root is not None:
            self._cgroup = self._cgroup_root / f"aichiver-cell-{self.pid}"
        deadline = time.monotonic() + self._startup_timeout
        if control.deadline is not None:
            deadline = min(deadline, control.deadline)
        while True:
            control.raise_if_cancelled()
            ready = select.select([self._connection.fileno(), self._pidfd], [], [], _POLL_SECONDS)[0]
            if self._connection.fileno() in ready:
                message = receive(self._connection)
                if message[0] == "error":
                    _raise_remote(*message[1:])
                self.concurrency = message[2]
                break
            if self._pidfd in ready:
                raise PackageCellCrashed("package process exited during startup")
            if time.monotonic() >= deadline:
                raise PackageCallTimedOut("package process startup deadline expired")
        self.state = "idle"
        self._supervisor = Thread(target=self._supervise, name=f"package-cell-{self.pid}", daemon=True)
        self._supervisor.start()

    def run(self, invocation, environment, control, observations):
        with self._lock:
            self.calls += 1
            lane = _Lane(self.calls, 0, invocation, environment, control, observations)
            self._lanes[lane.token, 0] = lane
            self.state = "busy"
        self._wake_supervisor()
        terminal = False
        try:
            with environment.operation(invocation, control, lambda urls: self._admit(lane, urls), observations) as context:
                lane.scope = RunScope(lane.token, context, control)
                try:
                    self._send(("call", invocation, _call_facts(lane.token, context, invocation)))
                    message = self._conversation(lane, "result")
                    terminal = True
                    control.raise_if_cancelled()
                    if message[0] == "error":
                        _raise_remote(*message[1:])
                    result = message[1]
                    updated = environment.after_call(result)
                    if updated is not None:
                        result = updated
                finally:
                    if not terminal and self.alive:
                        # Host failures cannot leave a script using a closed scope.
                        control.stop(PackageCallCancelled("host call ended before its script"))
                        self._send(("cancel", lane.token))
                        self._terminate()
                    # Join before closing the parent's scratch and shared receipts.
                    with self._lock:
                        children = [value for (token, number), value in self._lanes.items()
                                    if token == lane.token and number]
                    for child in children:
                        child.control.stop(PackageCallCancelled("parent call finished"))
                        child.queue.put(("abandon",))
                        child.finished.wait()
            return result
        finally:
            try:
                self._send(("complete", lane.token))
            finally:
                with self._lock:
                    self._lanes.pop((lane.token, 0), None)
                    if self.alive:
                        self.state = "busy" if self._lanes else "idle"
                lane.finished.set()
                self._wake_supervisor()

    def _conversation(self, lane, terminal):
        while True:
            try:
                message = lane.queue.get(timeout=_POLL_SECONDS)
            except Empty:
                if not self.alive:
                    lane.control.raise_if_cancelled()
                    raise PackageCellCrashed("package process ended before its result")
                continue
            if message[0] == "service":
                self._serve(lane, message)
            elif message[0] in {terminal, "error"}:
                return message
            elif message[0] == "abandon":
                lane.control.raise_if_cancelled()
                raise PackageCallCancelled("task abandoned")
            else:
                raise PackageCellCrashed(f"unexpected task message: {message[0]!r}")

    def _serve(self, lane, message):
        _, identity, method, args, kwargs = message
        lane.observations.sdk_calls[method] += 1
        try:
            result = lane.scope.call(method, args, kwargs, lane.token)
            lane.control.raise_if_cancelled()
            reply = ("ok", result)
        except Exception as failure:
            reply = error_message(failure)
        self._send(("reply", identity, reply))

    def _admit(self, lane, urls):
        identity = next(self._callbacks)
        facts = _call_facts(lane.token, lane.scope.context, lane.invocation)
        facts["lane"] = lane.number
        facts["allow_task_forks"] = False
        self._send(("callback", identity, facts, list(urls)))
        message = self._conversation(lane, "callback_result")
        lane.control.raise_if_cancelled()
        if message[1] != identity:
            raise PackageCellCrashed("admission reply belongs to another callback")
        reply = message[2]
        if reply[0] == "error":
            raise_remote(reply)
        return reply[1]

    def _dispatch(self, message):
        kind, token, number, *rest = message
        with self._lock:
            root = self._lanes.get((token, 0))
            lane = self._lanes.get((token, number))
            if root is None:
                if kind in {"service", "task_end"}:
                    self._send(("reply", rest[0], error_message(PackageCallCancelled("package call has finished"))))
                return
            if kind == "cancel_task":
                if lane is not None:
                    lane.control.stop(PackageCallCancelled("script task cancelled"))
                return
            if lane is None:
                if kind == "task_end":
                    self._send(("reply", rest[0], ("ok", None)))
                    return
                control = RunCancellation(root.control)
                control.deadline = root.control.deadline
                lane = _Lane(token, number, root.invocation, root.environment.fork(), control,
                             CallObservations(), context=root.context.copy())
                self._lanes[token, number] = lane
                Thread(target=lane.context.run, args=(self._run_lane, lane, root),
                       name=f"package-task-{token}-{number}", daemon=True).start()
            lane.queue.put((kind, *rest))

    def _run_lane(self, lane, root):
        cancellation_token = CURRENT_CANCELLATION.set(lane.control)
        finish_id = None
        failure = None
        try:
            with lane.environment.operation(lane.invocation, lane.control,
                    lambda urls: self._admit(lane, urls), lane.observations) as context:
                lane.scope = RunScope(lane.token, context, lane.control)
                message = self._conversation(lane, "task_end")
                finish_id, succeeded = message[1:]
                if not succeeded:
                    raise PackageCallCancelled("script task did not complete")
        except BaseException as exc:
            failure = exc
        finally:
            try:
                try:
                    root.environment.join(lane.environment, lane.observations, root.observations)
                except BaseException as exc:
                    failure = exc
                # A cancelled lane may exit before its task_end arrives. Keep the
                # mailbox until the script acknowledges, or the Cell is terminated.
                while finish_id is None and self.alive:
                    try:
                        message = lane.queue.get(timeout=_POLL_SECONDS)
                    except Empty:
                        if root.control.is_set():
                            break
                        continue
                    if message[0] == "task_end":
                        finish_id = message[1]
                    elif message[0] == "service":
                        self._send(("reply", message[1], error_message(failure)))
                    elif message[0] == "abandon":
                        break
                if finish_id is not None:
                    reply = ("ok", None) if failure is None or isinstance(failure, PackageCallCancelled) else error_message(failure)
                    self._send(("reply", finish_id, reply))
            finally:
                with self._lock:
                    self._lanes.pop((lane.token, lane.number), None)
                lane.finished.set()
                CURRENT_CANCELLATION.reset(cancellation_token)

    def _send(self, message):
        with self._write_lock:
            if self._terminated or self._closed or self._exited:
                return
            try:
                send(self._connection, message)
            except (EOFError, OSError) as exc:
                raise PackageCellCrashed("package connection ended") from exc

    def _supervise(self):
        try:
            while not self._closed:
                watched = [self._wake] if self._exited else [self._wake, self._pidfd, self._connection.fileno()]
                # Deadlines need polling only while a call runs; an idle Cell sleeps.
                ready = select.select(watched, [], [], _POLL_SECONDS if self._lanes else None)[0]
                if self._wake in ready:
                    os.eventfd_read(self._wake)
                if not self._exited and self._connection.fileno() in ready:
                    try:
                        self._dispatch(receive(self._connection))
                    except (EOFError, OSError):
                        self._exited = True
                if self._pidfd in ready:
                    self._exited = True
                with self._lock:
                    lanes = tuple(self._lanes.values())
                for lane in lanes:
                    if self._exited:
                        lane.control.stop(PackageCellCrashed("package process exited during a call"))
                    if lane.control.stop_if_expired():
                        lane.environment.cancel()
                        if lane.number == 0 and not self._exited:
                            if lane.stop_sent is None:
                                lane.stop_sent = time.monotonic()
                                self._send(("cancel", lane.token))
                            elif time.monotonic() - lane.stop_sent >= self._cancellation_grace:
                                for peer in lanes:
                                    peer.control.stop(PackageCallCancelled("shared Cell restarted after unresponsive cancellation"))
                                self._terminate()
                if self._exited and not lanes:
                    return
        except BaseException as failure:
            self._supervisor_failure = failure
            self._terminate()

    def _wake_supervisor(self):
        try:
            os.eventfd_write(self._wake, 1)
        except OSError:
            pass

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.state = "closed"
        self._terminate()
        self._wake_supervisor()
        if self._supervisor is not None:
            self._supervisor.join()
        if self._connection is not None:
            self._connection.close()
        for descriptor in (self._pidfd, self._wake):
            if descriptor is not None:
                os.close(descriptor)
        self._pidfd = None
        self._remove_cgroup()
        if self._supervisor_failure is not None:
            raise self._supervisor_failure

    def _terminate(self):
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


def cell_main(fd, snapshot, pycache, cgroup_root):
    connection = Connection(fd)
    try:
        os.setsid()
        _join_cgroup(cgroup_root)
        sys.pycache_prefix = pycache
        loader = PackageLoader(snapshot)
        send(connection, ("ready", os.getpid(), loader.concurrency))
        asyncio.run(_cell_loop(connection, loader))
    except BaseException as failure:
        try:
            send(connection, ("error", *_error_record(failure)))
        except BaseException:
            pass
    finally:
        bind_client(None)
        connection.close()


async def _cell_loop(connection, loader):
    loop = asyncio.get_running_loop()
    client = RpcClient(connection)
    loop.set_task_factory(client.create_task)
    bind_client(client)
    tasks: dict[int, set[asyncio.Task]] = {}
    closed = asyncio.Event()

    def start(token, coroutine):
        group = tasks.setdefault(token, set())
        task = asyncio.create_task(coroutine)
        group.add(task)
        def finished(done):
            group.discard(done)
            if not group:
                tasks.pop(token, None)
        task.add_done_callback(finished)

    async def invoke(invocation, facts):
        call = Call(**facts)
        client.start_call(call)
        with bind_call(call):
            try:
                result = await loader.invoke(invocation)
                reply = ("result", result)
            except asyncio.CancelledError:
                reply = ("error", *_error_record(PackageCallCancelled("script task cancelled")))
            except BaseException as failure:
                reply = ("error", *_error_record(failure))
            try:
                await client.finish_call(call)
            except BaseException as failure:
                reply = ("error", *_error_record(failure))
            try:
                client.send((reply[0], call.token, 0, *reply[1:]))
            except Exception as failure:
                client.send(("error", call.token, 0, *_error_record(failure)))

    async def callback(identity, facts, urls):
        call = Call(**facts)
        task = asyncio.current_task()
        client._tasks[task] = call
        with bind_call(call):
            try:
                reply = ("ok", await loader.admit(urls))
            except BaseException as failure:
                reply = error_message(failure)
            finally:
                client._tasks.pop(task, None)
        client.send(("callback_result", call.token, call.lane, identity, reply))

    def dispatch(message):
        kind = message[0]
        if kind == "call":
            _, invocation, facts = message
            start(facts["token"], invoke(invocation, facts))
        elif kind == "cancel":
            for task in tuple(tasks.get(message[1], ())):
                task.cancel()
        elif kind == "callback":
            start(message[2]["token"], callback(*message[1:]))
        elif kind == "complete":
            client.active.discard(message[1])

    def reader():
        try:
            while True:
                message = receive(connection)
                if message[0] == "reply":
                    client.resolve(*message[1:])
                else:
                    loop.call_soon_threadsafe(dispatch, message)
        except (EOFError, OSError) as failure:
            client.fail(failure)
            loop.call_soon_threadsafe(closed.set)

    Thread(target=reader, name="package-rpc-reader", daemon=True).start()
    await closed.wait()
    for group in tasks.values():
        for task in group:
            task.cancel()


def _call_facts(token: int, context: object, invocation: Invocation) -> dict[str, object]:
    return {
        "token": token, "package_id": invocation.package_id,
        "scratch": context.scratch, "resources": context.resources,
        "deadline": invocation.deadline,
        "allow_task_forks": invocation.entry not in {"lifecycle", "admission"},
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
    category = next((
        name for name, error in _REMOTE_ERRORS.items() if isinstance(failure, error)
    ), "execution")
    try:
        message = str(failure)
    except BaseException:
        message = "unprintable exception"
    return (
        category,
        exception_type_name(failure),
        message[-_MESSAGE_LIMIT:],
        "".join(traceback.format_exception(failure))[-_TRACEBACK_LIMIT:],
    )


def _raise_remote(category: str, kind: str, message: str, remote: str) -> None:
    error = _REMOTE_ERRORS.get(category)
    if error is not None:
        raise error(f"{kind}: {message}")
    raise PackageCallFailed(kind, message, remote)


__all__ = ["CURRENT_CANCELLATION", "Cell", "RunCancellation", "cell_main"]
