from __future__ import annotations

import pytest

from aichiver.http_content_type import (
    encode_persisted_content_type_identity,
    split_persisted_content_type_identity,
)



def test_persisted_boundary_marker_codec_is_explicit_and_deterministic() -> None:
    marked = encode_persisted_content_type_identity(
        "MULTIPART/MIXED; type=TEXT/HTML; charset=UTF-8",
        has_top_boundary=True,
    )

    assert marked == ('multipart/mixed; charset="UTF-8"; type="TEXT/HTML"; boundary')
    assert split_persisted_content_type_identity(marked) == (
        'multipart/mixed; charset="UTF-8"; type="TEXT/HTML"',
        True,
    )
    assert (
        encode_persisted_content_type_identity(
            "multipart/mixed; charset=UTF-8",
            has_top_boundary=False,
        )
        == 'multipart/mixed; charset="UTF-8"'
    )


@pytest.mark.parametrize(
    "value",
    [
        "multipart/mixed; boundary",
        "multipart/mixed; boundary=remote",
        'multipart/mixed; boundary=""',
    ],
)
def test_encoder_never_accepts_an_input_boundary_shortcut(value: str) -> None:
    with pytest.raises(ValueError, match="boundary"):
        encode_persisted_content_type_identity(
            value,
            has_top_boundary=True,
        )
