from __future__ import annotations

import gzip

import pytest

from site_package_sdk import ArchiveReadResult, CaptureRef, DefaultSiteScript, UrlKind
from tests.helpers.sdk_host import sdk_call


@pytest.mark.parametrize("kind, content_type, expected", [
    (UrlKind.PAGE, "application/octet-stream", "text/html"),
    (UrlKind.PAGE, "unknown/unknown", "text/html"),
    (UrlKind.PAGE, "*/*", "text/html"),
    (UrlKind.PAGE, "text/html; charset=Shift_JIS", 'text/html; charset="Shift_JIS"'),
    (UrlKind.PAGE, "application/xhtml+xml", "application/xhtml+xml"),
    (UrlKind.RESOURCE, "application/octet-stream", "application/octet-stream"),
    (UrlKind.ATTACHMENT, "application/octet-stream", "application/octet-stream"),
    (UrlKind.ATTACHMENT, 'multipart/mixed; boundary="source"', 'multipart/mixed; boundary="source"'),
    (None, "application/octet-stream", "application/octet-stream"),
])
def test_default_render_uses_saved_page_kind_without_changing_entity(kind, content_type, expected):
    body = '<meta charset="Shift_JIS"><p>日本語</p>'.encode("cp932")
    saved = ArchiveReadResult(
        gzip.compress(body), content_type, 203, "https://example.com/final",
        content_encoding="gzip", url_kind=kind,
    )
    with sdk_call({"archive.read": lambda **kwargs: saved}) as host:
        result = DefaultSiteScript().render("https://example.com/", CaptureRef("get", 1))
    assert result.status_code == 200
    assert result.media_type == expected
    assert result.body == body
    assert saved.decoded_body() == body
    assert saved.content_type == content_type
    assert host.names() == ["archive.read"]
