"""Execution readiness: light point reads online, deep inventories for the offline gate."""

from __future__ import annotations

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from aichiver.archive.artifacts.health import build_artifact_storage_health
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.db.bootstrap import bootstrap_complete
from aichiver.db.models import GetUrl, GetUrlState, SiteAiPackage
from aichiver.db.schema_status import FINAL_SCHEMA_REVISION, build_schema_status


def build_readiness_snapshot(
    db: Session, *, storage: LocalArtifactStorage, deep: bool = False,
) -> dict[str, object]:
    db_schema = build_schema_status(db.connection()) if deep else _revision_status(db)
    snapshot: dict[str, object] = {"db_schema": db_schema}
    checks = {"db_schema_ready": db_schema["status"] == "ready"}
    if checks["db_schema_ready"]:
        checks["artifact_bootstrap_ready"] = bootstrap_complete(db, storage=storage)
        checks["default_package_active"] = db.scalar(
            select(SiteAiPackage.is_active).where(SiteAiPackage.id == 0)
        ) is True
        if deep:
            checks["frontier_state_complete"] = not db.scalar(
                select(
                    select(GetUrl.id).outerjoin(GetUrlState, GetUrlState.url_id == GetUrl.id)
                    .where(GetUrlState.url_id.is_(None)).exists()
                )
            )
            snapshot["storage"] = build_artifact_storage_health(db, storage=storage)
            checks["artifact_storage_healthy"] = snapshot["storage"]["status"] == "healthy"
    failed = [name for name, ok in checks.items() if not ok]
    snapshot["execution_readiness"] = {
        "status": "not_ready" if failed else "ready",
        "reasons": [f"{name} is false" for name in failed] or ["execution is ready"],
        "checks": checks,
    }
    return snapshot


def _revision_status(db: Session) -> dict[str, object]:
    revisions = list(db.scalars(text("SELECT version_num FROM alembic_version")))
    ready = revisions == [FINAL_SCHEMA_REVISION]
    return {
        "status": "ready" if ready else "not_ready",
        "expected_revision": FINAL_SCHEMA_REVISION,
        "current_revision": revisions[0] if len(revisions) == 1 else None,
        "reasons": [] if ready else [f"Alembic revision is {revisions}; expected {FINAL_SCHEMA_REVISION}"],
    }


__all__ = ["build_readiness_snapshot"]
