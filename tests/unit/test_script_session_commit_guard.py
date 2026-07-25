from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from webarchiver.db.session import (
    ScriptSessionCommitError,
    authorize_script_session_commit,
    bind_script_controlled_session,
    fail_closed_savepoint,
)


@pytest.fixture()
def db_pair() -> Iterator[tuple[Session, Session]]:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with (
        Session(engine, expire_on_commit=False) as first,
        Session(engine, expire_on_commit=False) as second,
    ):
        yield first, second
    engine.dispose()


def test_bound_script_session_rejects_root_commit(
    db_pair: tuple[Session, Session],
) -> None:
    db, _other = db_pair

    with bind_script_controlled_session(db):
        with pytest.raises(ScriptSessionCommitError, match="platform settlement"):
            db.commit()

    db.rollback()


def test_bound_script_session_rejects_session_commit_with_active_savepoint(
    db_pair: tuple[Session, Session],
) -> None:
    db, _other = db_pair

    with bind_script_controlled_session(db):
        savepoint = db.begin_nested()
        with pytest.raises(ScriptSessionCommitError, match="platform settlement"):
            db.commit()
        assert savepoint.is_active

    db.rollback()


def test_platform_authorization_is_narrow_and_session_specific(
    db_pair: tuple[Session, Session],
) -> None:
    first, second = db_pair

    with (
        bind_script_controlled_session(first),
        bind_script_controlled_session(second),
    ):
        with authorize_script_session_commit(first):
            first.commit()
            with pytest.raises(ScriptSessionCommitError, match="platform settlement"):
                second.commit()
        with pytest.raises(ScriptSessionCommitError, match="platform settlement"):
            first.commit()

    first.rollback()
    second.rollback()


def test_fail_closed_savepoint_uses_platform_authorization(
    db_pair: tuple[Session, Session],
) -> None:
    db, _other = db_pair

    with bind_script_controlled_session(db):
        with fail_closed_savepoint(db):
            assert db.in_nested_transaction()
        assert db.in_transaction()
        assert not db.in_nested_transaction()

    db.rollback()


def test_bound_session_does_not_guard_a_different_session(
    db_pair: tuple[Session, Session],
) -> None:
    guarded, independent = db_pair

    with bind_script_controlled_session(guarded):
        independent.commit()
        with pytest.raises(ScriptSessionCommitError, match="platform settlement"):
            guarded.commit()

    guarded.rollback()


def test_nested_guard_and_authorization_contexts_reset_after_exceptions(
    db_pair: tuple[Session, Session],
) -> None:
    db, _other = db_pair

    with bind_script_controlled_session(db):
        with pytest.raises(LookupError, match="inner guard"):
            with bind_script_controlled_session(db):
                raise LookupError("inner guard")
        with pytest.raises(LookupError, match="authorization"):
            with authorize_script_session_commit(db):
                raise LookupError("authorization")
        with pytest.raises(ScriptSessionCommitError, match="platform settlement"):
            db.commit()

    db.rollback()
    db.commit()
