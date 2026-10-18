from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.orm import Session

from aichiver.application.platform.readiness import build_readiness_snapshot
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.config import get_settings
from aichiver.db.bootstrap import bootstrap_database
from aichiver.db.models import ApexDomain, FullDomain, GetUrl, SiteAiPackage
from aichiver.db.schema import FINAL_SCHEMA_REVISION
from aichiver.db.reset import reset_schema
from aichiver.url_identity import path_digest


def _reset(engine: sa.Engine) -> None:
    settings = get_settings()
    previous_owner_role = settings.database_owner_role
    with engine.connect() as connection:
        settings.database_owner_role = str(connection.scalar(sa.text("SELECT current_user")))
        connection.rollback()
        try:
            reset_schema(connection)
        finally:
            settings.database_owner_role = previous_owner_role


def _storage(tmp_path: Path) -> LocalArtifactStorage:
    return LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)


def test_light_and_deep_readiness_of_a_bootstrapped_schema(postgres_engine: sa.Engine, tmp_path: Path) -> None:
    _reset(postgres_engine)
    storage = _storage(tmp_path)
    with Session(postgres_engine) as db:
        bootstrap_database(db, storage=storage)
        light = build_readiness_snapshot(db, storage=storage)
        deep = build_readiness_snapshot(db, storage=storage, deep=True)

    assert light["db_schema"]["current_revision"] == FINAL_SCHEMA_REVISION
    assert light["execution_readiness"] == {
        "status": "ready",
        "reasons": ["execution is ready"],
        "checks": {"db_schema_ready": True, "artifact_bootstrap_ready": True, "default_package_active": True},
    }
    assert "storage" not in light
    assert deep["db_schema"] == light["db_schema"]
    assert deep["storage"]["status"] == "healthy"
    assert deep["execution_readiness"]["status"] == "ready"
    assert deep["execution_readiness"]["checks"]["frontier_state_complete"] is True


def test_readiness_stops_at_an_unready_schema(postgres_database_engine: sa.Engine, tmp_path: Path) -> None:
    with Session(postgres_database_engine) as db:
        db.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
        snapshot = build_readiness_snapshot(db, storage=_storage(tmp_path))

    assert snapshot["db_schema"]["current_revision"] is None
    assert snapshot["execution_readiness"]["checks"] == {"db_schema_ready": False}
    assert snapshot["execution_readiness"]["reasons"] == ["db_schema_ready is false"]


def test_readiness_reports_missing_bootstrap_and_inactive_default_package(
    postgres_engine: sa.Engine, tmp_path: Path,
) -> None:
    _reset(postgres_engine)
    storage = _storage(tmp_path)
    with Session(postgres_engine) as db:
        missing = build_readiness_snapshot(db, storage=storage)
        bootstrap_database(db, storage=storage)
        db.get(SiteAiPackage, 0).is_active = False
        db.commit()
        inactive = build_readiness_snapshot(db, storage=storage)

    assert missing["execution_readiness"]["reasons"] == [
        "artifact_bootstrap_ready is false", "default_package_active is false",
    ]
    assert inactive["execution_readiness"]["reasons"] == ["default_package_active is false"]


def test_only_deep_readiness_inventories_a_url_without_its_state_row(
    postgres_engine: sa.Engine, tmp_path: Path,
) -> None:
    _reset(postgres_engine)
    storage = _storage(tmp_path)
    with Session(postgres_engine) as db:
        bootstrap_database(db, storage=storage)
        apex = ApexDomain(apex_hostname="stateless.example", site_ai_package_id=0, site_ai_package_waiting=False)
        db.add(apex)
        db.flush()
        domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
        db.add(domain)
        db.flush()
        db.add(GetUrl(full_domain_id=domain.id, is_https=True, path_digest=path_digest("/orphan"), path="/orphan"))
        db.commit()

        light = build_readiness_snapshot(db, storage=storage)
        deep = build_readiness_snapshot(db, storage=storage, deep=True)

    assert light["execution_readiness"]["status"] == "ready"
    assert deep["execution_readiness"]["status"] == "not_ready"
    assert deep["execution_readiness"]["reasons"] == ["frontier_state_complete is false"]
