from __future__ import annotations

import gzip
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Event, Thread
from types import SimpleNamespace

import brotli
import httpx
import pytest

from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.infra.http import DirectHttpClient, request_delay_seconds
from aichiver.packages.cell import RunCancellation
from aichiver.packages.contracts import PackageCallCancelled


def _cancellation(deadline=None, signal=None):
    cancellation = RunCancellation(signal)
    cancellation.deadline = deadline
    return cancellation


@pytest.mark.parametrize("header, normalized", [
    ("image", None),
    ("image/gif, image/gif", None),
    ("text/plain; charset=UTF-8; CHARSET=ascii", None),
    ("text/plain; title*=utf-8''source", None),
    ("Text/HTML; Charset=UTF-8", 'text/html; charset="UTF-8"'),
])
def test_external_response_content_type_preserves_bytes_and_raw_header(header, normalized):
    body = b"\x00\xffsource bytes\n"
    def respond(request):
        return httpx.Response(200, headers={"Content-Type": header, "ETag": '"original"'},
                              stream=httpx.ByteStream(body), request=request)
    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            response = client.get("https://example.com/asset")
    assert response.content_type == normalized
    assert response.headers["content-type"] == header
    assert response.headers["etag"] == '"original"'
    assert response.status_code == 200
    assert response.body == body


@pytest.mark.parametrize("headers, expected", [
    (["text/html; charset=Shift_JIS", "text/html"], 'text/html; charset="Shift_JIS"'),
    (["text/html", "text/html; charset=Shift_JIS"], "text/html"),
    (["text/html; charset=Shift_JIS"] * 2, 'text/html; charset="Shift_JIS"'),
    (["text/css", "text/css"], "text/css"),
    (["application/x-javascript", "text/html"], "application/x-javascript"),
    (["image", "text/html"], None),
])
def test_duplicate_content_type_uses_first_line_and_keeps_raw_headers(headers, expected):
    body = '<p>日本語</p>'.encode("cp932")

    def respond(request):
        return httpx.Response(
            200, headers=[("Content-Type", value) for value in headers],
            stream=httpx.ByteStream(body),
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            response = client.get("https://example.com/document")
    assert response.content_type == expected
    assert response.headers["content-type"] == ", ".join(headers)
    assert response.body == body
    if expected and "Shift_JIS" in expected:
        from aichiver.parsing.text_encoding import decode_document

        assert decode_document(response.decoded_body(), response.content_type).text == "<p>日本語</p>"
    if expected in {"text/css", "application/x-javascript"}:
        assert response.url_kind == "resource"
        assert response.effective_mime_type == expected


@pytest.mark.parametrize("method", ["get", "post"])
def test_http_requests_require_explicit_operation(method):
    def no_request(_request):
        pytest.fail("requests without an operation must not reach transport")

    with httpx.Client(transport=httpx.MockTransport(no_request)) as raw:
        client = DirectHttpClient(raw)
        with pytest.raises(RuntimeError, match="active operation"):
            getattr(client, method)("https://example.com/", **({"body": b""} if method == "post" else {}))


def test_invalid_caller_post_content_type_is_rejected_before_transport():
    observed = []
    def respond(request):
        observed.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b""), request=request)
    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        with DirectHttpClient(raw).operation(None) as client, pytest.raises(ValueError, match="type/subtype"):
            client.post("https://example.com/", body=b"request", content_type="image")
    assert observed == []


def test_default_capture_transport_does_not_inherit_provider_proxy(monkeypatch) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"direct site response")

        def log_message(self, *_args):
            pass

    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with DirectHttpClient() as direct, direct.operation(None) as client:
                response = client.get(f"http://127.0.0.1:{server.server_port}/")
            assert response.status_code == 200
            assert response.body == b"direct site response"
        finally:
            server.shutdown()
            worker.join()


def test_http_transport_removes_chunk_framing_but_preserves_compressed_entity():
    original = b"<!DOCTYPE html><h1>raw entity</h1>"
    entity = gzip.compress(original)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for offset in range(0, len(entity), 5):
                chunk = entity[offset:offset + 5]
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with DirectHttpClient() as direct, direct.operation(None) as client:
                response = client.get(f"http://127.0.0.1:{server.server_port}/")
            assert response.body == entity
            assert response.content_encoding == "gzip"
            assert response.decoded_body() == original
        finally:
            server.shutdown()
            worker.join()


