"""httpcore stream adapters and exception translation."""

from __future__ import annotations

from contextlib import contextmanager
from ipaddress import IPv4Address, IPv6Address, ip_address
import select
import socket
import ssl

import httpcore
import httpx
from httpcore import (
    ConnectError as CoreConnectError,
    ConnectTimeout as CoreConnectTimeout,
    ProxyError as CoreProxyError,
    ReadError as CoreReadError,
    ReadTimeout as CoreReadTimeout,
    WriteError as CoreWriteError,
    WriteTimeout as CoreWriteTimeout,
)


class _SocketNetworkStream(httpcore.NetworkStream):
    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        try:
            self._sock.settimeout(timeout)
            return self._sock.recv(max_bytes)
        except socket.timeout as exc:
            raise CoreReadTimeout(exc) from exc
        except OSError as exc:
            raise CoreReadError(exc) from exc

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if not buffer:
            return
        try:
            self._sock.settimeout(timeout)
            self._sock.sendall(buffer)
        except socket.timeout as exc:
            raise CoreWriteTimeout(exc) from exc
        except OSError as exc:
            raise CoreWriteError(exc) from exc

    def close(self) -> None:
        self._sock.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        try:
            self._sock.settimeout(timeout)
            wrapped = ssl_context.wrap_socket(
                self._sock,
                server_hostname=server_hostname,
            )
        except socket.timeout as exc:
            self.close()
            raise CoreConnectTimeout(exc) from exc
        except OSError as exc:
            self.close()
            raise CoreConnectError(exc) from exc
        return _SocketNetworkStream(wrapped)

    def get_extra_info(self, info: str) -> object:
        if info == "ssl_object" and isinstance(self._sock, ssl.SSLSocket):
            return self._sock._sslobj  # type: ignore[attr-defined]
        if info == "client_addr":
            return self._sock.getsockname()
        if info == "server_addr":
            return self._sock.getpeername()
        if info == "socket":
            return self._sock
        if info == "is_readable":
            try:
                readable, _, exceptional = select.select(
                    (self._sock,), (), (self._sock,), 0
                )
            except (OSError, ValueError):
                return True
            return bool(readable or exceptional)
        return None

class _CoreResponseStream(httpx.SyncByteStream):
    def __init__(self, response: httpcore.Response) -> None:
        self._response = response

    def __iter__(self):
        yield from self._response.iter_stream()

    def close(self) -> None:
        self._response.close()

class _OwnedCoreResponseStream(_CoreResponseStream):
    def __init__(
        self,
        response: httpcore.Response,
        owner: httpcore.HTTPProxy,
    ) -> None:
        super().__init__(response)
        self._owner = owner

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._owner.close()

def _numeric_peer_address(sock: socket.socket) -> IPv4Address | IPv6Address:
    raw = str(sock.getpeername()[0]).split("%", 1)[0]
    return ip_address(raw)

def _raise_core_connect_error(exc: OSError) -> None:
    if isinstance(exc, socket.timeout):
        raise CoreConnectTimeout(exc) from exc
    raise CoreConnectError(exc) from exc

@contextmanager
def _map_httpcore_exceptions():
    """Translate httpcore failures at the custom httpx transport boundary."""

    mapping: tuple[tuple[type[BaseException], type[httpx.HTTPError]], ...] = (
        (CoreConnectTimeout, httpx.ConnectTimeout),
        (CoreReadTimeout, httpx.ReadTimeout),
        (CoreWriteTimeout, httpx.WriteTimeout),
        (CoreConnectError, httpx.ConnectError),
        (CoreProxyError, httpx.ProxyError),
        (CoreReadError, httpx.ReadError),
        (CoreWriteError, httpx.WriteError),
    )
    try:
        yield
    except Exception as exc:
        for source, target in mapping:
            if isinstance(exc, source):
                raise target(str(exc)) from exc
        raise
