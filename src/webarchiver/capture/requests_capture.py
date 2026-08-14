from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from ipaddress import IPv4Address, IPv6Address, ip_address
import socket
import ssl
import select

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

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.proxy_context import (
    current_capture_cookies,
    current_capture_proxy,
    current_capture_user_agent,
)
from webarchiver.http_content_type import normalize_request_content_type_header
from webarchiver.capture.network_policy import (
    NetworkTargetBlocked,
    PublicHttpTarget,
    resolve_public_http_target,
)
from webarchiver.settings import get_settings
from webarchiver.url_identity import canonical_wire_url


_REDIRECT_URLS_MAX_ITEMS = 20


class _PinnedDirectNetworkBackend(httpcore.NetworkBackend):
    """Resolve and connect at one boundary without a second DNS lookup.

    httpcore still owns HTTP, TLS, SNI, and certificate verification.  This
    backend replaces only ``connect_tcp``: it obtains a fresh host-owned
    public-target observation for each actual socket creation, connects to one
    of those exact numeric addresses, and verifies the peer address before the
    stream is returned.
    """

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: object = None,
    ) -> httpcore.NetworkStream:
        target = resolve_public_http_target(_origin_url(host, port))
        if target.ascii_host != host.rstrip(".").casefold() or target.port != port:
            raise NetworkTargetBlocked("non_public_target")
        options = tuple(socket_options or ())
        last_error: OSError | None = None
        for address in target.addresses:
            family = socket.AF_INET if address.version == 4 else socket.AF_INET6
            sockaddr: tuple[object, ...] = (
                (address.compressed, port)
                if family == socket.AF_INET
                else (address.compressed, port, 0, 0)
            )
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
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
                sock.settimeout(timeout)
                sock.connect(sockaddr)
                peer = _numeric_peer_address(sock)
                if peer != address:
                    raise NetworkTargetBlocked("non_public_target")
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                return _SocketNetworkStream(sock)
            except NetworkTargetBlocked:
                sock.close()
                raise
            except OSError as exc:
                last_error = exc
                sock.close()
        if last_error is not None:
            _raise_core_connect_error(last_error)
        raise NetworkTargetBlocked("dns_resolution_failed")

    def connect_unix_socket(self, *_args: object, **_kwargs: object) -> httpcore.NetworkStream:
        raise NetworkTargetBlocked("non_public_target")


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


class _PinnedDirectTransport(httpx.BaseTransport):
    def __init__(self) -> None:
        self._pool = httpcore.ConnectionPool(
            network_backend=_PinnedDirectNetworkBackend(),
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
    ) -> None:
        self._address = address
        self._port = port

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
        try:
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
            return _SocketNetworkStream(sock)
        except NetworkTargetBlocked:
            sock.close()
            raise
        except OSError as exc:
            sock.close()
            _raise_core_connect_error(exc)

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

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        target = resolve_public_http_target(str(request.url))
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


def _origin_url(host: str, port: int) -> str:
    bracketed = f"[{host}]" if ":" in host else host
    scheme = "https" if port == 443 else "http"
    return f"{scheme}://{bracketed}:{port}/"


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