@contextmanager
def _mock_http_routes(monkeypatch, respond):
    client_type = httpx.Client

    def proxy_client(**kwargs):
        if "proxy" in kwargs:
            kwargs.pop("proxy")
            kwargs["transport"] = httpx.MockTransport(respond)
        return client_type(**kwargs)

    with client_type(transport=httpx.MockTransport(respond)) as raw:
        with DirectHttpClient(raw) as client, client.operation(None):
            monkeypatch.setattr(httpx, "Client", proxy_client)
            yield client


@pytest.mark.parametrize("route", [{}, {"proxy_url": "http://proxy.example:8080"}, {"proxy_route": "direct"}])
@pytest.mark.parametrize("encoding, compress", [("gzip", gzip.compress), ("br", brotli.compress)])
def test_compressed_entities_are_returned_unchanged_across_transport_chunks(monkeypatch, route, encoding, compress):
    body = b"compressed response split across transport chunks" * 20
    compressed = compress(body)
    observed = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            for offset in range(0, len(compressed), 3):
                yield compressed[offset:offset + 3]

    def respond(request):
        accepted = request.headers["Accept-Encoding"]
        observed.append((request.method, accepted))
        assert "zstd" not in accepted
        assert encoding in {value.strip() for value in accepted.split(",")}
        return httpx.Response(200, headers={"Content-Encoding": encoding}, stream=Stream())

    with _mock_http_routes(monkeypatch, respond) as client:
        for response in (
            client.get("https://example.com/", **route),
            client.post("https://example.com/", body=b"request", **route),
        ):
            assert response.body == compressed
            assert response.headers["content-encoding"] == encoding
    assert observed == [("GET", "gzip, deflate, br"), ("POST", "gzip, deflate, br")]


@pytest.mark.parametrize("follow_redirects", [False, True])
def test_mislabeled_gzip_is_not_decoded_for_redirects_or_final_response(follow_redirects):
    body = b"<!DOCTYPE html><title>not gzip</title>"
    requests = []

    def respond(request):
        requests.append(request)
        headers = {"Content-Encoding": "gzip", "Content-Type": "text/html"}
        if len(requests) == 1:
            headers.update({"Location": "/final", "Set-Cookie": "sid=redirect; Path=/"})
        return httpx.Response(
            302 if len(requests) == 1 else 404,
            headers=headers,
            stream=httpx.ByteStream(body),
        )

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=follow_redirects) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            response = client.get("https://example.com/initial")
    assert response.body == body
    assert response.headers["content-encoding"] == "gzip"
    assert response.status_code == (404 if follow_redirects else 302)
    assert len(requests) == (2 if follow_redirects else 1)
    if follow_redirects:
        assert requests[1].headers["cookie"] == "sid=redirect"


@pytest.mark.parametrize("observe_response", [False, True])
def test_raw_redirects_keep_last_response_and_close_streams_at_limit(observe_response):
    streams = []
    received = []

    class Stream(httpx.ByteStream):
        closed = False

        def close(self):
            self.closed = True

    def respond(request):
        stream = Stream(f"not gzip hop {len(streams) + 1}".encode())
        streams.append(stream)
        return httpx.Response(302, headers={"Location": "/again", "Content-Encoding": "gzip"}, stream=stream)

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True, max_redirects=2) as raw:
        client = DirectHttpClient(raw)
        with client.operation(None, on_response=received.append if observe_response else None):
            with pytest.raises(httpx.TooManyRedirects):
                client.get("https://example.com/initial")
        assert len(streams) == raw.max_redirects + 1
    assert all(stream.closed for stream in streams)
    assert len(received) == int(observe_response)
    if observe_response:
        response = received[0]
        assert response.requested_url == "https://example.com/initial"
        assert response.final_url == "https://example.com/again"
        assert response.status_code == 302
        assert response.content_encoding == "gzip"
        assert response.body == b""  # Intermediate navigation bodies are not consumed.


