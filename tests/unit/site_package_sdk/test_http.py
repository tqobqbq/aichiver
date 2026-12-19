import asyncio
import gzip
import json

import brotli
import httpx
import pytest
import requests
from aisolver import Solver

from aichiver.archive.writer import CaptureWriter
from aichiver.infra.http import DirectHttpClient
from site_package_sdk import FetchRequest, HttpResult, aio, http
from tests.helpers.sdk_host import capabilities, sdk_call


@pytest.mark.parametrize(("status", "headers", "body", "provider"), [
    (403, {}, b'<html><title>Just a moment...</title><script>window._cf_chl_opt={}</script></html>',
     "cloudflare"),
    (200, {"cf-mitigated": "challenge"}, b"", "cloudflare"),
    (200, {}, b'<html><form><div class="h-captcha" data-sitekey="form"></div></form></html>', None),
    (429, {}, b"<html>Too Many Requests</html>", None),
    (503, {}, b"<html><title>Internet Archive: Temporarily Offline</title></html>", None),
])
def test_request_detects_without_an_action_or_another_send(status, headers, body, provider):
    sent = []
    wire = brotli.compress(body)

    def respond(request):
        sent.append(request)
        return httpx.Response(status, headers={"Content-Type": "text/html", "Content-Encoding": "br", **headers},
                              stream=httpx.ByteStream(wire))

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as raw,
        DirectHttpClient(raw).operation(None) as client,
        sdk_call(capabilities(http=client)) as host,
    ):
        result = http.request(FetchRequest("https://example.org/"))
    assert host.names() == ["http.request"] and len(sent) == 1
    assert result.original.challenge_provider == provider
    assert result.original.body == wire
    assert result.response.status_code == status and result.response.content == body
    assert result.response.headers["content-encoding"] == "br"


def test_header_challenge_preserves_even_an_invalid_compressed_body():
    def respond(request):
        return httpx.Response(403, headers={
            "cf-mitigated": "challenge", "Content-Type": "text/html", "Content-Encoding": "gzip",
        }, stream=httpx.ByteStream(b"bad gzip"))

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as raw,
        DirectHttpClient(raw).operation(None) as client,
    ):
        response = client.get("https://example.org/")
    assert response.challenge_provider == "cloudflare"
    assert response.body == b"bad gzip"


def test_passive_detection_samples_html_but_package_rules_see_the_full_response(monkeypatch):
    seen = []
    body = b"<html>" + b"x" * 150_000 + b"</html>"
    wire = gzip.compress(body)

    def respond(request):
        return httpx.Response(200, headers={"Content-Type": "text/html", "Content-Encoding": "gzip"},
                              stream=httpx.ByteStream(wire))

    monkeypatch.setattr("aisolver.detect_challenge", lambda r: seen.append(len(r.content)))
    solver = Solver({lambda r: seen.append(len(r.content)) or False: []})
    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as raw,
        DirectHttpClient(raw).operation(None) as client,
        sdk_call(capabilities(http=client)),
    ):
        result = http.request(FetchRequest("https://example.org/"), solver=solver)
    assert seen == [128 * 1024, len(body)]
    assert result.original.body == wire and result.response.content == body


def test_package_solver_preserves_rule_order_and_raw_post_response():
    events = []

    def detect(response):
        events.append(response.content)
        return response.status_code == 202

    def skip(response):
        events.append("skip")

    def replace(response):
        assert response.request.method == "POST"
        assert response.request.body == b"query"
        assert response.request.headers["content-type"] == "text/plain"
        assert response.headers["x-state"] == "queued"
        assert response.text == "受付"
        out = requests.Response()
        out.status_code = 200
        out._content = b"ready"
        return out

    solver = Solver([])
    solver.add_rule(detect, [skip, replace])
    wire = brotli.compress("受付".encode())

    def respond(request):
        assert request.content == b"query" and request.headers["Content-Type"] == "text/plain"
        return httpx.Response(202, headers={
            "Content-Type": "text/plain; charset=utf-8", "Content-Encoding": "br", "X-State": "queued",
        }, stream=httpx.ByteStream(wire))

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as raw,
        DirectHttpClient(raw).operation(None) as client,
        sdk_call(capabilities(http=client)) as host,
    ):
        request = FetchRequest("https://example.org/job", method="POST", body=b"query", content_type="text/plain")
        result = http.request(request, solver=solver)
    assert events == ["受付".encode(), "skip", b"ready"]
    assert host.names() == ["http.request"] and "solver" not in host.calls[0][2]
    assert result.original.status_code == 202 and result.original.body == wire
    assert result.response.status_code == 200 and result.response.content == b"ready"


