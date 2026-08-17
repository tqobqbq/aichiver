from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from webarchiver.replay import memento_http


def test_decode_timemap_cursor_validates_shape_and_values() -> None:
    assert memento_http.decode_timemap_cursor("1778490000:7") == (1778490000, 7)
    assert memento_http.decode_timemap_cursor("1778490000:0") == (1778490000, 0)

    assert memento_http.decode_timemap_cursor("") is None
    for cursor in ("bad", "1778490000:get:7", "-1:7"):
        with pytest.raises(ValueError, match="invalid timemap cursor"):
            memento_http.decode_timemap_cursor(cursor)


def test_timemap_http_result_returns_json_payload_or_negotiated_text_format() -> None:
    db = MagicMock()
    page = {
        "mementos": [
            {
                "capture_kind": "get",
                "capture_id": 7,
                "timestamp": 1778490000,
                "memento_url": "http://localhost:8000/render/1778490000/https://example.com/page",
            }
        ],
        "cdxj_mementos": [
            (
                {
                    "capture_kind": "get",
                    "capture_id": 7,
                    "timestamp": 1778490000,
                    "memento_url": "http://localhost:8000/render/1778490000/https://example.com/page",
                },
                SimpleNamespace(http_status=200, mime="text/html"),
            )
        ],
        "has_more": False,
        "source": "get_captures",
    }

    with patch("webarchiver.replay.memento_http.memento_service.timemap_page_records", return_value=page):
        payload_result = memento_http.timemap_http_result(
            db,
            url="https://example.com/page",
            timemap_format=None,
            limit=100,
            cursor=None,
            accept=None,
        )
        link_result = memento_http.timemap_http_result(
            db,
            url="https://example.com/page",
            timemap_format="link",
            limit=100,
            cursor=None,
            accept=None,
        )

    assert payload_result.payload is not None
    assert payload_result.payload["count"] == 1
    assert payload_result.payload["page"]["source"] == "get_captures"
    assert link_result.content is not None
    assert link_result.media_type == "application/link-format"
    assert 'rel="memento"' in link_result.content


def test_timegate_redirect_builds_link_header() -> None:
    selected = {
        "memento_url": "http://localhost:8000/render/1778490000/https://example.com/page",
        "timestamp": 1778490000,
    }

    with patch("webarchiver.replay.memento_http.memento_service.timegate_memento", return_value=selected):
        redirect = memento_http.timegate_redirect(
            MagicMock(),
            url="https://example.com/page",
            timestamp=1778490000,
            accept_datetime=None,
        )

    assert redirect is not None
    assert redirect.memento_url == "http://localhost:8000/render/1778490000/https://example.com/page"
    assert 'rel="timemap"' in redirect.link_header
    assert 'rel="memento"' in redirect.link_header
