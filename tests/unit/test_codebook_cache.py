from __future__ import annotations

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from webarchiver.db import codebooks
from webarchiver.db.codebooks import (
    BidirectionalCodebook,
    clear_codebook_caches,
    codebook_cache_info,
    scheme_codes,
)
from webarchiver.db.models import Base, SchemeCode
from webarchiver.db.session import bind_trial_schema, reset_trial_schema


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite://", future=True)

    # pysqlite's default mode commits around SAVEPOINT statements; take over
    # transaction control so rollback semantics match Postgres.
    @event.listens_for(engine, "connect")
    def _no_driver_tx(dbapi_connection, _record):
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _emit_begin(conn):
        conn.exec_driver_sql("BEGIN")

    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session


def test_hit_after_commit_skips_the_database(db: Session) -> None:
    first = scheme_codes.get_or_create(db, "https")
    db.commit()

    def explode():
        raise AssertionError("cache hit must not query")

    original_query = db.query
    db.query = explode  # type: ignore[method-assign]
    try:
        assert scheme_codes.get_or_create(db, "HTTPS ") == first
    finally:
        db.query = original_query  # type: ignore[method-assign]


def test_uncommitted_id_is_not_published(db: Session) -> None:
    scheme_codes.get_or_create(db, "https")
    info = codebook_cache_info()
    assert info["cached_entries"]["scheme_codes"] == 0
    db.commit()
    assert codebook_cache_info()["cached_entries"]["scheme_codes"] == 1


def test_uncommitted_entry_is_reused_without_requery_or_duplicate_staging(
    db: Session,
) -> None:
    code_id = scheme_codes.get_or_create(db, "https")
    pending = db.info[codebooks._PENDING_INFO_KEY]
    assert len(pending) == 2

    def explode(*_args):
        raise AssertionError("pending codebook entry must not query")

    original_query = db.query
    db.query = explode  # type: ignore[method-assign]
    try:
        assert scheme_codes.get_or_create(db, "HTTPS ") == code_id
        assert scheme_codes.name_for(db, code_id) == "https"
    finally:
        db.query = original_query  # type: ignore[method-assign]

    assert len(db.info[codebooks._PENDING_INFO_KEY]) == 2


def test_savepoint_commit_does_not_publish_before_root_commit(db: Session) -> None:
    clear_codebook_caches()
    savepoint = db.begin_nested()
    ghost = scheme_codes.get_or_create(db, "gopher-nested")
    savepoint.commit()

    assert codebook_cache_info()["cached_entries"]["scheme_codes"] == 0
    db.rollback()
    assert codebook_cache_info()["cached_entries"]["scheme_codes"] == 0

    real = scheme_codes.get_or_create(db, "gopher-nested")
    db.commit()
    assert db.get(SchemeCode, real) is not None
    assert codebook_cache_info()["cached_entries"]["scheme_codes"] == 1
    assert ghost > 0


def test_rollback_leaves_no_ghost_id(db: Session) -> None:
    ghost = scheme_codes.get_or_create(db, "gopher")
    db.rollback()
    assert db.query(SchemeCode).count() == 0

    real = scheme_codes.get_or_create(db, "gopher")
    db.commit()
    row = db.query(SchemeCode).one()
    assert (real, row.id) == (row.id, real)
    assert ghost  # the pre-rollback id was returned but never cached


def test_reverse_lookup_publishes_after_commit(db: Session) -> None:
    code_id = scheme_codes.get_or_create(db, "https")
    db.commit()
    assert scheme_codes.name_for(db, code_id) == "https"
    assert scheme_codes.name_for(db, 10_000) is None


def test_trial_schema_gets_its_own_bucket(db: Session) -> None:
    public_id = scheme_codes.get_or_create(db, "https")
    db.commit()

    token = bind_trial_schema("trial_abc")
    original_query = db.query
    db.query = _forbid_query  # type: ignore[method-assign]
    try:
        # Different bucket: the public entry must not satisfy this lookup.
        with pytest.raises(AssertionError, match="trial bucket"):
            scheme_codes.get_or_create(db, "https")
    finally:
        db.query = original_query  # type: ignore[method-assign]
        reset_trial_schema(token)
    assert scheme_codes.get_or_create(db, "https") == public_id


def _forbid_query(*_args):
    raise AssertionError("trial bucket must not see public cache")


def test_clear_and_info_shapes() -> None:
    clear_codebook_caches()
    info = codebook_cache_info()
    assert info["profile"] == "webarchiver-codebook-cache-v1"
    assert set(info["cached_entries"]) == {
        "scheme_codes",
        "content_type_codes",
    }
    assert all(count == 0 for count in info["cached_entries"].values())


def test_empty_name_rejected(db: Session) -> None:
    with pytest.raises(ValueError):
        scheme_codes.get_or_create(db, "   ")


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

    codebook = BidirectionalCodebook(SchemeCode)
    codebooks._REGISTRY.remove(codebook)
    assert codebook.get_or_create(FakeDb(), "https") == 7
    assert codebook._cached_entries() == 0
