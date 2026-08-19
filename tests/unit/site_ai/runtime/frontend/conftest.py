from __future__ import annotations

import pytest

from sqlalchemy import create_engine

from sqlalchemy.orm import Session


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    _create_frontend_schema(engine)
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create_frontend_schema(engine) -> None:
    statements = (
        "CREATE TABLE site_ai_packages ("
        "created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, "
        "id INTEGER PRIMARY KEY, is_active BOOLEAN NOT NULL)",
        "CREATE TABLE site_ai_frontend_registrations ("
        "created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, "
        "package_id INTEGER PRIMARY KEY, registered_name VARCHAR(120) NOT NULL UNIQUE, "
        "static_root VARCHAR(500) NOT NULL)",
        "CREATE TABLE site_ai_frontend_release_manifests ("
        "package_id INTEGER NOT NULL, package_revision VARCHAR(43) PRIMARY KEY, "
        "source_commit_oid VARCHAR(64), source_digest VARCHAR(64) NOT NULL, "
        "registered_name VARCHAR(120), static_root VARCHAR(500), "
        "materialized_digest VARCHAR(64))",
        "CREATE TABLE site_ai_frontend_release_retentions ("
        "superseded_until INTEGER NOT NULL, package_revision VARCHAR(43) PRIMARY KEY)",
    )
    with engine.begin() as connection:
        for statement in statements:
            connection.exec_driver_sql(statement)