@pytest.mark.parametrize("route", [{}, {"proxy_url": "http://proxy.example:8080"}, {"proxy_route": "direct"}])
def test_explicit_accept_encoding_is_preserved_without_case_sensitive_duplicates(monkeypatch, route):
    observed = []

    def respond(request):
        observed.append(request.headers.get_list("accept-encoding"))
        return httpx.Response(200, stream=httpx.ByteStream(b"uncompressed"))

    with _mock_http_routes(monkeypatch, respond) as client:
        for name, value in [("Accept-Encoding", "identity"), ("accept-encoding", ""), ("aCcEpT-EnCoDiNg", "zstd")]:
            assert client.get("https://example.com/", headers={name: value}, **route).body == b"uncompressed"
    assert observed == [["identity"], [""], ["zstd"]]


@pytest.fixture
def quota_clock(monkeypatch):
    clock = SimpleNamespace(now=100.0, on_sleep=lambda: None)

    def sleep(seconds):
        clock.now += seconds
        clock.on_sleep()

    clock.monotonic = lambda: clock.now
    clock.monotonic_ns = lambda: round(clock.now * 1_000_000_000)
    clock.sleep = sleep
    monkeypatch.setattr("aichiver.infra.http.time", clock)
    monkeypatch.setattr("aichiver.packages.cell.time", clock)
    return clock


@pytest.mark.parametrize(("fraction", "expected"), [(0, 15), (0.5, 6.2893), (1, 3)])
def test_bounded_power_law_delay(monkeypatch, fraction, expected):
    monkeypatch.setattr("aichiver.infra.http.random.uniform", lambda a, b: a + (b - a) * fraction)
    delay = request_delay_seconds()
    assert 3 <= delay <= 15
    assert delay == pytest.approx(expected, abs=0.0001)


def test_delay_precedes_every_reservation_and_preserves_package_headers(quota_clock):
    sent, charged = [], []
    gaps = iter((3, 5, 7))

    def respond(request):
        sent.append((quota_clock.now, request.headers, request.extensions["timeout"]["read"]))
        quota_clock.now += 0.25
        return httpx.Response(200, stream=httpx.ByteStream(b"ok"))

    def reserve(url):
        charged.append(quota_clock.now)

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        client = DirectHttpClient(raw, request_delay=lambda: next(gaps))
        with client.operation(None, reserve_request=reserve):
            client.get("https://a.example.org/page")
            client.get("https://b.example.org/page")
        with client.operation(_cancellation(deadline=120), reserve_request=reserve, wait_for_quota=False):
            response = client.post("https://b.example.org/post", body=b"data", headers={
                "user-AGENT": "SiteArchive/2", "ACCEPT": "application/json",
                "Accept-Language": "ja", "accept-Encoding": "identity",
            })
    assert charged == pytest.approx([103, 108.25, 115.5])
    assert [row[0] for row in sent] == charged
    assert sent[0][1]["user-agent"].startswith("Aichiver/")
    assert "text/html" in sent[0][1]["accept"]
    for key, value in [("user-agent", "SiteArchive/2"), ("accept", "application/json"),
                       ("accept-language", "ja"), ("accept-encoding", "identity")]:
        assert sent[2][1].get_list(key) == [value]
    assert sent[2][2] == pytest.approx(4.5)
    assert response.elapsed_ns == 250_000_000


def test_per_call_delay_and_redirect_options_do_not_change_the_next_request(quota_clock):
    sent, charged = [], []

    def respond(request):
        sent.append((request.url.host, request.headers.get("authorization")))
        if request.url.host == "example.org":
            return httpx.Response(302, headers={"Location": "https://other.example/file"},
                                  stream=httpx.ByteStream(b""))
        return httpx.Response(200, stream=httpx.ByteStream(b"ok"))

    with (
        httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as raw,
        DirectHttpClient(raw, request_delay=lambda: 5).operation(
            None, reserve_request=lambda url: charged.append((url, quota_clock.now)),
        ) as client,
    ):
        url = "https://example.org/"
        first = client.request("HEAD", url, follow_redirects=False, delay_seconds=21)
        second = client.get(url, auth=("user", "pwd"))
    assert first.original.status_code == 302 and second.status_code == 200
    assert charged == [(url, 121), (url, 126)]
    assert [host for host, _ in sent] == ["example.org", "example.org", "other.example"]
    assert sent[1][1].startswith("Basic ") and sent[2][1] is None


@pytest.mark.parametrize("delay", [-1, float("inf"), float("nan")])
def test_invalid_delay_cannot_send_or_charge(delay):
    def forbidden(*args):
        pytest.fail("invalid options must be rejected before reservation or send")

    with (
        httpx.Client(transport=httpx.MockTransport(forbidden)) as raw,
        DirectHttpClient(raw).operation(None, reserve_request=forbidden) as client,
        pytest.raises(ValueError, match="delay_seconds"),
    ):
        client.request("GET", "https://example.org/", delay_seconds=delay)


