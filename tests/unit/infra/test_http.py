from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from threading import Barrier, Event
import time
from types import SimpleNamespace

import httpx
import pytest

from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.cell import RunCancellation
from aichiver.packages.contracts import PackageCallCancelled


def _cancellation(deadline=None, signal=None):
    cancellation = RunCancellation(signal)
    cancellation.deadline = deadline
    return cancellation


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
            with DirectHttpClient() as client:
                response = client.get(f"http://127.0.0.1:{server.server_port}/")
            assert response.status_code == 200
            assert response.body == b"direct site response"
        finally:
            server.shutdown()
            worker.join()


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
            return httpx.Response(302, headers={"location": "/final"})
        return httpx.Response(200, stream=Body())

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(
            _cancellation(deadline=120), reserve_request=lambda _url: next(reservations),
        ):
            response = direct.get("https://example.com/start")

    assert response.body == b"response"
    assert response.final_url == "https://example.com/final"
    assert quota_clock.now == pytest.approx(106.0)
    assert response.finished_at == finished_at
    assert response.elapsed_ns == 1_000_000_000


@pytest.mark.parametrize("requested, expected", [(None, 17.0), (2.5, 2.5)])
def test_long_operation_preserves_the_request_timeout(requested, expected) -> None:
    observed = []

    def respond(request):
        observed.append(request.extensions["timeout"])
        return httpx.Response(200, request=request)

    with httpx.Client(transport=httpx.MockTransport(respond), timeout=17.0) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(_cancellation(deadline=time.monotonic() + 7200)):
            direct.get("https://example.com/", timeout_seconds=requested)

    assert observed == [dict.fromkeys(("connect", "read", "write", "pool"), expected)]


def test_operation_deadline_only_shortens_each_timeout_phase() -> None:
    observed = []

    def respond(request):
        observed.append(request.extensions["timeout"])
        return httpx.Response(200, request=request)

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
            200, headers={"Set-Cookie": "sid=current; Path=/"}, request=request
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
            200, headers={"Set-Cookie": "sid=current; Path=/"}, request=request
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
            kwargs["transport"] = httpx.MockTransport(lambda _request: httpx.Response(200, content=b"direct"))
            created.append(kwargs)
        return client_type(**kwargs)

    monkeypatch.setenv("HTTPS_PROXY", "http://environment-proxy.test:8080")
    with client_type(transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=b"default"))) as raw:
        with DirectHttpClient(raw) as direct:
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
        with DirectHttpClient(raw) as direct:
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
        return httpx.Response(200, request=request)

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
        return httpx.Response(200, content=b"accepted", request=request)

    with httpx.Client(transport=httpx.MockTransport(respond), timeout=17.0) as raw:
        direct = DirectHttpClient(raw)
        with direct.operation(_cancellation(deadline=112.0), reserve_request=reserve):
            response = direct.post("https://example.com/submit", body=b"once")

    assert response.body == b"accepted"
    assert reservations == ["https://example.com/submit"] * 3
    assert quota_clock.now == pytest.approx(105.0)
    assert sends == [(b"once", dict.fromkeys(("connect", "read", "write", "pool"), 7.0))]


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
        return httpx.Response(200, request=request)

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
                302, headers={"Location": "https://other.example/final"}, request=request
            )
        return httpx.Response(200, request=request)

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
            302, headers={"Location": "https://example.com/next"}, request=request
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
            200, headers={"Set-Cookie": f"sid={run}; Path=/"}, request=request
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
