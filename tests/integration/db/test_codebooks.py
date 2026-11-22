from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from aichiver.db.codebooks import content_type_code
from aichiver.db.models import ContentTypeCode


@pytest.fixture
def db(postgres_database_engine: Engine) -> Session:
    with Session(postgres_database_engine, expire_on_commit=False) as session:
        yield session


def _names(db: Session) -> list[str]:
    return list(db.scalars(select(ContentTypeCode.name).order_by(ContentTypeCode.id)))


def test_one_id_per_exact_name_including_a_bare_boundary_marker(db: Session) -> None:
    html = content_type_code(db, "text/html")
    boundaryless = content_type_code(db, "multipart/mixed")
    marked = content_type_code(db, "multipart/mixed; boundary")
    db.commit()

    assert (html, boundaryless, marked) == (0, 1, 2)
    assert content_type_code(db, "multipart/mixed; boundary") == marked
    assert _names(db) == ["text/html", "multipart/mixed", "multipart/mixed; boundary"]


def test_existing_zero_code_does_not_consume_another_sequence_value(db: Session) -> None:
    assert content_type_code(db, "text/html") == 0
    db.commit()

    assert content_type_code(db, "text/html") == 0
    assert content_type_code(db, "text/html") == 0
    assert content_type_code(db, "application/json") == 1


def test_rollback_leaves_no_ghost_id(db: Session) -> None:
    content_type_code(db, "application/x-rollback")
    db.rollback()
    assert _names(db) == []

    real = content_type_code(db, "application/x-rollback")
    db.commit()

    assert db.scalars(select(ContentTypeCode.id)).one() == real


def test_concurrent_creators_converge_on_one_row(postgres_database_engine: Engine) -> None:
    barrier = Barrier(2)

    def create() -> int:
        with Session(postgres_database_engine) as session:
            barrier.wait(timeout=10)
            code = content_type_code(session, "application/json")
            session.commit()
            return code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = [future.result(timeout=30) for future in [pool.submit(create) for _ in range(2)]]

    assert codes[0] == codes[1]
    with Session(postgres_database_engine) as session:
        assert _names(session) == ["application/json"]