def request_url(
    url: str,
    *,
    method: str = "get",
    request_body: bytes | None = None,
    request_content_type: str | None = None,
    cookies: httpx.Cookies | None = None,
    proxy: str | None = None,
    user_agent: str | None = None,
    trust_env: bool = True,
    ignore_capture_proxy: bool = False,
    url_validator: Callable[[str], None] | None = None,
    initial_headers_only: bool = False,
    pin_direct_connections: bool = False,
    pin_proxy_target_connections: bool = False,
    **request_kwargs: object,
) -> CaptureResult:
    """Capture a GET or POST with the shared httpx session behavior."""

    normalized_method = method.strip().upper()
    if normalized_method not in {"GET", "POST"}:
        raise ValueError(f"unsupported request method: {method}")
    if type(initial_headers_only) is not bool:
        raise TypeError("initial_headers_only must be a bool")
    if type(pin_direct_connections) is not bool:
        raise TypeError("pin_direct_connections must be a bool")
    if type(pin_proxy_target_connections) is not bool:
        raise TypeError("pin_proxy_target_connections must be a bool")
    if pin_direct_connections and pin_proxy_target_connections:
        raise ValueError("direct and proxy connection pinning are mutually exclusive")
    if initial_headers_only and normalized_method != "GET":
        raise ValueError("initial_headers_only is supported only for GET capture")

    settings = get_settings()
    client_kwargs: dict[str, object] = {
        "timeout": settings.default_request_timeout_seconds,
        "trust_env": trust_env,
        # POST redirects are returned to the caller for explicit policy.
        # Automatic 301/302/303/307/308 handling can issue a second write or
        # leak an Idempotency-Key to another origin.
        "follow_redirects": normalized_method == "GET",
    }
    raw_header_names: tuple[str, ...] = ()
    request_number = 0
    if url_validator is not None or initial_headers_only:
        # httpx runs request hooks for the initial request and for every
        # automatically followed GET redirect. This keeps the policy check at
        # the last application boundary before each network hop.
        def guard_request(request: httpx.Request) -> None:
            nonlocal request_number
            if initial_headers_only and request_number > 0:
                for name in raw_header_names:
                    try:
                        del request.headers[name]
                    except KeyError:
                        pass
            request_number += 1
            if url_validator is not None:
                url_validator(str(request.url))

        client_kwargs["event_hooks"] = {
            "request": [guard_request]
        }
    proxy_url = None if ignore_capture_proxy else proxy or current_capture_proxy()
    if pin_direct_connections and proxy_url is not None:
        raise ValueError("direct connection pinning is unavailable through a proxy")
    if pin_proxy_target_connections and proxy_url is None:
        raise ValueError("proxy target pinning requires an explicit proxy")
    if proxy_url:
        if pin_proxy_target_connections:
            client_kwargs["transport"] = _PinnedProxyTransport(
                proxy_url,
                trust_env=trust_env,
            )
        else:
            client_kwargs["proxy"] = proxy_url
    elif pin_direct_connections:
        # The custom backend validates and connects each newly created socket
        # to one exact public DNS answer.  Redirects reuse this transport but
        # still create independently validated connections per origin.
        client_kwargs["transport"] = _PinnedDirectTransport()
    if cookies is None:
        cookies = current_capture_cookies()
    if cookies is not None:
        client_kwargs["cookies"] = cookies

    raw_headers = request_kwargs.pop("headers", None)
    if raw_headers is None:
        headers: dict[str, str] = {}
    elif isinstance(raw_headers, dict):
        headers = {str(name): str(value) for name, value in raw_headers.items()}
    else:
        raise TypeError("headers must be a mapping")
    raw_header_names = tuple(headers)

    agent = user_agent or current_capture_user_agent()
    if agent and not _has_header(headers, "user-agent"):
        headers["User-Agent"] = agent
    if normalized_method == "POST":
        if "content" in request_kwargs:
            raise TypeError("use request_body instead of content for POST capture")
        request_kwargs["content"] = request_body or b""
        headers = _normalize_post_content_type(headers, request_content_type)
    elif request_body not in (None, b""):
        raise ValueError("GET capture cannot include a request body")
    elif request_content_type not in (None, "") or _has_header(headers, "content-type"):
        raise ValueError("GET capture cannot include a request content type")

    with httpx.Client(**client_kwargs) as client:
        if normalized_method == "GET":
            response = client.get(
                url,
                headers=headers or None,
                **request_kwargs,
            )
        else:
            response = client.request(
                normalized_method,
                url,
                headers=headers or None,
                **request_kwargs,
            )
        result_cookies = cookie_jar_to_list(client.cookies)

    content_type = response.headers.get("content-type")
    text = response.text if _is_textual_content_type(content_type) else None
    metadata: dict[str, object] = {"headers": dict(response.headers)}
    redirect_urls = _canonical_redirect_urls(response)
    if redirect_urls:
        metadata["redirect_urls"] = redirect_urls
    if result_cookies:
        metadata["cookies"] = result_cookies
    return CaptureResult(
        request_url=url,
        final_url=str(response.url),
        status_code=response.status_code,
        content_type=content_type,
        html=text,
        raw_bytes=response.content,
        text_content=text,
        metadata=metadata,
    )


