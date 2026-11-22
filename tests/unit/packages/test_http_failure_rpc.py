from __future__ import annotations

from contextlib import closing

import httpx
import pytest

from aichiver.infra.http import DirectHttpClient
from aichiver.packages.contracts import PackageCallFailed
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot
from site_package_sdk import FetchError, PeriodicResult, ProcessUrlResult, RateLimitDeferred, RedirectLimitError
from tests.helpers.runtime_environment import environment


@pytest.mark.parametrize("delay, expected", [(17.25, 18), (0.0, 1), (100_000.0, 100_000)])
def test_uncaught_quota_retains_fields_and_defers_scheduled_calls_without_diagnosis(tmp_path, delay, expected):
    source = tmp_path / "package"
    source.mkdir()
    (source / "router.py").write_text('''
from site_package_sdk import RateLimitDeferred, expose
host = expose("tests.host")
def select(url, function_name, kwargs):
    if function_name == "inspect":
        try:
            host("deny")
        except RateLimitDeferred as failure:
            return host("inspect", failure)
    return host("deny")
''')
    (source / "periodic.py").write_text('''
from site_package_sdk import expose
def refresh(): return expose("tests.host")("deny")
''')
    reports = []

    def host(package_id, name, failure=None):
        assert package_id == 1
        if name == "deny":
            raise RateLimitDeferred("blocked.example", delay, 10)
        assert isinstance(failure, RateLimitDeferred)
        return failure.apex_hostname, failure.retry_after_seconds, failure.cost

    snapshot = RuntimeSnapshot(1, source, "quota-rpc")
    with closing(PackageRuntime(
        lambda _package: snapshot, environment_factory=environment(host=host),
        failure_handler=lambda *args: reports.append(args),
    )) as runtime:
        assert runtime.call(1, "router", "inspect", {}) == ("blocked.example", delay, 10)
        assert runtime.call(1, "periodic", "refresh", {}) == PeriodicResult.deferred(
            "rate_limited", retry_after_seconds=expected,
        )
        assert runtime.call(1, "router", "process_url", {}) == ProcessUrlResult.deferred(
            "rate_limited", retry_after_seconds=min(86_400, expected),
        )
        # Other callers receive the original control outcome without package diagnosis.
        with pytest.raises(RateLimitDeferred) as caught:
            runtime.call(1, "router", "other", {})
        assert (caught.value.apex_hostname, caught.value.retry_after_seconds, caught.value.cost) == (
            "blocked.example", delay, 10,
        )
        assert "router.py" in caught.value.remote_traceback
        assert reports == []
        assert runtime.status_snapshot()["active_count"] == 0


@pytest.mark.parametrize("with_response", [False, True])
def test_fetch_error_crosses_real_cell_rpc_with_response_and_original_failure_kind(tmp_path, with_response):
    source = tmp_path / "package"
    source.mkdir()
    (source / "router.py").write_text('''
from site_package_sdk import FetchError, expose
host = expose("tests.host")

def select(url, function_name, kwargs):
    try:
        host("fetch", url)
    except FetchError as failure:
        if function_name == "uncaught":
            raise
        return host("inspect", failure)
''')
    snapshot = RuntimeSnapshot(1, source, "partial-http-rpc")

    def respond(request):
        cause = httpx.ReadTimeout("source stalled", request=request)
        if not with_response:
            raise cause

        class Stream(httpx.SyncByteStream):
            def __iter__(self):
                yield b"\x1f\x8bpartial"
                raise cause

        return httpx.Response(200, stream=Stream(), headers={"Content-Encoding": "gzip"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        direct = DirectHttpClient(raw)

        def host(package_id, name, value):
            assert package_id == 1
            if name == "fetch":
                with direct.operation(None):
                    return direct.get(value)
            assert name == "inspect"
            assert isinstance(value, FetchError)
            assert isinstance(value, httpx.TransportError)
            assert isinstance(value.cause, httpx.ReadTimeout)
            assert value.__cause__ is value.cause
            assert value.request is value.cause.request
            return (
                value.error_kind,
                str(value.request.url),
                None if value.partial_response is None else value.partial_response.body,
            )

        with closing(PackageRuntime(
            lambda _package_id: snapshot, environment_factory=environment(host=host),
        )) as runtime:
            url = "https://example.com/partial"
            assert runtime.call(1, "router", "caught", {}, url=url) == (
                "ReadTimeout", url, b"\x1f\x8bpartial" if with_response else None,
            )
            with pytest.raises(PackageCallFailed) as raised:
                runtime.call(1, "router", "uncaught", {}, url=url)
            assert raised.value.error_kind == "ReadTimeout"
            assert "source stalled" in raised.value.remote_message


def test_redirect_limit_response_survives_real_cell_rpc_and_remains_distinct_from_transport_failure(tmp_path):
    source = tmp_path / "package"
    source.mkdir()
    (source / "router.py").write_text('''
from site_package_sdk import RedirectLimitError, expose
host = expose("tests.host")
def select(url, function_name, kwargs):
    try:
        host("fetch", url)
    except RedirectLimitError as failure:
        if function_name == "uncaught":
            raise
        return host("inspect", failure)
''')
    snapshot = RuntimeSnapshot(1, source, "redirect-limit-rpc")

    def respond(request):
        return httpx.Response(301, stream=httpx.ByteStream(b"unread"), headers={
            "Location": "/again", "Content-Type": "text/html; charset=UTF-8",
        })

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True, max_redirects=1) as raw:
        def host(package_id, name, value):
            if name == "fetch":
                with DirectHttpClient(raw).operation(None) as direct:
                    return direct.get(value)
            assert package_id == 1 and name == "inspect"
            assert isinstance(value, RedirectLimitError)
            assert isinstance(value, httpx.TooManyRedirects)
            assert not isinstance(value, httpx.TransportError)
            return value.partial_response

        with closing(PackageRuntime(
            lambda package_id: snapshot, environment_factory=environment(host=host),
        )) as runtime:
            url = "https://example.com/start"
            response = runtime.call(1, "router", "caught", {}, url=url)
            assert response.status_code == 301 and response.body == b""
            assert response.requested_url == url and response.final_url == "https://example.com/again"
            assert response.headers["content-type"] == "text/html; charset=UTF-8"
            with pytest.raises(PackageCallFailed) as raised:
                runtime.call(1, "router", "uncaught", {}, url=url)
            assert raised.value.error_kind == "RedirectLimitError"
