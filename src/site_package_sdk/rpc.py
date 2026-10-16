"""Synchronous RPC for trusted package processes.

Declare an SDK function with ``fetch = expose("http.get")``. Importing that
declaration does no I/O; the package Cell binds the process's client at startup
and the current call around every invocation. Each request names its call, so
the host rejects work from a call that has already finished. One Pipe carries
one request/reply at a time, with admission callbacks handled on the same
calling thread.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from io import BytesIO
from multiprocessing.connection import Connection
from pathlib import Path
import pickle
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


Callback = Callable[[list[str]], list[bool]]


class RpcClient:
    """One process's connection; the lock covers each complete conversation."""

    def __init__(self, connection: Connection, callback: Callback | None = None) -> None:
        self.connection = connection
        self.callback = callback
        self.lock = RLock()
        # The Cell sets the running call's token; work left over from a finished
        # call then fails locally instead of writing into the next conversation.
        self.active: int | None = None

    def call(self, name: str, /, *args: object, **kwargs: object) -> object:
        token = current_call().token
        with self.lock:
            if token != self.active:
                raise RuntimeError("SDK request belongs to a finished package call")
            send(self.connection, ("service", name, args, kwargs, token))
            while True:
                message = receive(self.connection)
                if message[0] == "ok":
                    return message[1]
                if message[0] == "error":
                    raise_remote(message)
                if message[0] != "callback":
                    raise RuntimeError(f"unexpected RPC response: {message[0]!r}")
                try:
                    if self.callback is None:
                        raise RuntimeError("the package Cell has no admission callback")
                    result = self.callback(message[1])
                    send(self.connection, ("ok", result))
                except BaseException as failure:
                    send(self.connection, error_message(failure))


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


def expose(name: str) -> RemoteFunction:
    """Declare a remote function; its implementation is registered by the host."""
    return RemoteFunction(name)


__all__ = [
    "Call", "RpcClient", "bind_call", "bind_client", "current_call", "current_client",
    "decode", "encode", "error_message", "expose", "raise_remote", "receive", "send",
]
