from __future__ import annotations

import pytest

from sqlalchemy.engine import Engine

from sqlalchemy.orm import Session


@pytest.fixture
def db(postgres_database_engine: Engine) -> Session:
    session = Session(postgres_database_engine)
    try:
        yield session
    finally:
        session.close()
