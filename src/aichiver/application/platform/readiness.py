from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import func
from sqlalchemy.orm import Session

from aichiver.artifact_locator import artifact_id_wire
from aichiver.application.artifact_storage.health import build_artifact_storage_health
from aichiver.db.bootstrap import require_empty_artifact
from aichiver.db.models import (
    ApexDomain,
    GetUrl,
    GetUrlState,
    LlmJob,
    SiteAiPackage,
)
from aichiver.db.schema_status import FINAL_SCHEMA_REVISION, build_schema_status
from aichiver.db.schema_status.fingerprint import _metadata_fingerprint
from aichiver.settings import Settings, get_settings
from aichiver.storage.local_backend import LocalArtifactStorage


def _compute_execution_readiness(*, checks: dict[str, bool]) -> dict[str, object]:
    required = {
        "db_schema_ready": "database revision is not current",
        "artifact_bootstrap_ready": "empty Artifact bootstrap is incomplete",
        "scheduler_frontier_available": "frontier identity/state graph is inconsistent",
        "site_ai_package_registry_available": "Site-AI package revision registry is unavailable",
    }
    if "artifact_storage_integrity_ready" in checks:
        required["artifact_storage_integrity_ready"] = (
            "Artifact storage deep audit failed"
        )
    missing = [message for name, message in required.items() if not checks[name]]
    reasons = [
        "database revision is current",
        "empty Artifact bootstrap is ready",
        "frontier identity/state graph is consistent",
        "Site-AI package revisions are available",
    ]
    if "artifact_storage_integrity_ready" in checks:
        reasons.append("Artifact storage deep audit is healthy")
    return {
        "profile": "aichiver-execution-readiness-v2",
        "plane": "execution",
        "status": "not_ready" if missing else "ready",
        "reasons": missing or reasons,
        "checks": checks,
    }


