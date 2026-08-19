from __future__ import annotations

from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
import queue
import socket
import ssl
import threading
from types import SimpleNamespace

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def _read_http_head(connection: socket.socket) -> bytes:
    payload = bytearray()
    while b"\r\n\r\n" not in payload:
        chunk = connection.recv(4096)
        if not chunk:
            break
        payload.extend(chunk)
        if len(payload) > 64 * 1024:
            raise AssertionError("test proxy received an oversized HTTP head")
    return bytes(payload)


def _start_one_shot_proxy(handler):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(5)
    results: queue.Queue[BaseException | None] = queue.Queue(maxsize=1)

    def serve() -> None:
        try:
            connection, _address = listener.accept()
            with connection:
                connection.settimeout(5)
                handler(connection)
        except BaseException as exc:  # pragma: no cover - reported in caller
            results.put(exc)
        else:
            results.put(None)
        finally:
            listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return listener.getsockname()[1], thread, results


def _finish_one_shot_proxy(
    thread: threading.Thread,
    results: queue.Queue[BaseException | None],
) -> None:
    thread.join(timeout=6)
    assert not thread.is_alive(), "test proxy did not stop"
    failure = results.get_nowait()
    if failure is not None:
        raise failure


def test_pinned_direct_backend_resolves_each_socket_and_dials_only_numeric_ip(
    monkeypatch,
) -> None:
    from aichiver.capture.requests_capture import direct_transport as requests_capture
    from aichiver.capture.network_policy import PublicHttpTarget

    resolutions: list[str] = []
    sockets: list[object] = []

    class FakeSocket:
        def __init__(self, *_args):
            self.connected: tuple[object, ...] | None = None
            self.closed = False
            sockets.append(self)

        def settimeout(self, _timeout):
            return None

        def connect(self, address):
            self.connected = address

        def getpeername(self):
            assert self.connected is not None
            return self.connected

        def getsockname(self):
            return ("203.0.113.2", 12345)

        def setsockopt(self, *_option):
            return None

        def close(self):
            self.closed = True

    def resolve(url: str) -> PublicHttpTarget:
        resolutions.append(url)
        return PublicHttpTarget(
            scheme="https",
            ascii_host="origin.example",
            port=443,
            addresses=(ip_address("93.184.216.34"),),
        )

    monkeypatch.setattr(requests_capture, "resolve_pinned_public_http_target", resolve)
    monkeypatch.setattr(requests_capture.socket, "socket", FakeSocket)
    backend = requests_capture._PinnedDirectNetworkBackend()

    first = backend.connect_tcp("origin.example", 443)
    second = backend.connect_tcp("origin.example", 443)

    assert resolutions == [
        "https://origin.example:443/",
        "https://origin.example:443/",
    ]
    assert [item.connected for item in sockets] == [
        ("93.184.216.34", 443),
        ("93.184.216.34", 443),
    ]
    first.close()
    second.close()


def test_pinned_direct_backend_rejects_peer_outside_resolved_set(monkeypatch) -> None:
    from aichiver.capture.requests_capture import direct_transport as requests_capture
    from aichiver.capture.network_policy import (
        NetworkTargetBlocked,
        PublicHttpTarget,
    )

    class FakeSocket:
        closed = False

        def __init__(self, *_args):
            return None

        def settimeout(self, _timeout):
            return None

        def connect(self, _address):
            return None

        def getpeername(self):
            return ("192.168.1.9", 443)

        def setsockopt(self, *_option):
            return None

        def close(self):
            self.closed = True

    monkeypatch.setattr(
        requests_capture,
        "resolve_pinned_public_http_target",
        lambda _url: PublicHttpTarget(
            scheme="https",
            ascii_host="origin.example",
            port=443,
            addresses=(ip_address("93.184.216.34"),),
        ),
    )
    sock = FakeSocket()
    monkeypatch.setattr(requests_capture.socket, "socket", lambda *_args: sock)

    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        requests_capture._PinnedDirectNetworkBackend().connect_tcp(
            "origin.example", 443
        )

    assert sock.closed is True


