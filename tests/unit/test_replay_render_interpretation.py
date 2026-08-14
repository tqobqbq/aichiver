from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.replay import render_interpretation


def _query_result(row: object) -> MagicMock:
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = row
    return query


def _context_db(*, content_type: str) -> MagicMock:
    capture = SimpleNamespace(
        id=7,
        url_id=3,
        artifact_id=9,
        content_type_code=4,
        final_url_override=None,
        finished_at=None,
    )
    url = SimpleNamespace(original_url="https://example.com/page")
    artifact = SimpleNamespace(id=9, storage_path="artifact-pack://1/0/64")
    content_type_row = SimpleNamespace(name=content_type)
    db = MagicMock()
    db.query.side_effect = [
        _query_result(capture),
        _query_result(url),
        _query_result(artifact),
        _query_result(content_type_row),
    ]
    return db


def test_boundary_framed_render_context_is_byte_exact_and_never_decodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _context_db(content_type="text/html; boundary")
    monkeypatch.setattr(
        render_interpretation,
        "_read_artifact_bytes",
        lambda _path: b'<html><img src="/must-remain-byte-exact"></html>',
    )
    monkeypatch.setattr(
        render_interpretation,
        "_decode_with_charset_detection",
        lambda *_args, **_kwargs: pytest.fail(
            "boundary-framed payload must not be decoded"
        ),
    )

    context = render_interpretation.build_render_context(db, 7)

    assert context.artifact_content_type == "text/html; boundary"
    assert context.boundary_framed is True
    assert context.decoded_html_or_text is None
    assert context.decode_ok is False
    assert context.decode_error_summary is None
    assert context.is_html_like is False


def test_boundaryless_render_context_keeps_text_decoding_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _context_db(content_type="text/html")
    source = b"<html><title>archived</title></html>"
    monkeypatch.setattr(
        render_interpretation,
        "_read_artifact_bytes",
        lambda _path: source,
    )

    context = render_interpretation.build_render_context(db, 7)

    assert context.artifact_content_type == "text/html"
    assert context.boundary_framed is False
    assert context.decoded_html_or_text == source.decode("utf-8")
    assert context.decode_ok is True
    assert context.decode_error_summary is None
    assert context.is_html_like is True
