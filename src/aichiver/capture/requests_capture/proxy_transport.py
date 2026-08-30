"""Target-pinned transport through a fixed loopback proxy."""

from __future__ import annotations

from ipaddress import IPv4Address, IPv6Address, ip_address
import socket
import ssl

import httpcore
import httpx

from aichiver.capture.network_policy import (
    NetworkTargetBlocked,
    resolve_pinned_public_http_target,
)

from .response_stream import (
    _NetworkCancellation,
    _OwnedCoreResponseStream,
    _SocketNetworkStream,
    _map_httpcore_exceptions,
    _numeric_peer_address,
    _raise_core_connect_error,
)


class _PinnedServerNameSslContext:
    """Keep the original hostname for TLS after proxy target pinning."""

    def __init__(self, context: ssl.SSLContext, server_hostname: str) -> None:
        self._context = context
        self._server_hostname = server_hostname

    def set_alpn_protocols(self, protocols: list[str]) -> None:
        self._context.set_alpn_protocols(protocols)

    def wrap_socket(self, sock: socket.socket, **kwargs: object) -> ssl.SSLSocket:
        kwargs["server_hostname"] = self._server_hostname
        return self._context.wrap_socket(sock, **kwargs)

    def __getattr__(self, name: str) -> object:
        return getattr(self._context, name)


class _FixedLoopbackProxyNetworkBackend(httpcore.NetworkBackend):
    """Connect only to one already-parsed numeric loopback proxy endpoint."""

    def __init__(
        self,
        address: IPv4Address | IPv6Address,
        port: int,
        cancellation: _NetworkCancellation | None = None,
    ) -> None:
        self._address = address
        self._port = port
        self._cancellation = cancellation

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: object = None,
    ) -> httpcore.NetworkStream:
        try:
            requested = ip_address(host.strip("[]"))
        except ValueError as exc:
            raise NetworkTargetBlocked("connection_pin_unavailable") from exc
        if requested != self._address or port != self._port:
            raise NetworkTargetBlocked("connection_pin_unavailable")
        family = socket.AF_INET if requested.version == 4 else socket.AF_INET6
        sockaddr: tuple[object, ...] = (
            (requested.compressed, port)
            if family == socket.AF_INET
            else (requested.compressed, port, 0, 0)
        )
        sock = socket.socket(family, socket.SOCK_STREAM)
        connected = False
        try:
            if self._cancellation is not None:
                self._cancellation.register(sock)
            if local_address is not None:
                local = ip_address(local_address)
                if local.version != requested.version:
                    raise OSError("local address family differs")
                sock.bind(
                    (local.compressed, 0)
                    if family == socket.AF_INET
                    else (local.compressed, 0, 0, 0)
                )
            for option in tuple(socket_options or ()):
                sock.setsockopt(*option)
            sock.settimeout(timeout)
            sock.connect(sockaddr)
            if _numeric_peer_address(sock) != requested:
                raise NetworkTargetBlocked("connection_pin_unavailable")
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
            _raise_core_connect_error(exc)
        finally:
            if not connected:
                if self._cancellation is not None:
                    self._cancellation.discard(sock)
                sock.close()

    def connect_unix_socket(
        self,
        *_args: object,
        **_kwargs: object,
    ) -> httpcore.NetworkStream:
        raise NetworkTargetBlocked("connection_pin_unavailable")


class _PinnedProxyTransport(httpx.BaseTransport):
    """Pin each HTTP(S) target before a fixed loopback HTTP proxy sees it.

    Every initial request and followed redirect gets a fresh all-answers-public
    resolution.  The proxy receives a numeric absolute-form/CONNECT target,
    while the original hostname remains in Host and TLS SNI/certificate
    verification.  SOCKS, hostname-based, non-loopback, and TLS-to-proxy routes
    fail closed instead of delegating a second DNS decision.
    """

    def __init__(self, proxy_url: str, *, trust_env: bool) -> None:
        try:
            proxy = httpx.Proxy(url=proxy_url)
            proxy_host = proxy.url.host
            proxy_port = proxy.url.port
            proxy_address = ip_address(proxy_host.strip("[]"))
        except (TypeError, ValueError) as exc:
            raise NetworkTargetBlocked("connection_pin_unavailable") from exc
        if (
            proxy.url.scheme != "http"
            or not proxy_address.is_loopback
            or not isinstance(proxy_port, int)
            or isinstance(proxy_port, bool)
            or proxy_port <= 0
            or proxy_port > 65535
        ):
            raise NetworkTargetBlocked("connection_pin_unavailable")
        self._proxy = proxy
        self._proxy_address = proxy_address
        self._proxy_port = proxy_port
        self._ssl_context = httpx.create_ssl_context(
            verify=True,
            trust_env=trust_env,
        )
        self._cancellation = _NetworkCancellation()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        target = resolve_pinned_public_http_target(str(request.url))
        request_port = request.url.port or (
            443 if request.url.scheme == "https" else 80
        )
        if (
            target.ascii_host != request.url.host.rstrip(".").casefold()
            or target.port != request_port
        ):
            raise NetworkTargetBlocked("non_public_target")
        address = target.addresses[0]
        numeric_host = (
            f"[{address.compressed}]" if address.version == 6 else address.compressed
        ).encode("ascii")
        headers = list(request.headers.raw)
        if not any(name.lower() == b"host" for name, _value in headers):
            raise NetworkTargetBlocked("connection_pin_unavailable")
        extensions = dict(request.extensions)
        extensions["sni_hostname"] = target.ascii_host
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=numeric_host,
                port=target.port,
                target=request.url.raw_path,
            ),
            headers=headers,
            content=request.stream,
            extensions=extensions,
        )
        proxy_pool = httpcore.HTTPProxy(
            proxy_url=httpcore.URL(
                scheme=self._proxy.url.raw_scheme,
                host=self._proxy.url.raw_host,
                port=self._proxy.url.port,
                target=self._proxy.url.raw_path,
            ),
            proxy_auth=self._proxy.raw_auth,
            proxy_headers=self._proxy.headers.raw,
            ssl_context=_PinnedServerNameSslContext(
                self._ssl_context,
                target.ascii_host,
            ),
            network_backend=_FixedLoopbackProxyNetworkBackend(
                self._proxy_address,
                self._proxy_port,
                self._cancellation,
            ),
            retries=0,
        )
        try:
            with _map_httpcore_exceptions():
                core_response = proxy_pool.handle_request(core_request)
        except BaseException:
            proxy_pool.close()
            raise
        return httpx.Response(
            status_code=core_response.status,
            headers=core_response.headers,
            stream=_OwnedCoreResponseStream(core_response, proxy_pool),
            extensions=core_response.extensions,
        )

    def close(self) -> None:
        return None

    def cancel_active(self) -> None:
        self._cancellation.cancel()