def test_pinned_direct_transport_preserves_hostname_for_host_and_tls(monkeypatch) -> None:
    from aichiver.capture.requests_capture import direct_transport as requests_capture
    from aichiver.capture.requests_capture import response_stream

    observed: dict[str, object] = {}

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"ok"

    class CoreResponse:
        status = 200
        headers = [(b"content-type", b"text/plain")]
        extensions = {}

        def iter_stream(self):
            yield b"ok"

        def close(self):
            return None

    class Pool:
        def __init__(self, **kwargs):
            observed["backend"] = kwargs["network_backend"]

        def handle_request(self, request):
            observed["host"] = request.url.host
            observed["headers"] = request.headers
            return CoreResponse()

        def close(self):
            return None

    monkeypatch.setattr(requests_capture.httpcore, "ConnectionPool", Pool)
    transport = requests_capture._PinnedDirectTransport()
    request = httpx.Request("GET", "https://origin.example/image.png")
    response = transport.handle_request(request)

    assert observed["host"] == b"origin.example"
    assert (b"Host", b"origin.example") in observed["headers"]
    assert response.read() == b"ok"

    class TLSContext:
        def wrap_socket(self, sock, *, server_hostname):
            observed["sni"] = server_hostname
            return sock

    left, right = socket.socketpair()
    try:
        response_stream._SocketNetworkStream(left).start_tls(
            TLSContext(),  # type: ignore[arg-type]
            server_hostname="origin.example",
        )
        assert observed["sni"] == "origin.example"
    finally:
        left.close()
        right.close()


def test_request_url_rejects_pinned_direct_mode_with_any_proxy(monkeypatch) -> None:
    from aichiver.capture.requests_capture import facade as requests_capture

    monkeypatch.setattr(
        requests_capture,
        "current_capture_proxy",
        lambda: "http://proxy.invalid:8080",
    )

    with pytest.raises(ValueError, match="unavailable through a proxy"):
        requests_capture.fetch_url(
            "https://example.com/",
            pin_direct_connections=True,
        )


@pytest.mark.parametrize(
    "proxy_url",
    (
        "socks5://127.0.0.1:8080",
        "http://proxy.invalid:8080",
        "http://192.168.1.9:8080",
        "https://127.0.0.1:8080",
    ),
)
def test_pinned_proxy_transport_rejects_unproved_proxy_routes(proxy_url) -> None:
    from aichiver.capture.requests_capture import proxy_transport as requests_capture
    from aichiver.capture.network_policy import NetworkTargetBlocked

    with pytest.raises(NetworkTargetBlocked, match="connection_pin_unavailable"):
        requests_capture._PinnedProxyTransport(proxy_url, trust_env=False)


def test_pinned_proxy_transport_uses_numeric_target_and_preserves_host_and_sni(
    monkeypatch,
) -> None:
    from aichiver.capture.requests_capture import proxy_transport as requests_capture
    from aichiver.capture.network_policy import PublicHttpTarget

    observed: dict[str, object] = {}

    class CoreResponse:
        status = 200
        headers = [(b"content-type", b"text/plain")]
        extensions = {}

        def iter_stream(self):
            yield b"ok"

        def close(self):
            observed["response_closed"] = True

    class ProxyPool:
        def __init__(self, **kwargs):
            observed["proxy_url"] = bytes(kwargs["proxy_url"])
            observed["ssl_context"] = kwargs["ssl_context"]
            observed["backend"] = kwargs["network_backend"]

        def handle_request(self, request):
            observed["target_host"] = request.url.host
            observed["target_url"] = bytes(request.url)
            observed["headers"] = request.headers
            observed["extensions"] = request.extensions
            return CoreResponse()

        def close(self):
            observed["pool_closed"] = True

    monkeypatch.setattr(
        requests_capture,
        "resolve_pinned_public_http_target",
        lambda _url: PublicHttpTarget(
            scheme="https",
            ascii_host="origin.example",
            port=443,
            addresses=(ip_address("93.184.216.34"),),
        ),
    )
    monkeypatch.setattr(requests_capture.httpcore, "HTTPProxy", ProxyPool)
    transport = requests_capture._PinnedProxyTransport(
        "http://127.0.0.1:8080",
        trust_env=False,
    )
    response = transport.handle_request(
        httpx.Request("GET", "https://origin.example/image.png")
    )

    assert observed["target_host"] == b"93.184.216.34"
    assert observed["target_url"] == b"https://93.184.216.34:443/image.png"
    assert (b"Host", b"origin.example") in observed["headers"]
    assert observed["extensions"]["sni_hostname"] == "origin.example"
    assert observed["proxy_url"] == b"http://127.0.0.1:8080/"
    assert response.read() == b"ok"
    assert observed["response_closed"] is True
    assert observed["pool_closed"] is True


