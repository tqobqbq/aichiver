from __future__ import annotations

import pytest

from sqlalchemy import Engine

from sqlalchemy.orm import Session

from aichiver.db import codebooks

from aichiver.db.codebooks import content_type_codes

from aichiver.db.models import ContentTypeCode


pytestmark = pytest.mark.usefixtures("clear_codebook_caches")


@pytest.fixture
def db(postgres_database_engine: Engine) -> Session:
    with Session(postgres_database_engine, expire_on_commit=False) as session:
        yield session


def _cached_content_type_entries() -> int:
    with codebooks._LOCK:
        return content_type_codes._cached_entries()


def _clear_content_type_cache() -> None:
    with codebooks._LOCK:
        content_type_codes._clear()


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
    assert _cached_content_type_entries() == 0
    db.commit()
    assert _cached_content_type_entries() == 1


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
    _clear_content_type_cache()
    savepoint = db.begin_nested()
    ghost = content_type_codes.get_or_create(db, "application/x-nested")
    savepoint.commit()

    assert _cached_content_type_entries() == 0
    db.rollback()
    assert _cached_content_type_entries() == 0

    real = content_type_codes.get_or_create(db, "application/x-nested")
    db.commit()
    assert db.get(ContentTypeCode, real) is not None
    assert _cached_content_type_entries() == 1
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
    assert (
        content_type_codes.get_or_create(
            db,
            "multipart/mixed; boundary",
        )
        == marked_id
    )
    assert [
        row.name for row in db.query(ContentTypeCode).order_by(ContentTypeCode.id)
    ] == [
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


def test_empty_name_rejected(db: Session) -> None:
    with pytest.raises(ValueError):
        content_type_codes.get_or_create(db, "   ")