def test_cancel_or_defer_before_quota_reservation(quota_clock):
    signal = Event()
    sent, charged = [], []
    with httpx.Client(transport=httpx.MockTransport(sent.append)) as raw:
        client = DirectHttpClient(raw, request_delay=lambda: 7)
        with (
            client.operation(_cancellation(deadline=106), reserve_request=charged.append),
            pytest.raises(RateLimitDeferred) as failure,
        ):
            client.get("https://example.org/1")
        assert failure.value.retry_after_seconds == 7
        assert quota_clock.now == 100
        quota_clock.on_sleep = signal.set
        with (
            client.operation(_cancellation(signal=signal), reserve_request=charged.append),
            pytest.raises(PackageCallCancelled),
        ):
            client.get("https://example.org/2")
    assert not charged and not sent


def test_transfer_timing_includes_redirect_and_stream_but_excludes_quota_wait(
    monkeypatch, quota_clock,
) -> None:
    finished_at = datetime(2026, 10, 16, tzinfo=UTC)
    monkeypatch.setattr("aichiver.infra.http.datetime", SimpleNamespace(now=lambda _tz: finished_at))
    reservations = iter((5.0, None))

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            quota_clock.now += 0.5
            yield b"response"

    def respond(request):
        quota_clock.now += 0.25
        if request.url.path == "/start":
            return httpx.Response(302, stream=httpx.ByteStream(b""), headers={"location": "/final"})
        return httpx.Response(200, stream=Body())

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as raw:
        delays = iter([3.0])
        direct = DirectHttpClient(raw, request_delay=lambda: next(delays))
        with direct.operation(
            _cancellation(deadline=120), reserve_request=lambda _url: next(reservations),
        ):
            response = direct.get("https://example.com/start")

    assert response.body == b"response"
    assert response.final_url == "https://example.com/final"
    assert quota_clock.now == pytest.approx(109.0)
    assert response.finished_at == finished_at
    assert response.elapsed_ns == 1_000_000_000


@pytest.mark.parametrize("requested, expected", [(None, 17.0), (2.5, 2.5)])
def test_long_operation_preserves_the_request_timeout(requested, expected) -> None:
    observed = []

    def respond(request):
        observed.append(request.extensions["timeout"])
        return httpx.Response(200, stream=httpx.ByteStream(b""), request=request)

    with httpx.Client(transport=httpx.MockTransport(respond), timeout=17.0) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(_cancellation(deadline=time.monotonic() + 7200)):
            direct.get("https://example.com/", timeout_seconds=requested)

    assert observed == [dict.fromkeys(("connect", "read", "write", "pool"), expected)]


def test_operation_deadline_only_shortens_each_timeout_phase() -> None:
    observed = []

    def respond(request):
        observed.append(request.extensions["timeout"])
        return httpx.Response(200, stream=httpx.ByteStream(b""), request=request)

    with httpx.Client(
        transport=httpx.MockTransport(respond),
        timeout=httpx.Timeout(None, connect=0.5),
    ) as raw:
        with DirectHttpClient(raw).operation(
            _cancellation(deadline=time.monotonic() + 5)
        ) as direct:
            direct.get("https://example.com/")

    assert observed[0]["connect"] == 0.5
    assert all(0 < observed[0][phase] <= 5 for phase in ("read", "write", "pool"))


