"""Execution readiness: light point reads online, deep inventories for the offline gate."""

from __future__ import annotations

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from aichiver.archive.artifacts.health import build_artifact_storage_health
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.db.bootstrap import bootstrap_complete
from aichiver.db.models import SiteAiPackage
from aichiver.packages.routing import package_state


def build_readiness_snapshot(
    db: Session, *, storage: LocalArtifactStorage, deep: bool = False,
) -> dict[str, object]:
    snapshot: dict[str, object] = {}
    checks = {"db_schema_ready": inspect(db.connection()).has_table(SiteAiPackage.__tablename__)}
    if checks["db_schema_ready"]:
        checks["artifact_bootstrap_ready"] = bootstrap_complete(db, storage=storage)
        checks["default_package_active"] = package_state(db, 0) == "ready"
        if deep:
            snapshot["storage"] = build_artifact_storage_health(db, storage=storage)
            checks["artifact_storage_healthy"] = snapshot["storage"]["status"] == "healthy"
    failed = [name for name, ok in checks.items() if not ok]
    snapshot["execution_readiness"] = {
        "status": "not_ready" if failed else "ready",
        "reasons": [f"{name} is false" for name in failed] or ["execution is ready"],
        "checks": checks,
    }
    return snapshot


__all__ = ["build_readiness_snapshot"]
