import gzip

import httpx
import pytest

from aichiver.db.enums import UrlKind
from aichiver.infra.http import DirectHttpClient


class ObservedStream(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.reads = 0
        self.closed = False

    def __iter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    def close(self):
        self.closed = True


def test_installer_is_rejected_before_reading_any_body():
    stream = ObservedStream([b"this must not be consumed"])
    types = []
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, headers={
            "Content-Type": "application/octet-stream", "Content-Length": "2000000000",
            "Content-Disposition": 'attachment; filename="setup.exe"',
        }, stream=stream)

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        client = DirectHttpClient(raw)
        with client.operation(None, on_response_type=lambda r: types.append(r.url_kind) or False):
            response = client.get("https://e.test/download?id=1")
    assert len(requests) == 1
    assert types == [UrlKind.ATTACHMENT]
    assert stream.reads == 0 and stream.closed
    assert response.skip_reason == "response_not_admitted" and response.body == b""


@pytest.mark.parametrize("admitted", [False, True])
def test_unknown_page_candidate_reclassified_before_the_remaining_transfer(admitted):
    prefix, tail = b"%PDF-1.7\n", b"remaining PDF body"
    stream = ObservedStream([prefix, tail])
    gate_reads = []

    def gate(response):
        gate_reads.append(stream.reads)
        assert response.url_kind == UrlKind.ATTACHMENT
        return admitted

    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=stream))) as raw:
        with DirectHttpClient(raw).operation(None, on_response_type=gate) as client:
            response = client.get("https://e.test/no-extension")
    assert gate_reads == [1]
    assert stream.reads == (2 if admitted else 1)
    assert response.body == (prefix + tail if admitted else prefix)
    assert response.skip_reason == (None if admitted else "response_not_admitted")
    assert stream.closed


def test_encoded_html_sniff_retains_original_entity_and_reads_once(monkeypatch):
    document = b"<!doctype html><html><title>Test</title><body>content</body></html>"
    encoded = gzip.compress(document)
    stream = ObservedStream([encoded[:5], encoded[5:10], encoded[10:25], encoded[25:]])
    observations = []
    prefixes = []
    from aichiver.url_kinds import classify_response

    def classify(*args, prefix=b"", **kwargs):
        prefixes.append(prefix)
        return classify_response(*args, prefix=prefix, **kwargs)

    monkeypatch.setattr("aichiver.infra.http.classify_response", classify)
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
        200, headers={"Content-Encoding": "gzip"}, stream=stream,
    ))) as raw:
        with DirectHttpClient(raw).operation(None, on_response_type=lambda r: observations.append(r.url_kind) or True) as client:
            response = client.get("https://e.test/document")
    assert observations == [UrlKind.PAGE]
    assert response.body == encoded
    assert response.decoded_body() == document
    assert stream.reads == 4 and stream.closed
    assert prefixes.count(b"") == 1
    assert response.content_type is None and response.effective_mime_type == "text/html"


def test_final_response_controls_type_without_consuming_redirect_body():
    redirect, target = ObservedStream([b"unused redirect body"]), ObservedStream([b"image bytes"])
    requests = []
    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(302, headers={"Location": "/target"}, stream=redirect)
        return httpx.Response(200, headers={"Content-Type": "image/png"}, stream=target)
    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            response = client.get("https://e.test/page.html")
    assert response.url_kind == UrlKind.RESOURCE
    assert len(requests) == 2 and redirect.reads == 0 and target.reads == 1
    assert redirect.closed and target.closed


def test_first_nosniff_header_is_used_instead_of_coalesced_header():
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
        200, headers=[("X-Content-Type-Options", "nosniff"), ("X-Content-Type-Options", "sniff")],
        stream=ObservedStream([b"<!doctype html><title>Do not sniff</title>"]),
    ))) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            response = client.get("https://e.test/document")
    assert response.url_kind == UrlKind.ATTACHMENT