def test_operations_clear_response_cookies_without_closing_the_client() -> None:
    observed = []

    def respond(request):
        observed.append(request.headers.get("cookie"))
        return httpx.Response(
            200, stream=httpx.ByteStream(b""),
                 headers={"Set-Cookie": "sid=current; Path=/"}, request=request
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        direct = DirectHttpClient(raw)
        for _ in range(2):
            with direct.operation(_cancellation()):
                direct.get("https://example.com/", cookies=())
                direct.get("https://example.com/", cookies=())
            assert not raw.cookies
            assert not raw.is_closed

    assert observed == [None, "sid=current", None, "sid=current"]


def test_proxy_client_reuses_connections_and_clears_operation_cookies(monkeypatch) -> None:
    client_type = httpx.Client
    created = []
    observed = []

    def respond(request):
        observed.append((request.headers.get("cookie"), request.extensions["timeout"]["read"]))
        return httpx.Response(
            200, stream=httpx.ByteStream(b""),
                 headers={"Set-Cookie": "sid=current; Path=/"}, request=request
        )

    def proxy_client(**kwargs):
        if "proxy" not in kwargs:
            return client_type(**kwargs)
        assert kwargs.pop("proxy") == "http://proxy.example:8080"
        client = client_type(transport=httpx.MockTransport(respond), **kwargs)
        created.append(client)
        return client

    with client_type(transport=httpx.MockTransport(respond), timeout=37.0) as raw:
        direct = DirectHttpClient(raw, proxy_routes={"relay": "http://proxy.example:8080"})
        monkeypatch.setattr(httpx, "Client", proxy_client)
        try:
            for _ in range(2):
                with direct.operation(_cancellation()):
                    direct.get("https://example.com/", proxy_url="http://proxy.example:8080")
                    direct.post("https://example.com/", body=b"data", proxy_route="relay")
            assert len(created) == 1
            assert not created[0].is_closed
        finally:
            direct.close()
        assert not raw.is_closed
        assert created[0].is_closed

    assert observed == [(None, 37.0), ("sid=current", 37.0)] * 2


def test_explicit_direct_route_ignores_environment_proxy_and_keeps_default(monkeypatch) -> None:
    client_type = httpx.Client
    created = []

    def make_client(**kwargs):
        if "proxy" in kwargs:
            assert kwargs.pop("proxy") is None
            assert kwargs["trust_env"] is False
            kwargs["transport"] = httpx.MockTransport(lambda _request: httpx.Response(200, stream=httpx.ByteStream(b"direct")))
            created.append(kwargs)
        return client_type(**kwargs)

    monkeypatch.setenv("HTTPS_PROXY", "http://environment-proxy.test:8080")
    with client_type(transport=httpx.MockTransport(lambda _request: httpx.Response(200, stream=httpx.ByteStream(b"default")))) as raw:
        with DirectHttpClient(raw) as direct, direct.operation(None):
            monkeypatch.setattr(httpx, "Client", make_client)
            assert direct.get("https://example.com/").body == b"default"
            assert direct.get("https://example.com/", proxy_route="direct").body == b"direct"
            assert direct.post("https://example.com/", body=b"", proxy_route="direct").body == b"direct"
            assert len(created) == 1


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("options,message", [
    ({"proxy_route": "missing"}, "unknown proxy route"),
    ({"proxy_route": "direct", "proxy_url": "http://proxy.test:8080"}, "mutually exclusive"),
])
def test_proxy_route_errors_never_send_requests(method, options, message) -> None:
    def no_request(_request):
        pytest.fail("invalid route selection must not send a request")

    with httpx.Client(transport=httpx.MockTransport(no_request)) as raw:
        with DirectHttpClient(raw) as direct, direct.operation(None):
            kwargs = {"body": b""} if method == "post" else {}
            with pytest.raises(ValueError, match=message):
                getattr(direct, method)("https://example.com/", **kwargs, **options)


@pytest.mark.parametrize("cancel_before_reservation", [False, True])
def test_cancelled_request_never_reaches_transport(cancel_before_reservation) -> None:
    signal = Event()
    reservations = []
    sends = []

    def reserve(url):
        reservations.append(url)
        signal.set()

    def respond(request):
        sends.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b""), request=request)

    if cancel_before_reservation:
        signal.set()
    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(_cancellation(signal=signal), reserve_request=reserve):
            with pytest.raises(PackageCallCancelled):
                direct.get("https://example.com/")
        assert not raw.event_hooks["request"]

    assert sends == []
    assert len(reservations) == int(not cancel_before_reservation)


def test_denied_quota_prevents_transport_and_reports_original_cost() -> None:
    sends = []
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: sends.append(request))
    ) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(None, reserve_request=lambda _url: 3.5):
            with pytest.raises(RateLimitDeferred) as caught:
                direct.get("https://news.example.co.uk/article")

    assert sends == []
    assert caught.value.apex_hostname == "example.co.uk"
    assert caught.value.cost == 10
    assert caught.value.retry_after_seconds == 3.5