def test_pinned_proxy_transport_writes_numeric_http_absolute_form(
    monkeypatch,
) -> None:
    from aichiver.capture.requests_capture import proxy_transport as requests_capture
    from aichiver.capture.network_policy import PublicHttpTarget

    observed: dict[str, bytes] = {}

    def proxy(connection: socket.socket) -> None:
        observed["head"] = _read_http_head(connection)
        connection.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
        )

    port, thread, results = _start_one_shot_proxy(proxy)
    monkeypatch.setattr(
        requests_capture,
        "resolve_pinned_public_http_target",
        lambda _url: PublicHttpTarget(
            scheme="http",
            ascii_host="origin.example",
            port=80,
            addresses=(ip_address("93.184.216.34"),),
        ),
    )

    transport = requests_capture._PinnedProxyTransport(
        f"http://127.0.0.1:{port}",
        trust_env=False,
    )
    try:
        response = transport.handle_request(
            httpx.Request("GET", "http://origin.example/image.png?size=large")
        )
        assert response.read() == b"ok"
        response.close()
    finally:
        transport.close()
        _finish_one_shot_proxy(thread, results)

    lines = observed["head"].split(b"\r\n")
    assert lines[0] == b"GET http://93.184.216.34:80/image.png?size=large HTTP/1.1"
    assert b"Host: origin.example" in lines
    assert b"origin.example" not in lines[0]


def test_pinned_proxy_transport_writes_numeric_connect_and_original_tls_sni(
    monkeypatch,
    tmp_path,
) -> None:
    from aichiver.capture.requests_capture import proxy_transport as requests_capture
    from aichiver.capture.network_policy import PublicHttpTarget

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "origin.example")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("origin.example")]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    certificate_path = tmp_path / "origin.pem"
    key_path = tmp_path / "origin.key"
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(certificate_path, key_path)
    observed: dict[str, bytes | str | None] = {}
    server_context.set_servername_callback(
        lambda _socket, server_name, _context: observed.__setitem__(
            "sni", server_name
        )
    )

    def proxy(connection: socket.socket) -> None:
        observed["connect"] = _read_http_head(connection)
        connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        with server_context.wrap_socket(connection, server_side=True) as tls:
            observed["origin"] = _read_http_head(tls)
            tls.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
            )

    port, thread, results = _start_one_shot_proxy(proxy)
    monkeypatch.setattr(
        requests_capture,
        "resolve_pinned_public_http_target",
        lambda _url: PublicHttpTarget(
            scheme="https",
            ascii_host="origin.example",
            port=443,
            addresses=(ip_address("93.184.216.34"),),
        ),
    )

    transport = requests_capture._PinnedProxyTransport(
        f"http://127.0.0.1:{port}",
        trust_env=False,
    )
    transport._ssl_context.load_verify_locations(cafile=str(certificate_path))
    try:
        response = transport.handle_request(
            httpx.Request("GET", "https://origin.example/image.png")
        )
        assert response.read() == b"ok"
        response.close()
    finally:
        transport.close()
        _finish_one_shot_proxy(thread, results)

    connect_lines = bytes(observed["connect"]).split(b"\r\n")
    origin_lines = bytes(observed["origin"]).split(b"\r\n")
    assert connect_lines[0] == b"CONNECT 93.184.216.34:443 HTTP/1.1"
    assert b"Host: 93.184.216.34:443" in connect_lines
    assert b"origin.example" not in observed["connect"]
    assert observed["sni"] == "origin.example"
    assert origin_lines[0] == b"GET /image.png HTTP/1.1"
    assert b"Host: origin.example" in origin_lines


def test_pinned_proxy_transport_blocks_private_rebinding_before_proxy(monkeypatch) -> None:
    from aichiver.capture.requests_capture import proxy_transport as requests_capture
    from aichiver.capture.network_policy import NetworkTargetBlocked

    monkeypatch.setattr(
        requests_capture,
        "resolve_pinned_public_http_target",
        lambda _url: (_ for _ in ()).throw(
            NetworkTargetBlocked("non_public_target")
        ),
    )
    monkeypatch.setattr(
        requests_capture.httpcore,
        "HTTPProxy",
        lambda **_kwargs: pytest.fail("blocked target reached proxy transport"),
    )

    transport = requests_capture._PinnedProxyTransport(
        "http://127.0.0.1:8080",
        trust_env=False,
    )
    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        transport.handle_request(httpx.Request("GET", "https://origin.example/"))