def test_httpx_options_and_http_shortcuts_share_host_request_and_quota():
    sent, charged = [], []

    def respond(request):
        sent.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b"ok"))

    url = "https://example.org/items"
    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as raw,
        DirectHttpClient(raw).operation(None, reserve_request=charged.append) as client,
        sdk_call(capabilities(http=client)) as host,
    ):
        query = http.get(url, params={"q": "a b", "page": 2}, timeout=4.5,
                         cookies={"sid": "one"}, headers={"accept": "application/json"})
        post = http.post(url, json={"name": "测试"}, auth=("user", "pwd"))
        form = http.request("POST", url, data={"q": "a b", "tag": ["x", "y"]})
        upload = http.request(method="post", url=url, files={"file": ("sample.txt", b"sample")})
    assert host.names() == ["http.get", "http.post", "http.request", "http.request"]
    assert charged == [str(req.url) for req in sent]
    assert query.requested_url == url + "?q=a+b&page=2"
    assert sent[0].headers["cookie"] == "sid=one" and sent[0].headers["accept"] == "application/json"
    assert sent[0].extensions["timeout"]["read"] == 4.5
    assert sent[1].headers["authorization"].startswith("Basic ")
    assert post.request_content_type == "application/json"
    assert post.request_body == sent[1].content and json.loads(post.request_body) == {"name": "测试"}
    assert form.original.request_body == sent[2].content == b"q=a+b&tag=x&tag=y"
    assert form.original.request_content_type == "application/x-www-form-urlencoded"
    assert upload.original.request_body == sent[3].content
    assert b'filename="sample.txt"' in sent[3].content
    assert upload.original.request_content_type.startswith("multipart/form-data; boundary=")


@pytest.mark.parametrize("method", ["HEAD", "OPTIONS", "PUT", "PATCH", "DELETE"])
def test_other_methods_use_the_same_quota_and_cannot_be_archived(method):
    sent, charged = [], []

    def respond(request):
        sent.append(request)
        return httpx.Response(204, stream=httpx.ByteStream(b""))

    url = "https://example.org/items/1"
    options = {"content": b"payload"} if method in {"PATCH", "PUT"} else {}
    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as raw,
        DirectHttpClient(raw).operation(None, reserve_request=charged.append) as client,
        sdk_call(capabilities(http=client)),
    ):
        result = asyncio.run(aio.http.request(method, url, **options))
    assert charged == [url]
    assert sent[0].method == result.original.request_method == result.response.request.method == method
    assert sent[0].content == options.get("content", b"")
    with pytest.raises(ValueError, match="GET.*POST"):
        CaptureWriter(None, storage=None).store(result.original)


def test_httpx_overrides_an_existing_fetch_request_without_losing_other_headers():
    template = FetchRequest(
        "https://example.org/", method="POST", body=b"old", content_type="text/plain",
        headers={"X-Page": "one", "Accept": "text/plain"}, timeout_seconds=5,
    )

    def respond(request):
        assert request.headers["x-page"] == "one"
        assert request.headers.get_list("accept") == ["application/json"]
        assert request.extensions["timeout"]["read"] == 12
        assert request.headers["content-type"] == "application/json"
        assert json.loads(request.content) == {"page": 2}
        return httpx.Response(200, stream=httpx.ByteStream(b"ok"))

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as raw,
        DirectHttpClient(raw).operation(None) as client,
        sdk_call(capabilities(http=client)),
    ):
        result = http.request(template, headers={"accept": "application/json"}, timeout=12, json={"page": 2})
    assert result.original.request_content_type == "application/json"
    assert template.headers["Accept"] == "text/plain" and template.body == b"old"


@pytest.mark.parametrize("method", ["get", "post"])
def test_shortcuts_keep_custom_solver_and_delay_functions_local(method):
    events = []

    def respond(request):
        events.append(request.method)
        return httpx.Response(202, stream=httpx.ByteStream(b"pending"))

    def delay():
        events.append("delay")
        return 0

    def action(response):
        events.append(response.content)

    solver = Solver({lambda r: r.status_code == 202: [action]})
    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as raw,
        DirectHttpClient(raw, request_delay=lambda: pytest.fail("overridden")).operation(
            None, reserve_request=lambda url: events.append("quota"),
        ) as client,
        sdk_call(capabilities(http=client)) as host,
    ):
        result = getattr(http, method)("https://example.org/", delay_seconds=delay, solver=solver)
    assert events == ["delay", "quota", method.upper(), b"pending"]
    assert host.calls[0][2] == {"delay_seconds": 0}
    assert isinstance(result, HttpResult) and result.response.status_code == 202
