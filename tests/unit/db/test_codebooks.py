from __future__ import annotations

from aichiver.http_content_type import (
    encode_persisted_content_type_identity,
    normalize_content_type_header,
)


def test_persisted_boundary_marker_codec_is_explicit_and_deterministic() -> None:
    marked = encode_persisted_content_type_identity(
        normalize_content_type_header("MULTIPART/MIXED; type=TEXT/HTML; charset=UTF-8"),
    )

    assert marked == 'multipart/mixed; charset="UTF-8"; type="TEXT/HTML"; boundary'