def test_request_url_posts_body_content_type_and_uses_request_options(monkeypatch) -> None:
    from aichiver.capture.requests_capture import facade as requests_capture

    captured: dict[str, object] = {}
    cookies = httpx.Cookies()
    cookies.set("seed", "1", domain="example.com", path="/")

    class FakeResponse:
        url = "https://example.com/final"
        status_code = 201
        headers = {"content-type": "application/json"}
        content = b'{"ok": true}'
        text = '{"ok": true}'

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs
            self.cookies = httpx.Cookies()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            captured["closed"] = True

        def request(self, method, url, **kwargs):
            captured["request"] = (method, url, kwargs)
            self.cookies.set("sid", "abc", domain="example.com", path="/")
            return FakeResponse()

    monkeypatch.setattr(
        requests_capture,
        "get_settings",
        lambda: SimpleNamespace(default_request_timeout_seconds=17),
    )
    monkeypatch.setattr(
        requests_capture,
        "current_capture_proxy",
        lambda: "http://proxy.test:8080",
    )
    monkeypatch.setattr(requests_capture.httpx, "Client", FakeClient)

    result = requests_capture.request_url(
        "https://example.com/api",
        method="post",
        request_body=b"a=1",
        request_content_type="application/x-www-form-urlencoded",
        cookies=cookies,
        user_agent="Explicit Agent",
        params={"page": "2"},
    )

    assert captured["client_kwargs"] == {
        "timeout": 17,
        "trust_env": True,
        "follow_redirects": False,
        "proxy": "http://proxy.test:8080",
        "cookies": cookies,
    }
    method, url, request_kwargs = captured["request"]
    assert method == "POST"
    assert url == "https://example.com/api"
    assert request_kwargs["content"] == b"a=1"
    assert request_kwargs["params"] == {"page": "2"}
    assert request_kwargs["headers"] == {
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "Explicit Agent",
    }
    assert captured["closed"] is True
    assert result.status_code == 201
    assert result.text_content == '{"ok": true}'
    assert result.metadata["cookies"][0]["name"] == "sid"


def test_request_url_rejects_get_content_type_before_transport(monkeypatch) -> None:
    import pytest

    from aichiver.capture.requests_capture import facade as requests_capture

    class UnexpectedClient:
        def __init__(self, **kwargs):
            raise AssertionError("invalid GET identity must fail before transport")

    monkeypatch.setattr(requests_capture.httpx, "Client", UnexpectedClient)

    with pytest.raises(ValueError, match="GET capture cannot include a request content type"):
        requests_capture.request_url(
            "https://example.com/a",
            method="get",
            request_content_type="application/json",
        )


@pytest.mark.parametrize(
    ("request_content_type", "headers"),
    [
        ("textplain", None),
        ("text/plain\r\nx-injected: yes", None),
        ("application/" + ("x" * 244), None),
        (None, {"Content-Type": "textplain"}),
        (None, {"content-type": "text/plain\x7f"}),
    ],
)
def test_request_url_rejects_invalid_post_content_type_before_transport(
    monkeypatch,
    request_content_type,
    headers,
) -> None:
    from aichiver.capture.requests_capture import facade as requests_capture

    class UnexpectedClient:
        def __init__(self, **kwargs):
            raise AssertionError("invalid Content-Type must fail before transport")

    monkeypatch.setattr(requests_capture.httpx, "Client", UnexpectedClient)

    with pytest.raises(ValueError, match="Content-Type"):
        requests_capture.request_url(
            "https://example.com/api",
            method="post",
            request_body=b"payload",
            request_content_type=request_content_type,
            headers=headers,
        )


def test_request_url_normalizes_post_content_type_before_transport(monkeypatch) -> None:
    from aichiver.capture.requests_capture import facade as requests_capture

    captured: dict[str, object] = {}

    class FakeResponse:
        url = "https://example.com/api"
        status_code = 200
        headers = {"content-type": "application/json"}
        content = b"{}"
        text = "{}"

    class FakeClient:
        def __init__(self, **kwargs):
            self.cookies = httpx.Cookies()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return None

        def request(self, method, url, **kwargs):
            captured["headers"] = kwargs["headers"]
            return FakeResponse()

    monkeypatch.setattr(requests_capture.httpx, "Client", FakeClient)

    requests_capture.request_url(
        "https://example.com/api",
        method="post",
        request_body=b"--AbC--",
        request_content_type='Multipart/Form-Data; Boundary="AbC"',
    )

    assert captured["headers"] == {
        "Content-Type": 'multipart/form-data; boundary="AbC"',
    }