def fetch_url(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    cookies: httpx.Cookies | None = None,
    proxy: str | None = None,
    user_agent: str | None = None,
    trust_env: bool = True,
    ignore_capture_proxy: bool = False,
    url_validator: Callable[[str], None] | None = None,
    initial_headers_only: bool = False,
    pin_direct_connections: bool = False,
    pin_proxy_target_connections: bool = False,
) -> CaptureResult:
    """Capture one GET request with the shared httpx policy."""

    kwargs: dict[str, object] = {
        "method": "get",
        "headers": headers,
        "cookies": cookies,
        "proxy": proxy,
        "user_agent": user_agent,
        "trust_env": trust_env,
        "ignore_capture_proxy": ignore_capture_proxy,
        "url_validator": url_validator,
    }
    if initial_headers_only:
        kwargs["initial_headers_only"] = True
    if pin_direct_connections:
        kwargs["pin_direct_connections"] = True
    if pin_proxy_target_connections:
        kwargs["pin_proxy_target_connections"] = True
    return request_url(url, **kwargs)


def _canonical_redirect_urls(response: httpx.Response) -> list[str]:
    """Return only canonical targets that were actually followed."""

    urls: list[str] = []
    history = getattr(response, "history", ())
    if not isinstance(history, (list, tuple)):
        return urls
    if not history:
        return urls
    # The first history request is the caller's input.  Each later history
    # request and the final response request is an actual followed target.
    followed = [*history[1:], response][:_REDIRECT_URLS_MAX_ITEMS]
    for item in followed:
        try:
            candidate = canonical_wire_url(str(item.request.url))
        except (AttributeError, ValueError):
            continue
        if candidate not in urls:
            urls.append(candidate)
    return urls


def _normalize_post_content_type(
    headers: dict[str, str],
    request_content_type: object,
) -> dict[str, str]:
    explicit = None
    if request_content_type not in (None, ""):
        explicit = normalize_request_content_type_header(request_content_type)
        if explicit is None:
            raise ValueError("invalid Content-Type for POST request")

    header_values = [
        value
        for name, value in headers.items()
        if name.casefold() == "content-type"
    ]
    normalized_headers = [
        normalize_request_content_type_header(value)
        for value in header_values
    ]
    if any(value is None for value in normalized_headers):
        raise ValueError("invalid Content-Type header for POST request")
    distinct_headers = {value for value in normalized_headers if value is not None}
    if len(distinct_headers) > 1:
        raise ValueError("conflicting Content-Type headers for POST request")
    header_content_type = next(iter(distinct_headers), None)
    if explicit is not None and header_content_type is not None and explicit != header_content_type:
        raise ValueError("request_content_type conflicts with Content-Type header")

    normalized = {
        name: value
        for name, value in headers.items()
        if name.casefold() != "content-type"
    }
    effective = header_content_type or explicit
    if effective is not None:
        normalized["Content-Type"] = effective
    return normalized


def _has_header(headers: dict[str, str], name: str) -> bool:
    expected = name.casefold()
    return any(key.casefold() == expected for key in headers)


def _is_textual_content_type(content_type: str | None) -> bool:
    media_type = (content_type or "").split(";", 1)[0].strip().casefold()
    return media_type.startswith("text/") or media_type in {
        "application/json",
        "application/javascript",
        "application/xhtml+xml",
        "application/xml",
    }


def cookie_jar_to_list(cookies: httpx.Cookies) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for cookie in cookies.jar:
        entry: dict[str, object] = {
            "name": cookie.name,
            "value": cookie.value or "",
            "domain": cookie.domain,
            "path": cookie.path,
            "secure": bool(cookie.secure),
        }
        if cookie.expires:
            entry["expires"] = cookie.expires
        if cookie.has_nonstandard_attr("HttpOnly") or cookie.has_nonstandard_attr("httponly"):
            entry["httpOnly"] = True
        result.append(entry)
    return result
