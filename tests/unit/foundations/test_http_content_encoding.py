from tests.helpers.sdk_host import run, analysis_context
from dataclasses import replace
import gzip
import zlib

import brotli
import pytest
import zstandard

from aichiver.http_content_encoding import ContentDecodingError, decode_http_body
from aichiver.http_content_type import (
    encode_response_content_type_identity,
    normalize_content_type_header,
    split_response_content_type_identity,
)
from site_package_sdk import (
    DefaultSiteScript, FetchedResponse, ProcessUrlRequest, ProcessUrlResult, create_url_process_state,
)
from aichiver.crawl.analysis.discovery import decode_page
from tests.helpers.sdk_host import sdk_call


@pytest.mark.parametrize("coding, encode", [
    ("gzip", gzip.compress),
    ("deflate", zlib.compress),
    ("deflate", lambda body: zlib.compress(body)[2:-4]),
    ("br", brotli.compress),
    ("zstd", zstandard.ZstdCompressor().compress),
    ("GZip, Br", lambda body: brotli.compress(gzip.compress(body))),
])
def test_explicit_decoding_preserves_the_entity(coding, encode):
    original = b"<h1>page</h1>\x00\xff" * 3
    entity = encode(original)
    assert decode_http_body(entity, coding) == original


def test_concatenated_zstd_frames_and_truncated_frame():
    encode = zstandard.ZstdCompressor().compress
    first, second = encode(b"first"), encode(b"second")
    assert decode_http_body(first + second, "zstd") == b"firstsecond"
    with pytest.raises(ContentDecodingError, match="incomplete"):
        decode_http_body(first + second[:-1], "zstd")


@pytest.mark.parametrize("coding", ["gzip", "deflate", "br", "zstd", "unknown"])
def test_invalid_encoding_is_an_explicit_error_without_raw_fallback(coding):
    with pytest.raises(ContentDecodingError):
        decode_http_body(b"<!DOCTYPE html>", coding)


@pytest.mark.parametrize("encoding", [None, "", "gzip", "gzip, br", 'broken; "encoding"\\'])
def test_response_identity_roundtrips_real_boundaries_and_ordinary_encoding_parameter(encoding):
    header = 'multipart/mixed; boundary="AbC;123"; content-encoding="ordinary source value"'
    identity = encode_response_content_type_identity(header, encoding)
    assert split_response_content_type_identity(identity) == (normalize_content_type_header(header), encoding)
    if encoding is not None:
        with pytest.raises(ValueError, match="parameter name"):
            normalize_content_type_header(identity)


def test_response_metadata_budget_keeps_maximal_content_type_and_rejects_oversize_identity():
    prefix = 'text/plain; title="'
    header = prefix + "x" * (1024 - len(prefix) - 1) + '"'
    identity = encode_response_content_type_identity(header, "gzip")
    assert split_response_content_type_identity(identity) == (header, "gzip")
    with pytest.raises(ValueError, match="2048"):
        encode_response_content_type_identity(header, "x" * 2048)
    with pytest.raises(ValueError, match="2048"):
        split_response_content_type_identity(identity + "x" * 2048)
    with pytest.raises(ValueError, match="control"):
        split_response_content_type_identity(identity + "\r\n")


def _response(body, encoding):
    return FetchedResponse(
        requested_url="https://example.com/", request_method="GET", request_body=None,
        request_content_type=None, final_url="https://example.com/", status_code=200,
        content_type="text/html; charset=utf-8", body=body, content_encoding=encoding,
        headers={"Content-Encoding": encoding, "Content-Length": str(len(body))},
    )


def test_parse_decodes_a_copy_and_with_content_clears_old_entity_metadata():
    body = b'<h1>page</h1><a href="/next">next</a>'
    entity = gzip.compress(body)
    response = _response(entity, "gzip")
    state = create_url_process_state(ProcessUrlRequest(response.requested_url, url_id=1, apex_domain_id=2, apex_hostname="example.com"))
    state.response = response
    decode_page(analysis_context(), state)
    assert state.document.css_first("h1").text() == "page"
    assert state.decoded_text == body.decode()
    assert state.response is response and response.body == entity
    derived = response.with_content(body=body)
    assert derived.decoded_body() == body
    assert derived.content_encoding is None and not derived.headers
    assert response.headers["Content-Encoding"] == "gzip"


def test_invalid_encoding_preserves_raw_archive_and_stops_before_learning():
    response = _response(b"<!DOCTYPE html>", "gzip")
    from site_package_sdk import ArchiveStoreResult, CaptureRef
    receipts = []
    with sdk_call({
        "http.get": lambda *args, **kwargs: response,
        "urls.stage_fetch_observation": lambda value: None,
        "archive.store": lambda *args, **kwargs: ArchiveStoreResult(CaptureRef("get", 123), True),
        "archive.stage_failure": lambda request, **kwargs: receipts.append((request, kwargs)),
    }) as host:
        request = ProcessUrlRequest(response.requested_url, url_id=1, apex_domain_id=2, apex_hostname="example.com")
        result = run(DefaultSiteScript().process_url(request))
        from aichiver.crawl.analysis import process_page
        result, _ = process_page(analysis_context(), request, result)
    assert result == ProcessUrlResult(
        "failed", error_kind="content_decoding_error", captures=(CaptureRef("get", 123),)
    )
    assert len(receipts) == 1 and receipts[0][0].url == response.requested_url
    evidence = receipts[0][1]
    assert evidence["response"] is response and response.body == b"<!DOCTYPE html>"
    assert evidence["error_kind"] == "content_decoding_error"
    assert "invalid HTTP gzip entity" in evidence["error_message"]
    assert host.names() == ["http.get", "urls.stage_fetch_observation", "archive.store", "archive.stage_failure"]


def test_browser_or_synthetic_unencoded_body_ignores_server_encoding_header():
    response = replace(_response(b"<h1>DOM</h1>", "gzip"), content_encoding=None)
    assert response.decoded_body() == b"<h1>DOM</h1>"
