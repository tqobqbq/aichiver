from __future__ import annotations

from tests.helpers.sdk_host import run

import gzip
import json

import httpx
import pytest

from site_package_sdk import (
    ArchiveReadResult, CaptureRef, DefaultSiteScript, FetchError, FetchedResponse,
    ProcessUrlRequest, RenderResult,
)
from tests.helpers.sdk_host import sdk_call


URL = "https://example.com/item"


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("cause, raw, kind", [
    (httpx.ConnectError, None, "network_error"),
    (httpx.ReadTimeout, b"", "timeout"),
    (httpx.ReadError, b"\x00\xffpartial body", "network_error"),
    (httpx.LocalProtocolError, b"\x00\xffpartial body", "runtime_error"),
])
def test_manual_capture_retains_failure_evidence_without_changing_exception(method, cause, raw, kind):
    body = b"query=example" if method == "POST" else b""
    content_type = "text/plain" if method == "POST" else None
    partial = None if raw is None else FetchedResponse(
        requested_url=URL, request_method=method, request_body=body if method == "POST" else None,
        request_content_type=content_type, body=raw, status_code=200,
        content_type="text/html", final_url=URL,
    )
    failure = FetchError(cause("transport failed"), partial_response=partial)
    receipts = []
    observations = []

    def fetch(*args, **kwargs):
        raise failure

    with sdk_call({
        f"http.{method.lower()}": fetch,
        "archive.stage_failure": lambda request, **kwargs: receipts.append((request, kwargs)),
        "urls.stage_fetch_failure": lambda *args: observations.append(args),
    }), pytest.raises(FetchError) as raised:
        run(DefaultSiteScript().process_url(ProcessUrlRequest(
            URL, url_id=1, apex_domain_id=2, apex_hostname="example.com",
            method=method, body=body, content_type=content_type,
        )))

    assert raised.value is failure
    assert len(receipts) == 1
    request, evidence = receipts[0]
    assert (request.url, request.method, request.body, request.content_type) == (URL, method, body, content_type)
    assert evidence == {"error_kind": kind, "error_message": "transport failed", "response": partial}
    assert observations == ([(URL, failure)] if method == "GET" and kind == "runtime_error" else [])


@pytest.mark.parametrize("failure", [httpx.RequestError("unknown acquisition failure"),
                                    httpx.TooManyRedirects("no documented response"),
                                    ValueError("invalid request")])
def test_default_fetch_does_not_swallow_other_request_errors(failure):
    def fetch(*args, **kwargs):
        raise failure

    with sdk_call({"http.get": fetch}) as host, pytest.raises(type(failure)) as raised:
        run(DefaultSiteScript().process_url(ProcessUrlRequest(
            URL, url_id=1, apex_domain_id=2, apex_hostname="example.com",
        )))
    assert raised.value is failure
    assert host.names() == ["http.get"]


@pytest.mark.parametrize("body", [None, b"", b"<html>partial HTML"])
def test_render_failed_capture_returns_error_without_new_failure_side_effects(body):
    saved = ArchiveReadResult(body, "text/html", 200, URL, error_kind="network_error",
                              error_message="incomplete response")
    with sdk_call({"archive.read": lambda **kwargs: saved}) as host:
        result = DefaultSiteScript().render(URL, CaptureRef("get", 1))
    assert result.status_code == 502
    assert json.loads(result.body) == {"error": "network_error", "message": "incomplete response"}
    assert host.names() == ["archive.read"]


def test_render_bad_gzip_without_existing_failure_marker_returns_error():
    saved = ArchiveReadResult(b"invalid gzip", "text/html", 200, URL, content_encoding="gzip")
    with sdk_call({"archive.read": lambda **kwargs: saved}) as host:
        result = DefaultSiteScript().render(URL, CaptureRef("get", 1))
    assert result.status_code == 502
    assert json.loads(result.body)["error"] == "content_decoding_error"
    assert host.names() == ["archive.read"]


@pytest.mark.parametrize("error_type", [LookupError, KeyError, IndexError, RuntimeError])
def test_render_preserves_archive_lookup_exceptions_for_host_diagnosis(error_type):
    failure = error_type("archive lookup failed")

    def read(**kwargs):
        raise failure

    with sdk_call({"archive.read": read}), pytest.raises(error_type) as raised:
        DefaultSiteScript().render(URL, CaptureRef("get", 1))
    assert raised.value is failure


def test_render_good_gzip_decodes_without_changing_saved_bytes():
    body = b'<html><a href="/next">Next</a></html>'
    raw = gzip.compress(body)
    saved = ArchiveReadResult(raw, "text/html", 200, URL, content_encoding="gzip")
    with sdk_call({"archive.read": lambda **kwargs: saved}):
        result = DefaultSiteScript().render(URL, CaptureRef("get", 1))
    assert result == RenderResult(body, "text/html", 200)
    assert saved.body == raw
