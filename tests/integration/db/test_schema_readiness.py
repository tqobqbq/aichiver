from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from aichiver.application.platform.readiness import build_readiness_snapshot
from aichiver.db.bootstrap import bootstrap_database
from aichiver.db.schema_status import (
    FINAL_SCHEMA_REVISION,
    reset_schema,
)
from aichiver.settings import Settings, get_settings
from aichiver.storage.local_backend import LocalArtifactStorage

pytestmark = pytest.mark.integration


class _ExecutionFence:
    def assert_active(self) -> None:
        pass

    def quarantine(self, _cause: BaseException | None = None) -> None:
        pass


def _reset(engine: sa.Engine) -> dict[str, object]:
    with engine.connect() as connection:
        settings = get_settings()
        previous_owner_role = settings.database_owner_role
        settings.database_owner_role = str(
            connection.scalar(sa.text("SELECT current_user"))
        )
        connection.rollback()
        try:
            return reset_schema(connection, execution_scope=_ExecutionFence())
        finally:
            settings.database_owner_role = previous_owner_role


def test_postgres_schema_status_matches_final_schema_revision(
    postgres_engine: sa.Engine,
) -> None:
    status = _reset(postgres_engine)

    assert status["status"] == "ready"
    assert status["current_revision"] == FINAL_SCHEMA_REVISION
    assert status["missing_tables"] == []
    assert status["missing_columns"] == {}
    assert status["missing_indexes"] == {}
    assert status["missing_unique_constraints"] == {}
    assert status["missing_foreign_keys"] == {}
    assert status["missing_check_constraints"] == {}
    assert status["extra_check_constraints"] == {}


def test_postgres_readiness_snapshot_reports_schema_fingerprint(
    postgres_engine: sa.Engine,
    tmp_path,
) -> None:
    status = _reset(postgres_engine)
    artifact_root = tmp_path / "artifacts"
    Session = sessionmaker(bind=postgres_engine, future=True)
    with Session() as db:
        bootstrap_database(db, storage=LocalArtifactStorage(str(artifact_root)))
        snapshot = build_readiness_snapshot(
            db,
            settings=Settings(
                database_url=postgres_engine.url.render_as_string(
                    hide_password=False
                ),
                local_artifact_root=str(artifact_root),
            ),
            db_schema=status,
        )

    assert snapshot["db_schema"]["status"] == "ready"
    assert snapshot["db_schema"]["fingerprint"]
    assert snapshot["execution_readiness"]["plane"] == "execution"
