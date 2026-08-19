from __future__ import annotations

import os
from types import SimpleNamespace
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from aichiver.application.platform.readiness import build_readiness_snapshot
from aichiver.db.schema_status import FINAL_SCHEMA_REVISION, build_schema_status
from aichiver.settings import Settings

pytestmark = pytest.mark.integration


def _database_url() -> str:
    url = os.environ.get("AICHIVER_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("AICHIVER_TEST_DATABASE_URL is not configured")
    return url


def test_postgres_schema_status_matches_final_schema_revision() -> None:
    engine = create_engine(_database_url(), future=True)
    try:
        status = build_schema_status(
            engine,
            execution_scope=SimpleNamespace(
                assert_active=lambda: None,
                quarantine=lambda _cause=None: None,
            ),
        )
    finally:
        engine.dispose()

    assert status["status"] == "ready"
    assert status["current_revision"] == FINAL_SCHEMA_REVISION
    assert status["missing_tables"] == []
    assert status["missing_columns"] == {}
    assert status["missing_indexes"] == {}
    assert status["missing_unique_constraints"] == {}
    assert status["missing_foreign_keys"] == {}
    assert status["missing_check_constraints"] == {}
    assert status["extra_check_constraints"] == {}


def test_postgres_readiness_snapshot_reports_schema_fingerprint() -> None:
    engine = create_engine(_database_url(), future=True)
    Session = sessionmaker(bind=engine, future=True)
    db = Session()
    try:
        snapshot = build_readiness_snapshot(
            db,
            settings=Settings(
                database_url=_database_url(),
                secret_key="x" * 40,
                local_readiness_mode=True,
            ),
        )
    finally:
        db.close()
        engine.dispose()

    assert snapshot["db_schema"]["status"] == "ready"
    assert snapshot["db_schema"]["fingerprint"]
    assert snapshot["execution_readiness"]["plane"] == "execution"