def build_readiness_snapshot(
    db: Session,
    *,
    settings: Settings | None = None,
    db_schema: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build the cheap, high-frequency execution readiness snapshot."""

    return _build_readiness_snapshot(
        db,
        settings=settings,
        db_schema=db_schema,
        deep=False,
    )


def build_deep_readiness_snapshot(
    db: Session,
    *,
    settings: Settings | None = None,
    db_schema: dict[str, object] | None = None,
) -> dict[str, object]:
    """Run explicit schema and storage audits in addition to light checks."""

    return _build_readiness_snapshot(
        db,
        settings=settings,
        db_schema=db_schema,
        deep=True,
    )


def _build_readiness_snapshot(
    db: Session,
    *,
    settings: Settings | None,
    db_schema: dict[str, object] | None,
    deep: bool,
) -> dict[str, object]:
    settings = settings or get_settings()
    if db_schema is None:
        db_schema = _build_db_schema_status(db, deep=deep)
    elif not isinstance(db_schema, dict):
        raise TypeError("db_schema must be a readiness mapping or None")
    if db_schema is not None and db_schema.get("status") != "ready":
        return {
            "audit_level": "deep" if deep else "light",
            "db_schema": db_schema,
            "execution_readiness": {
                "profile": "aichiver-execution-readiness-v2",
                "plane": "execution",
                "status": "not_ready",
                "reasons": list(
                    db_schema.get("reasons") or ["database schema is not current"]
                ),
                "checks": {"db_schema_ready": False},
            },
        }

    artifact_bootstrap = _safe_artifact_bootstrap(db, settings)
    frontier_total, frontier_state_total = (
        db.query(
            func.count(GetUrl.id),
            func.count(GetUrlState.url_id),
        )
        .select_from(GetUrl)
        .outerjoin(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .one()
    )
    frontier_total = int(frontier_total or 0)
    frontier_state_total = int(frontier_state_total or 0)
    suppression_counts = {
        str(reason): int(count or 0)
        for reason, count in (
            db.query(
                GetUrlState.suppression_reason,
                func.count(GetUrlState.url_id),
            )
            .filter(GetUrlState.suppression_reason.is_not(None))
            .group_by(GetUrlState.suppression_reason)
            .all()
        )
    }
    scheduler = {
        "frontier_item_count": frontier_total,
        "frontier_state_count": frontier_state_total,
        "missing_state_count": max(0, frontier_total - frontier_state_total),
        "eligible_count": frontier_total - sum(suppression_counts.values()),
        "suppression_counts": suppression_counts,
        "available": frontier_total == frontier_state_total,
    }

    (
        active_package_count,
        updating_package_count,
        active_package_missing_commit_count,
    ) = db.query(
        func.count(SiteAiPackage.id).filter(SiteAiPackage.is_active.is_(True)),
        func.count(SiteAiPackage.id).filter(SiteAiPackage.is_active.is_(False)),
        func.count(SiteAiPackage.id).filter(
            SiteAiPackage.id != 0,
            SiteAiPackage.is_active.is_(True),
            SiteAiPackage.current_commit_oid.is_(None),
        ),
    ).one()
    active_package_count = int(active_package_count or 0)
    updating_package_count = int(updating_package_count or 0)
    active_package_missing_commit_count = int(active_package_missing_commit_count or 0)
    waiting_apex_count = (
        db.query(ApexDomain)
        .filter(
            ApexDomain.site_ai_package_waiting.is_(True),
        )
        .count()
    )
    unfinished_job_count = db.query(LlmJob).count()
    default_package = db.get(
        SiteAiPackage,
        0,
        populate_existing=True,
    )
    governance = {
        "active_package_count": active_package_count,
        "updating_package_count": updating_package_count,
        "active_package_missing_commit_count": (active_package_missing_commit_count),
        "waiting_apex_count": waiting_apex_count,
        "unfinished_job_count": unfinished_job_count,
        "default_package_active": (
            default_package is not None and bool(default_package.is_active)
        ),
    }
    checks = {
        "db_schema_ready": db_schema is None or db_schema.get("status") == "ready",
        "artifact_bootstrap_ready": artifact_bootstrap["status"] == "ready",
        "scheduler_frontier_available": scheduler["available"],
        "site_ai_package_registry_available": (
            governance["default_package_active"]
            and active_package_missing_commit_count == 0
            and getattr(default_package, "current_commit_oid", None) is None
        ),
    }

    result = {
        "db_schema": db_schema,
        "artifact_bootstrap": artifact_bootstrap,
        "scheduler": scheduler,
        "governance": governance,
        "runtime_configuration": {
            "artifact_storage_backend": LocalArtifactStorage.__name__,
        },
    }
    if deep:
        storage = _safe_storage_health(db)
        result["storage"] = storage
        checks["artifact_storage_integrity_ready"] = storage.get("status") == "healthy"
    result["execution_readiness"] = _compute_execution_readiness(checks=checks)
    result["audit_level"] = "deep" if deep else "light"
    return result


def _build_db_schema_status(
    db: Session,
    *,
    deep: bool = False,
) -> dict[str, object] | None:
    connection = getattr(db, "connection", None)
    if not callable(connection):
        return None
    bound = connection()
    if deep:
        return build_schema_status(bound)
    revisions = list(
        bound.execute(
            sa.text("SELECT version_num FROM alembic_version ORDER BY version_num")
        ).scalars()
    )
    ready = revisions == [FINAL_SCHEMA_REVISION]
    current = revisions[0] if len(revisions) == 1 else None
    return {
        "status": "ready" if ready else "not_ready",
        "audit_level": "light",
        "expected_revision": FINAL_SCHEMA_REVISION,
        "current_revision": current,
        "revisions": revisions,
        "revision_ready": ready,
        "fingerprint": _metadata_fingerprint(),
        "reasons": (
            ["database revision matches the fresh schema"]
            if ready
            else [
                "Alembic revision is "
                f"{', '.join(revisions) if revisions else '<none>'}; "
                f"expected {FINAL_SCHEMA_REVISION}"
            ]
        ),
    }


def _safe_storage_health(db: Session) -> dict[str, object]:
    try:
        return build_artifact_storage_health(db)
    except Exception as exc:  # noqa: BLE001 - readiness must stay diagnostic.
        return {
            "profile": "aichiver-artifact-storage-health-v1",
            "status": "error",
            "error_kind": type(exc).__name__,
            "message": str(exc)[:300],
        }


def _safe_artifact_bootstrap(
    db: Session,
    settings: Settings,
) -> dict[str, object]:
    try:
        storage = LocalArtifactStorage(
            settings.local_artifact_root,
            packfile_max_bytes=settings.local_artifact_packfile_max_bytes,
        )
        artifact_file, artifact = require_empty_artifact(db, storage=storage)
    except Exception as exc:  # noqa: BLE001 - readiness must stay diagnostic.
        return {
            "profile": "aichiver-empty-artifact-bootstrap-v1",
            "status": "error",
            "error_kind": type(exc).__name__,
            "message": str(exc)[:300],
        }
    return {
        "profile": "aichiver-empty-artifact-bootstrap-v1",
        "status": "ready",
        "artifact_file_id": int(artifact_file.id),
        "artifact_id": artifact_id_wire(int(artifact.id)),
        "written_bytes": int(artifact_file.written_bytes),
    }
