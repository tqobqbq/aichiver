from __future__ import annotations

from contextlib import closing

import httpx
import pytest

from aichiver.infra.http import DirectHttpClient
from aichiver.packages.contracts import PackageCallFailed
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot
from site_package_sdk import FetchError
from tests.helpers.runtime_environment import environment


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
