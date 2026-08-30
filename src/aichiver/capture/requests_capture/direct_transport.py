"""DNS-pinned direct HTTP transport."""

from __future__ import annotations

import socket
from ipaddress import ip_address
import time

import httpcore
import httpx

from aichiver.capture.network_policy import (
    NetworkTargetBlocked,
    resolve_pinned_public_http_target,
)

from .response_stream import (
    _CoreResponseStream,
    _NetworkCancellation,
    _SocketNetworkStream,
    _map_httpcore_exceptions,
    _numeric_peer_address,
    _raise_core_connect_error,
)


class _PinnedDirectNetworkBackend(httpcore.NetworkBackend):
    """Resolve and connect at one boundary without a second DNS lookup.

    httpcore still owns HTTP, TLS, SNI, and certificate verification.  This
    backend replaces only ``connect_tcp``: it obtains a fresh host-owned
    public-target observation for each actual socket creation, connects to one
    of those exact numeric addresses, and verifies the peer address before the
    stream is returned.
    """

    def __init__(self, cancellation: _NetworkCancellation | None = None) -> None:
        self._cancellation = cancellation

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: object = None,
    ) -> httpcore.NetworkStream:
        target = resolve_pinned_public_http_target(_origin_url(host, port))
        if target.ascii_host != host.rstrip(".").casefold() or target.port != port:
            raise NetworkTargetBlocked("non_public_target")
        options = tuple(socket_options or ())
        last_error: OSError | None = None
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        for address in target.addresses:
            family = socket.AF_INET if address.version == 4 else socket.AF_INET6
            sockaddr: tuple[object, ...] = (
                (address.compressed, port)
                if family == socket.AF_INET
                else (address.compressed, port, 0, 0)
            )
            sock = socket.socket(family, socket.SOCK_STREAM)
            connected = False
            try:
                if self._cancellation is not None:
                    self._cancellation.register(sock)
                if local_address is not None:
                    local = ip_address(local_address)
                    if local.version != address.version:
                        raise OSError("local address family differs")
                    sock.bind(
                        (local.compressed, 0)
                        if family == socket.AF_INET
                        else (local.compressed, 0, 0, 0)
                    )
                for option in options:
                    sock.setsockopt(*option)
                remaining = (
                    None if deadline is None else max(0.0, deadline - time.monotonic())
                )
                if remaining == 0.0:
                    raise socket.timeout("HTTP connect deadline elapsed")
                sock.settimeout(remaining)
                sock.connect(sockaddr)
                peer = _numeric_peer_address(sock)
                if peer != address:
                    raise NetworkTargetBlocked("non_public_target")
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                connected = True
                return _SocketNetworkStream(
                    sock,
                    self._cancellation,
                    register=False,
                )
            except NetworkTargetBlocked:
                raise
            except OSError as exc:
                last_error = exc
            finally:
                if not connected:
                    if self._cancellation is not None:
                        self._cancellation.discard(sock)
                    sock.close()
        if last_error is not None:
            _raise_core_connect_error(last_error)
        raise NetworkTargetBlocked("dns_resolution_failed")

    def connect_unix_socket(
        self, *_args: object, **_kwargs: object
    ) -> httpcore.NetworkStream:
        raise NetworkTargetBlocked("non_public_target")


class _PinnedDirectTransport(httpx.BaseTransport):
    def __init__(self, *, trust_env: bool = True) -> None:
        self._cancellation = _NetworkCancellation()
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(
                verify=True,
                trust_env=trust_env,
            ),
            network_backend=_PinnedDirectNetworkBackend(self._cancellation),
            retries=0,
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        with _map_httpcore_exceptions():
            core_response = self._pool.handle_request(core_request)
        return httpx.Response(
            status_code=core_response.status,
            headers=core_response.headers,
            stream=_CoreResponseStream(core_response),
            extensions=core_response.extensions,
        )

    def close(self) -> None:
        self._pool.close()

    def cancel_active(self) -> None:
        self._cancellation.cancel()


def _origin_url(host: str, port: int) -> str:
    bracketed = f"[{host}]" if ":" in host else host
    scheme = "https" if port == 443 else "http"
    return f"{scheme}://{bracketed}:{port}/"
