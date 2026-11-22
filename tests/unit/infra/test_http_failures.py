from __future__ import annotations

from datetime import UTC, datetime
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

import httpx
import pytest

from aichiver.infra.http import DirectHttpClient
from aichiver.packages.cell import RunCancellation
from aichiver.packages.contracts import PackageCallCancelled
from site_package_sdk import FetchError, RedirectLimitError
from site_package_sdk import http
from site_package_sdk.rpc import decode, encode, error_message, raise_remote


class FailingStream(httpx.SyncByteStream):
    def __init__(self, chunks, failure):
        self.chunks = chunks
        self.failure = failure
        self.closed = False

    def __iter__(self):
        yield from self.chunks
        raise self.failure

    def close(self):
        self.closed = True


@pytest.mark.parametrize("chunked", [False, True])
def test_real_http_disconnect_retains_raw_entity_without_transfer_framing(chunked):
    received = b"\x1f\x8b\x08raw bytes"

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            if chunked:
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.send_header("Content-Length", str(len(received) + 10))
            self.end_headers()
            self.wfile.write(
                f"{len(received):x}\r\n".encode() + received + b"\r\n" if chunked else received,
            )
            self.wfile.flush()
            self.close_connection = True

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with DirectHttpClient() as direct, direct.operation(None) as client:
                with pytest.raises(FetchError) as raised:
                    client.get(f"http://127.0.0.1:{server.server_port}/incomplete")
            assert raised.value.error_kind == "RemoteProtocolError"
            assert raised.value.partial_response.body == received
            assert raised.value.partial_response.status_code == 200
            assert raised.value.partial_response.content_encoding == "gzip"
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize("failure_type", [httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError])
@pytest.mark.parametrize("chunk_count", [0, 1, 3])
@pytest.mark.parametrize("method", ["get", "post"])
def test_failed_read_preserves_exact_received_entity_and_response_metadata(
    failure_type, chunk_count, method,
):
    compressed = gzip.compress(b"original body" * 50)
    chunks = [compressed[:3], compressed[3:8], compressed[8:13]][:chunk_count]
    cause = failure_type("stream interrupted")
    stream = FailingStream(chunks, cause)

    def respond(request):
        cause.request = request
        return httpx.Response(200, stream=stream, headers={
            "Content-Type": "Text/Plain; Charset=UTF-8",
            "Content-Encoding": "gzip",
            "Content-Length": str(len(compressed)),
            "Set-Cookie": "sid=partial; Path=/; HttpOnly",
        })

    before = datetime.now(UTC)
    with httpx.Client(transport=httpx.MockTransport(respond)) as raw, DirectHttpClient(raw).operation(None) as client:
        options = {"body": b"sent", "content_type": "text/plain"} if method == "post" else {}
        with pytest.raises(FetchError, match="stream interrupted") as raised:
            getattr(client, method)("https://example.com/partial", **options)
    failure = raised.value
    assert failure.cause is cause
    assert failure.__cause__ is cause
    assert failure.error_kind == failure_type.__name__
    response = failure.partial_response
    assert response is not None
    assert response.body == b"".join(chunks)
    assert response.status_code == 200
    assert response.requested_url == response.final_url == "https://example.com/partial"
    assert response.request_method == method.upper()
    assert response.request_body == (b"sent" if method == "post" else None)
    assert response.request_content_type == ("text/plain" if method == "post" else None)
    assert response.content_type == 'text/plain; charset="UTF-8"'
    assert response.content_encoding == "gzip"
    assert response.headers["content-length"] == str(len(compressed))
    assert response.cookies[0]["value"] == "partial"
    assert response.cookies[0]["httpOnly"] is True
    assert before <= response.finished_at <= datetime.now(UTC)
    assert response.elapsed_ns > 0
    assert stream.closed


@pytest.mark.parametrize("failure_type", [httpx.ConnectError, httpx.ConnectTimeout])
def test_failure_before_response_headers_has_no_partial_response(failure_type):
    cause = failure_type("connection failed")

    def respond(request):
        cause.request = request
        raise cause

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw, DirectHttpClient(raw).operation(None) as client:
        with pytest.raises(FetchError) as raised:
            client.get("https://example.com/offline")
    assert raised.value.partial_response is None
    assert raised.value.cause is cause
    assert raised.value.error_kind == failure_type.__name__


def test_failed_redirect_connection_does_not_inherit_previous_response():
    stream = httpx.ByteStream(b"prior redirect body")
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/initial":
            return httpx.Response(302, stream=stream, headers={"Location": "/offline"})
        raise httpx.ConnectError("redirect connection failed", request=request)

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as raw, DirectHttpClient(raw).operation(None) as client:
        with pytest.raises(FetchError) as raised:
            client.get("https://example.com/initial")
    assert requests == ["/initial", "/offline"]
    assert raised.value.partial_response is None


