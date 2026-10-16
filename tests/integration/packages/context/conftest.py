from __future__ import annotations

import pytest

import sqlalchemy as sa

from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture()
def direct_adapter_session(postgres_database_engine: sa.Engine) -> Session:
    sessions = sessionmaker(
        bind=postgres_database_engine,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )
    with sessions() as db:
        yield db
