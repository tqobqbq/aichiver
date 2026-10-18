from __future__ import annotations

import pytest

from aichiver.http_content_type import (
    encode_persisted_content_type_identity,
    normalize_content_type_header,
    split_persisted_content_type_identity,
)



def test_persisted_boundary_marker_codec_is_explicit_and_deterministic() -> None:
    marked = encode_persisted_content_type_identity(
        normalize_content_type_header("MULTIPART/MIXED; type=TEXT/HTML; charset=UTF-8"),
    )

    assert marked == ('multipart/mixed; charset="UTF-8"; type="TEXT/HTML"; boundary')
    assert split_persisted_content_type_identity(marked) == (
        'multipart/mixed; charset="UTF-8"; type="TEXT/HTML"',
        True,
    )
    assert (
        split_persisted_content_type_identity(
            "multipart/mixed; charset=UTF-8",
        )
        == ('multipart/mixed; charset="UTF-8"', False)
    )


@pytest.mark.parametrize(
    "value",
    [
        "multipart/mixed; boundary; boundary",
        "multipart/mixed; boundary=remote",
        'multipart/mixed; boundary=""',
    ],
)
def test_persisted_identity_rejects_boundary_values_and_duplicate_markers(value: str) -> None:
    with pytest.raises(ValueError, match="boundary"):
        split_persisted_content_type_identity(value)