@pytest.mark.parametrize("method,status", [("GET", 301), ("POST", 302), ("POST", 307)])
def test_redirect_limit_preserves_original_request_last_headers_without_reading_body(method, status):
    requests, streams = [], []

    def respond(request):
        requests.append((request.method, str(request.url), request.content))
        stream = FailingStream([], AssertionError("redirect body must not be read"))
        streams.append(stream)
        return httpx.Response(status, stream=stream, headers={
            "Location": f"/hop-{len(requests)}", "Content-Type": "Text/HTML; charset=Shift_JIS",
            "Content-Encoding": "gzip", "Content-Length": "1000000",
        })

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True, max_redirects=2) as raw, DirectHttpClient(raw).operation(None) as client:
        with pytest.raises(RedirectLimitError) as raised:
            options = {"body": b"query", "content_type": "text/plain"} if method == "POST" else {}
            getattr(client, method.lower())("https://example.com/start", **options)
    failure = raised.value
    assert isinstance(failure, httpx.TooManyRedirects) and not isinstance(failure, httpx.TransportError)
    assert len(requests) == 3 and all(stream.closed for stream in streams)
    assert str(failure.request.url) == "https://example.com/hop-3"  # Not sent.
    response = failure.partial_response
    assert response.requested_url == "https://example.com/start"
    assert response.final_url == "https://example.com/hop-2"
    assert response.request_method == method and response.status_code == status
    assert response.request_body == (b"query" if method == "POST" else None)
    assert response.content_type == 'text/html; charset="Shift_JIS"'
    assert response.headers["content-length"] == "1000000"
    assert response.content_encoding == "gzip" and response.body == b""
    if method == "POST":
        assert [x[0] for x in requests] == (["POST"] * 3 if status == 307 else ["POST", "GET", "GET"])


@pytest.mark.parametrize("failure_hop", ["/initial", "/final"])
def test_redirect_read_failure_retains_only_failed_hop_bytes(failure_hop):
    requests = []
    stream = FailingStream([b"failed hop"], httpx.ReadTimeout("stalled"))

    def respond(request):
        requests.append(request.url.path)
        redirect = request.url.path == "/initial"
        return httpx.Response(
            302 if redirect else 200,
            stream=stream if request.url.path == failure_hop else httpx.ByteStream(b"earlier hop"),
            headers={"Location": "/final"} if redirect else {},
        )

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as raw, DirectHttpClient(raw).operation(None) as client:
        if failure_hop == "/initial":
            response = client.get("https://example.com/initial")
            assert response.body == b"earlier hop" and response.status_code == 200
            assert requests == ["/initial", "/final"] and stream.closed
            return  # Redirect bodies are never read, so their read errors cannot fire.
        with pytest.raises(FetchError) as raised:
            client.get("https://example.com/initial")
    response = raised.value.partial_response
    assert response.requested_url == "https://example.com/initial"
    assert response.final_url == "https://example.com" + failure_hop
    assert response.body == b"failed hop"
    assert response.status_code == (302 if failure_hop == "/initial" else 200)
    assert requests == (["/initial"] if failure_hop == "/initial" else ["/initial", "/final"])
    assert stream.closed


def test_empty_successful_response_is_not_a_transport_failure():
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, stream=httpx.ByteStream(b"")),
    )) as raw, DirectHttpClient(raw).operation(None) as client:
        response = client.get("https://example.com/empty")
    assert response.body == b""
    assert response.status_code == 200


def test_cancellation_during_response_read_propagates_without_wrapping():
    signal = Event()

    class Stream(httpx.SyncByteStream):
        closed = False

        def __iter__(self):
            yield b"already received"
            signal.set()
            yield b"cancelled"

        def close(self):
            self.closed = True

    stream = Stream()
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, stream=stream),
    )) as raw:
        with DirectHttpClient(raw).operation(RunCancellation(signal)) as direct:
            with pytest.raises(PackageCallCancelled):
                direct.get("https://example.com/cancel")
    assert stream.closed


def test_unknown_stream_programming_error_propagates_without_wrapping():
    failure = AssertionError("broken transport implementation")
    stream = FailingStream([b"received"], failure)
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, stream=stream),
    )) as raw, DirectHttpClient(raw).operation(None) as client:
        with pytest.raises(AssertionError) as raised:
            client.get("https://example.com/broken")
    assert raised.value is failure
    assert stream.closed


@pytest.mark.parametrize("with_response", [False, True])
def test_fetch_error_rpc_round_trip_preserves_cause_and_partial_response(with_response):
    cause = httpx.ReadTimeout("peer stopped sending")

    def respond(request):
        cause.request = request
        if not with_response:
            raise cause
        return httpx.Response(200, stream=FailingStream([b"\x1f\x8braw"], cause), headers={
            "Content-Encoding": "gzip", "Set-Cookie": "sid=partial; Path=/",
        })

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw, DirectHttpClient(raw).operation(None) as client:
        try:
            client.get("https://example.com/stalled")
        except FetchError as failure:
            message = decode(encode(error_message(failure)))
    assert http.FetchError is FetchError
    with pytest.raises(FetchError, match="peer stopped sending") as raised:
        raise_remote(message)
    restored = raised.value
    assert isinstance(restored, httpx.TransportError)
    assert restored.error_kind == "ReadTimeout"
    assert isinstance(restored.cause, httpx.ReadTimeout)
    assert restored.__cause__ is restored.cause
    assert str(restored.cause.request.url) == "https://example.com/stalled"
    assert restored.request is restored.cause.request
    if with_response:
        assert restored.partial_response.body == b"\x1f\x8braw"
        assert restored.partial_response.content_encoding == "gzip"
        assert restored.partial_response.cookies[0]["value"] == "partial"
    else:
        assert restored.partial_response is None
    assert "ReadTimeout: peer stopped sending" in restored.__notes__[0]