def test_quota_wait_rechecks_admission_and_sends_once_with_remaining_timeout(quota_clock) -> None:
    reservations = []
    delays = iter((3.0, 2.0, None))
    sends = []

    def reserve(url):
        reservations.append(url)
        return next(delays)

    def respond(request):
        sends.append((request.content, dict(request.extensions["timeout"])))
        return httpx.Response(200, stream=httpx.ByteStream(b"accepted"), request=request)

    with httpx.Client(transport=httpx.MockTransport(respond), timeout=17.0) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(_cancellation(deadline=112.0), reserve_request=reserve):
            response = direct.post("https://example.com/submit", body=b"once")

    assert response.body == b"accepted"
    assert reservations == ["https://example.com/submit"] * 3
    assert quota_clock.now == pytest.approx(105.0)
    assert sends == [(b"once", dict.fromkeys(("connect", "read", "write", "pool"), 7.0))]


def test_quota_wait_policy_is_local_to_each_operation_and_restored_after_nesting(quota_clock):
    reservations, sends = [], []

    def reserve(url):
        reservations.append(url)
        return 0.5 if reservations.count(url) == 1 else None

    def respond(request):
        sends.append(str(request.url))
        return httpx.Response(200, stream=httpx.ByteStream(b"accepted"))

    cancellation = _cancellation(deadline=110.0)
    with httpx.Client(transport=httpx.MockTransport(respond)) as raw, DirectHttpClient(raw) as direct:
        with direct.operation(cancellation, reserve_request=reserve, wait_for_quota=False):
            with pytest.raises(RateLimitDeferred):
                direct.get("https://example.com/outer-before")
            with direct.operation(cancellation, reserve_request=reserve):
                assert direct.post("https://example.com/inner", body=b"once").body == b"accepted"
            with pytest.raises(RateLimitDeferred):
                direct.post("https://example.com/outer-after", body=b"once")
    assert reservations == [
        "https://example.com/outer-before", "https://example.com/inner",
        "https://example.com/inner", "https://example.com/outer-after",
    ]
    assert sends == ["https://example.com/inner"]
    assert quota_clock.now == pytest.approx(100.5)


def test_zero_delay_denial_defers_without_spinning_or_starting_transport(quota_clock) -> None:
    reservations = []
    sends = []

    def reserve(url):
        reservations.append(url)
        assert len(reservations) == 1
        return 0.0

    with httpx.Client(transport=httpx.MockTransport(lambda request: sends.append(request))) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(_cancellation(deadline=110.0), reserve_request=reserve):
            with pytest.raises(RateLimitDeferred) as caught:
                direct.get("https://example.com/")

    assert reservations == ["https://example.com/"]
    assert sends == []
    assert quota_clock.now == 100.0
    assert caught.value.retry_after_seconds == 0.0


def test_cancellation_during_quota_wait_prevents_rereservation_and_send(quota_clock) -> None:
    signal = Event()
    reservations = []
    sends = []
    quota_clock.on_sleep = signal.set

    def reserve(url):
        reservations.append(url)
        return 3.0

    with httpx.Client(transport=httpx.MockTransport(lambda request: sends.append(request))) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(_cancellation(deadline=110.0, signal=signal), reserve_request=reserve):
            with pytest.raises(PackageCallCancelled):
                direct.get("https://example.com/")

    assert reservations == ["https://example.com/"]
    assert sends == []
    assert quota_clock.now < 103.0


@pytest.mark.parametrize("deadline", [None, float("inf"), 102.0, 103.5])
def test_quota_delay_without_sufficient_finite_operation_time_defers(deadline, quota_clock) -> None:
    sends = []
    with httpx.Client(transport=httpx.MockTransport(lambda request: sends.append(request))) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(_cancellation(deadline=deadline), reserve_request=lambda _url: 3.5):
            with pytest.raises(RateLimitDeferred) as caught:
                direct.get("https://example.com/")

    assert quota_clock.now == 100.0
    assert sends == []
    assert caught.value.retry_after_seconds == 3.5


def test_quota_wait_can_defer_after_another_request_wins_admission(quota_clock) -> None:
    delays = iter((2.0, 8.0))
    sends = []
    with httpx.Client(transport=httpx.MockTransport(lambda request: sends.append(request))) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(_cancellation(deadline=110.0), reserve_request=lambda _url: next(delays)):
            with pytest.raises(RateLimitDeferred) as caught:
                direct.get("https://example.com/")

    assert quota_clock.now == pytest.approx(102.0)
    assert sends == []
    assert caught.value.retry_after_seconds == 8.0


