"""Multiplexed RPC for trusted package processes.

Each message identifies its invocation, task and request. The reader only
routes messages; blocking host work never occupies the Cell's event loop.
Synchronous entrypoints and async entrypoints use the same host implementations.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field, replace
from io import BytesIO
from multiprocessing.connection import Connection
from pathlib import Path
import pickle
from itertools import count
from threading import RLock
import traceback
from types import MappingProxyType
from typing import NoReturn


def _restore_mapping_proxy(value: dict[object, object]) -> MappingProxyType:
    return MappingProxyType(value)


def _reduce_mapping_proxy(value: MappingProxyType) -> tuple[object, tuple[object, ...]]:
    return _restore_mapping_proxy, (dict(value),)


def encode(value: object) -> bytes:
    """Serialize a complete trusted message once, including immutable SDK maps."""
    stream = BytesIO()
    pickler = pickle.Pickler(stream, protocol=pickle.HIGHEST_PROTOCOL)
    pickler.dispatch_table = {MappingProxyType: _reduce_mapping_proxy}
    pickler.dump(value)
    return stream.getvalue()


def decode(payload: bytes) -> object:
    return pickle.loads(payload)


def send(connection: Connection, message: object) -> None:
    try:
        payload = encode(message)
    except Exception:
        # A package-local exception class or exception state can be unpicklable.
        # Still deliver its diagnostic instead of abandoning the peer's wait.
        if not isinstance(message, tuple) or not message or message[0] != "error":
            raise
        failure = message[1]
        payload = encode((
            "error", RuntimeError(f"{type(failure).__name__}: {failure}"), message[2],
        ))
    connection.send_bytes(payload)


def receive(connection: Connection) -> object:
    return decode(connection.recv_bytes())


def error_message(failure: BaseException) -> tuple[str, BaseException, str]:
    remote_traceback = "".join(traceback.format_exception(failure))
    # Package modules exist only in their Cell. Preserve the diagnostic using
    # an importable exception so the host can decode a callback failure.
    if type(failure).__module__.startswith("_aichiver_package"):
        failure = RuntimeError(f"{type(failure).__name__}: {failure}")
    try:
        encode(failure)
    except Exception:
        failure = RuntimeError(f"{type(failure).__name__}: {failure}")
    return "error", failure, remote_traceback


def raise_remote(message: tuple[object, ...]) -> NoReturn:
    failure, remote_traceback = message[1:]
    if remote_traceback:
        failure.add_note(f"Remote traceback:\n{remote_traceback}")
    raise failure


@dataclass(frozen=True, slots=True)
class Call:
    """Facts about the package call the current thread is executing."""

    token: int
    package_id: int
    scratch: Path
    resources: Path
    deadline: float | None
    memo: dict[str, object] = field(default_factory=dict)
    lane: int = 0
    allow_task_forks: bool = True


_CALL: ContextVar[Call | None] = ContextVar("site_package_sdk_call", default=None)


def current_call() -> Call:
    call = _CALL.get()
    if call is None:
        raise RuntimeError("SDK functions require an active package call")
    return call


@contextmanager
def bind_call(call: Call) -> Iterator[Call]:
    """Make ``call`` current for SDK functions run in this context."""
    token = _CALL.set(call)
    try:
        yield call
    finally:
        _CALL.reset(token)


class RpcClient:
    """One connection, independent request futures and transaction lanes."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self.lock = RLock()
        self.active: set[int] = set()
        self._ids = count(1)
        self._pending: dict[int, Future] = {}
        self._tasks: dict[asyncio.Task, Call] = {}
        self._children: dict[int, set[asyncio.Task]] = {}
        self._finished: dict[int, list[Future]] = {}

    def send(self, message) -> None:
        with self.lock:
            send(self.connection, message)

    def request(self, kind, call, *args) -> Future:
        with self.lock:
            if call.token not in self.active:
                raise RuntimeError("SDK request belongs to a finished package call")
            identity = next(self._ids)
            future = self._pending[identity] = Future()
            try:
                send(self.connection, (kind, call.token, call.lane, identity, *args))
            except BaseException:
                self._pending.pop(identity)
                raise
            return future

    def resolve(self, identity, message) -> None:
        with self.lock:
            future = self._pending.pop(identity)
        future.set_result(message)

    def fail(self, failure) -> None:
        with self.lock:
            pending, self._pending = self._pending, {}
        for future in pending.values():
            future.set_exception(failure)

    @staticmethod
    def result(message):
        if message[0] == "error":
            raise_remote(message)
        return message[1]

    def call(self, name: str, /, *args: object, **kwargs: object) -> object:
        return self.result(self.request("service", self.task_call(), name, args, kwargs).result())

    async def acall(self, name: str, /, *args: object, **kwargs: object) -> object:
        call = self.task_call()
        future = self.request("service", call, name, args, kwargs)
        try:
            message = await asyncio.shield(asyncio.wrap_future(future))
        except asyncio.CancelledError:
            self.send(("cancel_task", call.token, call.lane))
            await asyncio.shield(asyncio.wrap_future(future))
            raise
        return self.result(message)

    def start_call(self, call):
        self.active.add(call.token)
        self._tasks[asyncio.current_task()] = call
        self._children[call.token] = set()
        self._finished[call.token] = []

    def create_task(self, loop, coroutine, *, context=None):
        context = copy_context() if context is None else context
        task = asyncio.Task(coroutine, loop=loop, context=context)
        call = context.get(_CALL)
        children = None if call is None else self._children.get(call.token)
        if children is not None:
            children.add(task)
            task.add_done_callback(children.discard)
        return task

    def task_call(self):
        try:
            task = asyncio.current_task()
        except RuntimeError:  # Synchronous entrypoints run in a worker thread.
            return current_call()
        if task in self._tasks:
            return self._tasks[task]
        parent = current_call()
        if not parent.allow_task_forks:
            raise RuntimeError("lifecycle and admission SDK work must run sequentially in the entry task")
        call = replace(parent, lane=next(self._ids), memo={})
        _CALL.set(call)
        self._tasks[task] = call
        def finished(done):
            self._tasks.pop(done)
            succeeded = not done.cancelled() and done.exception() is None
            self._finished[call.token].append(self.request("task_end", call, succeeded))
        task.add_done_callback(finished)
        return call

    async def finish_call(self, call):
        try:
            while children := tuple(self._children[call.token]):
                for task in children:
                    task.cancel()
                await asyncio.gather(*children, return_exceptions=True)
            self._children.pop(call.token)
            await asyncio.sleep(0)
            for future in self._finished.pop(call.token):
                self.result(await asyncio.shield(asyncio.wrap_future(future)))
        finally:
            self._tasks.pop(asyncio.current_task())


_client: RpcClient | None = None


def bind_client(client: RpcClient | None) -> None:
    """Bind at Cell startup; clear before closing its connection."""
    global _client
    _client = client


def current_client() -> RpcClient:
    if _client is None:
        raise RuntimeError("SDK functions require an active package call")
    return _client


class RemoteFunction:
    """A host function declared by name; calls run in the current package call."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.__name__ = name.rsplit(".", 1)[-1]

    def __call__(self, *args: object, **kwargs: object) -> object:
        return current_client().call(self.name, *args, **kwargs)

    async def aio(self, *args: object, **kwargs: object) -> object:
        return await current_client().acall(self.name, *args, **kwargs)


def expose(name: str) -> RemoteFunction:
    """Declare a remote function; its implementation is registered by the host."""
    return RemoteFunction(name)


__all__ = [
    "Call", "RpcClient", "bind_call", "bind_client", "current_call", "current_client",
    "decode", "encode", "error_message", "expose", "raise_remote", "receive", "send",
]
