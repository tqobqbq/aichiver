from __future__ import annotations

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from webarchiver.db import codebooks
from webarchiver.db.codebooks import (
    BidirectionalCodebook,
    CONTENT_TYPE_CODEBOOK_CACHE_MAX_ENTRIES,
    clear_codebook_caches,
    codebook_cache_info,
    content_type_codes,
)
from webarchiver.db.models import ContentTypeCode
from webarchiver.http_content_type import (
    encode_persisted_content_type_identity,
    normalize_persisted_content_type_identity,
    split_persisted_content_type_identity,
)


@pytest.fixture
def db(postgres_database_engine: Engine) -> Session:
    with Session(postgres_database_engine, expire_on_commit=False) as session:
        yield session


def test_hit_after_commit_skips_the_database(db: Session) -> None:
    first = content_type_codes.get_or_create(db, "text/html")
    db.commit()

    def explode():
        raise AssertionError("cache hit must not query")

    original_query = db.query
    db.query = explode  # type: ignore[method-assign]
    try:
        assert content_type_codes.get_or_create(db, "TEXT/HTML ") == first
    finally:
        db.query = original_query  # type: ignore[method-assign]


def test_uncommitted_id_is_not_published(db: Session) -> None:
    content_type_codes.get_or_create(db, "text/html")
    info = codebook_cache_info()
    assert info["cached_entries"]["content_type_codes"] == 0
    db.commit()
    assert codebook_cache_info()["cached_entries"]["content_type_codes"] == 1


def test_uncommitted_entry_is_reused_without_requery_or_duplicate_staging(
    db: Session,
) -> None:
    code_id = content_type_codes.get_or_create(db, "text/html")
    pending = db.info[codebooks._PENDING_INFO_KEY]
    assert len(pending) == 2

    def explode(*_args):
        raise AssertionError("pending codebook entry must not query")

    original_query = db.query
    db.query = explode  # type: ignore[method-assign]
    try:
        assert content_type_codes.get_or_create(db, "TEXT/HTML ") == code_id
        assert content_type_codes.name_for(db, code_id) == "text/html"
    finally:
        db.query = original_query  # type: ignore[method-assign]

    assert len(db.info[codebooks._PENDING_INFO_KEY]) == 2


def test_savepoint_commit_does_not_publish_before_root_commit(db: Session) -> None:
    clear_codebook_caches()
    savepoint = db.begin_nested()
    ghost = content_type_codes.get_or_create(db, "application/x-nested")
    savepoint.commit()

    assert codebook_cache_info()["cached_entries"]["content_type_codes"] == 0
    db.rollback()
    assert codebook_cache_info()["cached_entries"]["content_type_codes"] == 0

    real = content_type_codes.get_or_create(db, "application/x-nested")
    db.commit()
    assert db.get(ContentTypeCode, real) is not None
    assert codebook_cache_info()["cached_entries"]["content_type_codes"] == 1
    assert ghost > 0


def test_rollback_leaves_no_ghost_id(db: Session) -> None:
    ghost = content_type_codes.get_or_create(db, "application/x-rollback")
    db.rollback()
    assert db.query(ContentTypeCode).count() == 0

    real = content_type_codes.get_or_create(db, "application/x-rollback")
    db.commit()
    row = db.query(ContentTypeCode).one()
    assert (real, row.id) == (row.id, real)
    assert ghost  # the pre-rollback id was returned but never cached


def test_reverse_lookup_publishes_after_commit(db: Session) -> None:
    code_id = content_type_codes.get_or_create(db, "text/html")
    db.commit()
    assert content_type_codes.name_for(db, code_id) == "text/html"
    assert content_type_codes.name_for(db, 10_000) is None


def test_bare_boundary_marker_is_part_of_the_name_identity(db: Session) -> None:
    boundaryless_id = content_type_codes.get_or_create(db, "multipart/mixed")
    marked_id = content_type_codes.get_or_create(
        db,
        "MULTIPART/MIXED; BOUNDARY",
    )
    db.commit()

    assert boundaryless_id != marked_id
    assert content_type_codes.name_for(db, marked_id) == "multipart/mixed; boundary"
    assert content_type_codes.get_or_create(
        db,
        "multipart/mixed; boundary",
    ) == marked_id
    assert [row.name for row in db.query(ContentTypeCode).order_by(ContentTypeCode.id)] == [
        "multipart/mixed",
        "multipart/mixed; boundary",
    ]


@pytest.mark.parametrize(
    "value",
    [
        "multipart/mixed; boundary=remote",
        'multipart/mixed; boundary=""',
        "multipart/mixed; boundary=",
    ],
)
def test_codebook_rejects_every_boundary_value(db: Session, value: str) -> None:
    with pytest.raises(ValueError, match="must not contain a boundary value"):
        content_type_codes.get_or_create(db, value)
    assert db.query(ContentTypeCode).count() == 0


def test_persisted_boundary_marker_codec_is_explicit_and_deterministic() -> None:
    marked = encode_persisted_content_type_identity(
        "MULTIPART/MIXED; type=TEXT/HTML; charset=UTF-8",
        has_top_boundary=True,
    )

    assert marked == (
        'multipart/mixed; charset="UTF-8"; type="TEXT/HTML"; boundary'
    )
    assert normalize_persisted_content_type_identity(marked) == marked
    assert split_persisted_content_type_identity(marked) == (
        'multipart/mixed; charset="UTF-8"; type="TEXT/HTML"',
        True,
    )
    assert encode_persisted_content_type_identity(
        "multipart/mixed; charset=UTF-8",
        has_top_boundary=False,
    ) == 'multipart/mixed; charset="UTF-8"'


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
        normalize_persisted_content_type_identity(
            "multipart/mixed; boundary; boundary"
        )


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


def test_clear_and_info_shapes() -> None:
    clear_codebook_caches()
    info = codebook_cache_info()
    assert info["profile"] == "webarchiver-codebook-cache-v2"
    assert info["max_entries"] == {
        "content_type_codes": CONTENT_TYPE_CODEBOOK_CACHE_MAX_ENTRIES,
    }
    assert set(info["cached_entries"]) == {"content_type_codes"}
    assert all(count == 0 for count in info["cached_entries"].values())


def test_empty_name_rejected(db: Session) -> None:
    with pytest.raises(ValueError):
        content_type_codes.get_or_create(db, "   ")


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
