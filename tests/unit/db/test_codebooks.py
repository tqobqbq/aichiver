from __future__ import annotations

import pytest

from aichiver.db import codebooks

from aichiver.db.codebooks import BidirectionalCodebook

from aichiver.db.models import ContentTypeCode

from aichiver.http_content_type import (
    encode_persisted_content_type_identity,
    normalize_persisted_content_type_identity,
    split_persisted_content_type_identity,
)


@pytest.fixture(autouse=True)
def _isolate_codebook_caches() -> None:
    def clear() -> None:
        with codebooks._LOCK:
            for codebook in codebooks._REGISTRY:
                codebook._clear()

    clear()
    try:
        yield
    finally:
        clear()


def test_persisted_boundary_marker_codec_is_explicit_and_deterministic() -> None:
    marked = encode_persisted_content_type_identity(
        "MULTIPART/MIXED; type=TEXT/HTML; charset=UTF-8",
        has_top_boundary=True,
    )

    assert marked == ('multipart/mixed; charset="UTF-8"; type="TEXT/HTML"; boundary')
    assert normalize_persisted_content_type_identity(marked) == marked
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


def test_persisted_identity_rejects_duplicate_markers() -> None:
    with pytest.raises(ValueError, match="at most one"):
        normalize_persisted_content_type_identity("multipart/mixed; boundary; boundary")


@pytest.mark.parametrize(
    "value",
    [
        "multipart/mixed;\r\nboundary",
        "multipart/mixed; boundary\x00",
        "\tmultipart/mixed; boundary",
    ],
)
def test_persisted_identity_rejects_controls_before_removing_marker(
    value: str,
) -> None:
    with pytest.raises(ValueError, match="control characters"):
        normalize_persisted_content_type_identity(value)


def test_non_session_double_bypasses_cache() -> None:
    class FakeRow:
        id = 7

    class FakeQuery:
        def filter(self, *_):
            return self

        def one_or_none(self):
            return FakeRow()

    class FakeDb:
        info = None

        def query(self, *_):
            return FakeQuery()

    codebook = BidirectionalCodebook(ContentTypeCode)
    codebooks._REGISTRY.remove(codebook)
    assert codebook.get_or_create(FakeDb(), "text/html") == 7
    assert codebook._cached_entries() == 0


def test_bounded_cache_evicts_the_least_recently_used_entry() -> None:
    codebook = BidirectionalCodebook(ContentTypeCode, max_entries=2)
    codebooks._REGISTRY.remove(codebook)

    codebook._publish("text/html", 1)
    codebook._publish("application/json", 2)
    codebook._touch(1)
    codebook._publish("image/png", 3)

    assert codebook._ids_by_name == {"text/html": 1, "image/png": 3}
    assert codebook._names_by_id == {1: "text/html", 3: "image/png"}
    assert list(codebook._recency) == [1, 3]


@pytest.mark.parametrize("max_entries", [True, False, 0, -1, 1.5])
def test_bounded_cache_rejects_invalid_capacity(max_entries: object) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        BidirectionalCodebook(ContentTypeCode, max_entries=max_entries)