@pytest.mark.parametrize("status_code", [301, 302, 303, 307, 308])
def test_post_redirects_are_never_followed_implicitly(monkeypatch, status_code) -> None:
    from aichiver.capture.requests_capture import facade as requests_capture

    real_client = httpx.Client
    seen: list[tuple[str, str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.content))
        return httpx.Response(
            status_code,
            headers={"Location": "https://other.example/commit"},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        requests_capture,
        "get_settings",
        lambda: SimpleNamespace(default_request_timeout_seconds=17),
    )
    monkeypatch.setattr(
        requests_capture.httpx,
        "Client",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    result = requests_capture.request_url(
        "https://example.com/commit",
        method="post",
        request_body=b"charge=1",
        request_content_type="application/x-www-form-urlencoded",
        headers={"Idempotency-Key": "operation-1"},
    )

    assert result.status_code == status_code
    assert result.final_url == "https://example.com/commit"
    assert seen == [("POST", "https://example.com/commit", b"charge=1")]


def test_get_url_validator_blocks_redirect_before_second_transport(monkeypatch) -> None:
    from aichiver.capture.requests_capture import facade as requests_capture
    from aichiver.capture.network_policy import (
        NetworkTargetBlocked,
        require_public_http_url,
    )

    real_client = httpx.Client
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if len(seen) > 1:
            raise AssertionError("private redirect reached transport")
        return httpx.Response(
            302,
            headers={"Location": "http://127.0.0.1/admin"},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        requests_capture,
        "get_settings",
        lambda: SimpleNamespace(default_request_timeout_seconds=17),
    )
    monkeypatch.setattr(
        requests_capture.httpx,
        "Client",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    with pytest.raises(NetworkTargetBlocked, match="non_public_target") as caught:
        requests_capture.fetch_url(
            "https://8.8.8.8/start",
            trust_env=False,
            url_validator=require_public_http_url,
        )

    assert seen == ["https://8.8.8.8/start"]
    assert "127.0.0.1" not in str(caught.value)


def test_get_initial_headers_are_removed_from_every_redirect_hop(monkeypatch) -> None:
    from aichiver.capture.requests_capture import facade as requests_capture

    real_client = httpx.Client
    seen: list[tuple[str, str | None, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                str(request.url),
                request.headers.get("referer"),
                request.headers.get("x-observation"),
            )
        )
        if len(seen) == 1:
            return httpx.Response(
                302,
                headers={"Location": "https://other.example/final"},
                request=request,
            )
        return httpx.Response(200, content=b"ok", request=request)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        requests_capture,
        "get_settings",
        lambda: SimpleNamespace(default_request_timeout_seconds=17),
    )
    monkeypatch.setattr(
        requests_capture.httpx,
        "Client",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    result = requests_capture.fetch_url(
        "https://example.com/start",
        headers={
            "Referer": "https://example.com/gallery",
            "X-Observation": "canary-value",
        },
        trust_env=False,
        initial_headers_only=True,
        url_validator=lambda _url: None,
    )

    assert seen == [
        (
            "https://example.com/start",
            "https://example.com/gallery",
            "canary-value",
        ),
        ("https://other.example/final", None, None),
    ]
    assert result.metadata["redirect_urls"] == [
        "https://other.example/final"
    ]


def test_fetch_url_is_a_thin_get_wrapper(monkeypatch) -> None:
    from aichiver.capture.requests_capture import facade as requests_capture

    expected = object()
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_request_url(url: str, **kwargs):
        calls.append((url, kwargs))
        return expected

    class UnexpectedClient:
        def __init__(self, **kwargs):
            raise AssertionError("fetch_url must delegate to request_url")

    monkeypatch.setattr(requests_capture, "request_url", fake_request_url, raising=False)
    monkeypatch.setattr(requests_capture.httpx, "Client", UnexpectedClient)

    cookies = httpx.Cookies()
    result = requests_capture.fetch_url(
        "https://example.com/a",
        headers={"Referer": "https://example.com/gallery"},
        cookies=cookies,
        proxy="http://proxy",
        user_agent="Agent",
    )

    assert result is expected
    assert calls == [
        (
            "https://example.com/a",
            {
                "method": "get",
                "headers": {"Referer": "https://example.com/gallery"},
                "cookies": cookies,
                    "proxy": "http://proxy",
                    "user_agent": "Agent",
                    "trust_env": True,
                    "ignore_capture_proxy": False,
                    "url_validator": None,
                },
        )
    ]