def test_quota_wait_does_not_hold_the_shared_http_pool_lock() -> None:
    waiting = Event()
    other_sent = Event()
    requests = []

    def reserve(url):
        if url.endswith("/waiting") and not other_sent.is_set():
            waiting.set()
            return 0.02
        return None

    def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/other":
            other_sent.set()
        return httpx.Response(200, stream=httpx.ByteStream(b""), request=request)

    def run(path):
        with direct.operation(_cancellation(deadline=time.monotonic() + 5), reserve_request=reserve):
            return direct.get("https://example.com/" + path)

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        direct = DirectHttpClient(raw)
        with ThreadPoolExecutor(max_workers=2) as executor:
            pending = executor.submit(run, "waiting")
            assert waiting.wait(timeout=2)
            assert executor.submit(run, "other").result(timeout=2).status_code == 200
            assert pending.result(timeout=2).status_code == 200

    assert requests == ["/other", "/waiting"]


def test_redirects_keep_one_initial_reservation() -> None:
    reservations = []
    sends = []

    def respond(request):
        sends.append(str(request.url))
        if len(sends) == 1:
            return httpx.Response(
                302, stream=httpx.ByteStream(b""),
                     headers={"Location": "https://other.example/final"}, request=request
            )
        return httpx.Response(200, stream=httpx.ByteStream(b""), request=request)

    with httpx.Client(
        transport=httpx.MockTransport(respond), follow_redirects=True
    ) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(None, reserve_request=reservations.append):
            response = direct.get("https://example.com/initial")
        assert not raw.event_hooks["request"]

    assert response.final_url == "https://other.example/final"
    assert len(sends) == 2
    assert reservations == ["https://example.com/initial"]


def test_redirect_stops_when_the_operation_is_cancelled() -> None:
    signal = Event()
    sends = []

    def respond(request):
        sends.append(request)
        signal.set()
        return httpx.Response(
            302, stream=httpx.ByteStream(b""),
                 headers={"Location": "https://example.com/next"}, request=request
        )

    with httpx.Client(
        transport=httpx.MockTransport(respond), follow_redirects=True
    ) as raw:
        with DirectHttpClient(raw).operation(_cancellation(signal=signal)) as direct:
            with pytest.raises(PackageCallCancelled):
                direct.get("https://example.com/initial")

    assert len(sends) == 1


def test_concurrent_operations_share_pool_but_isolate_cookies_and_cancellation() -> None:
    barrier = Barrier(2)
    observed = {}
    reservations = []
    signal = Event()

    def respond(request):
        run = request.url.path.split("/")[1]
        observed.setdefault(run, []).append(request.headers.get("cookie"))
        return httpx.Response(
            200, stream=httpx.ByteStream(b""),
                 headers={"Set-Cookie": f"sid={run}; Path=/"}, request=request
        )

    def run(name):
        with direct.operation(
            _cancellation(signal=signal if name == "a" else None),
            reserve_request=lambda _url: reservations.append(name),
        ):
            direct.get(f"https://example.com/{name}/first")
            barrier.wait(timeout=2)
            if name == "a":
                signal.set()
            barrier.wait(timeout=2)
            if name == "a":
                with pytest.raises(PackageCallCancelled):
                    direct.get(f"https://example.com/{name}/second")
            else:
                direct.get(f"https://example.com/{name}/second")

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        direct = DirectHttpClient(raw)
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(run, name) for name in ("a", "b")]
            for future in futures:
                future.result(timeout=5)
        assert not raw.is_closed
        assert not raw.cookies
        assert not raw.event_hooks["request"]
    assert observed == {"a": [None], "b": [None, "sid=b"]}
    assert sorted(reservations) == ["a", "b", "b"]


def test_cancelled_body_read_closes_response_stream() -> None:
    signal = Event()

    class Stream(httpx.SyncByteStream):
        closed = False

        def __iter__(self):
            yield b"first"
            signal.set()
            yield b"cancelled"

        def close(self):
            self.closed = True

    stream = Stream()
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, stream=stream, request=request)
    )) as raw:
        with DirectHttpClient(raw).operation(_cancellation(signal=signal)) as direct:
            with pytest.raises(PackageCallCancelled):
                direct.get("https://example.com/")
    assert stream.closed
