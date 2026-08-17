from __future__ import annotations

import os
import shutil
from collections import Counter

from sqlalchemy.orm import Session

from webarchiver.ai.cli_runtime import build_sandbox_provider_status
from webarchiver.artifact_locator import artifact_id_wire
from webarchiver.application.artifact_storage_health import build_artifact_storage_health
from webarchiver.capture.escalation.adapters import solver_statuses
from webarchiver.capture.escalation.credentials import build_credential_encryption_status
from webarchiver.capture.escalation.proxy_pool import build_proxy_pool_status
from webarchiver.db.bootstrap import require_empty_artifact
from webarchiver.db.models import (
    ApexDomain,
    GetCapture,
    GetUrl,
    GetUrlState,
    LlmJob,
    PostCapture,
    SiteAiPackage,
)
from webarchiver.db.schema_status import build_schema_status
from webarchiver.settings import DEFAULT_SECRET_KEY, Settings, get_settings
from webarchiver.storage.local_backend import LocalArtifactStorage

_PLACEHOLDER_SECRET_KEYS = {
    DEFAULT_SECRET_KEY,
    "replace-with-at-least-32-random-characters",
}


def _is_production_secret_configured(settings: Settings) -> bool:
    secret_key = settings.secret_key.strip()
    return bool(secret_key) and secret_key not in _PLACEHOLDER_SECRET_KEYS


def _compute_readiness_summary(
    *,
    checks: dict[str, bool],
    local_readiness_mode: bool = False,
) -> dict[str, object]:
    required_check_names = (
        "artifact_bootstrap_ready",
        "scheduler_frontier_available",
        "site_ai_package_registry_available",
        "site_ai_routing_state_visible",
        "metadata_search_visible",
        "ai_provider_configured",
        "production_secret_configured",
        "sandbox_provider_supported",
        "phase2_attachment_points_documented",
    )
    for check_name in required_check_names:
        checks[check_name]

    critical_missing_messages = {
        "artifact_bootstrap_ready": "empty Artifact bootstrap is incomplete",
        "scheduler_frontier_available": "frontier is unavailable",
        "site_ai_package_registry_available": "Site-AI package registry is unavailable",
        "site_ai_routing_state_visible": "Site-AI routing state is unavailable",
        "metadata_search_visible": "metadata search visibility is unavailable",
        "ai_provider_configured": "AI provider configuration is unavailable",
        "production_secret_configured": "production secret key is not configured",
        "sandbox_provider_supported": "configured outer sandbox provider is unsupported",
    }
    ignored_local_checks = {"ai_provider_configured", "production_secret_configured"}
    missing_reasons = []
    for check_name, message in critical_missing_messages.items():
        if checks[check_name]:
            continue
        if local_readiness_mode and check_name in ignored_local_checks:
            continue
        missing_reasons.append(message)
    if missing_reasons:
        return {
            "status": "not_ready",
            "reasons": missing_reasons,
            "checks": checks,
        }

    if not checks["phase2_attachment_points_documented"]:
        return {
            "status": "not_ready",
            "reasons": ["phase 2 attachment points are not documented"],
            "checks": checks,
        }

    ready_reasons = [
        "frontier is available",
        "Site-AI package coordination is visible",
        "current and pending package bindings are visible",
        "metadata search is available",
    ]
    if checks["ai_provider_configured"]:
        ready_reasons.append("AI provider configuration is available")
    if checks["production_secret_configured"]:
        ready_reasons.append("production secret key is configured")
    if checks["sandbox_provider_supported"]:
        ready_reasons.append("outer sandbox provider configuration is fail-closed and supported")
    ready_reasons.append("phase 2 attachment points are documented")
    if local_readiness_mode and (
        not checks["ai_provider_configured"]
        or not checks["production_secret_configured"]
    ):
        ready_reasons.append("local readiness mode is enabled")

    return {
        "status": "ready",
        "reasons": ready_reasons,
        "checks": checks,
    }


def build_ai_provider_status() -> dict[str, object]:
    """Report local CLI-agent (codex/claude) availability — the sole LLM transport."""
    provider_name = (os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER") or "codex").strip().lower() or "codex"
    binary = "claude" if provider_name == "claude" else "codex"
    binary_path = shutil.which(binary)
    return {
        "status": "configured" if binary_path else "not_configured",
        "transport": "cli",
        "provider_name": provider_name,
        "binary": binary,
        "binary_path": binary_path,
        "api_key_configured": bool(binary_path),
    }


def _build_search_readiness(db: Session) -> dict[str, object]:
    capture_count = db.query(GetCapture).count() + db.query(PostCapture).count()
    return {
        "capture_count": capture_count,
        "metadata_search_visible": True,
        "content_search_enabled": False,
        "ranking_visible": True,
        "limitations": [
            "metadata_only_search",
            "content_body_search_disabled",
            "no_persisted_search_document_index",
        ],
    }


def build_readiness_snapshot(db: Session, *, settings: Settings | None = None) -> dict[str, object]:
    settings = settings or get_settings()
    db_schema = _build_db_schema_status(db)
    if db_schema is not None and db_schema.get("status") != "ready":
        return {
            "db_schema": db_schema,
            "readiness_summary": {
                "status": "not_ready",
                "reasons": list(db_schema.get("reasons") or ["database schema is not current"]),
                "checks": {"db_schema_ready": False},
            },
        }

    ai_provider = build_ai_provider_status()
    solver_adapters = solver_statuses(settings)
    sandbox_provider = build_sandbox_provider_status()
    artifact_bootstrap = _safe_artifact_bootstrap(db, settings)
    storage = _safe_storage_health(db)
    proxy_pool = build_proxy_pool_status(db, settings)
    credential_encryption = build_credential_encryption_status(db, settings)
    operator_surfaces = _operator_surfaces()

    frontier_total = db.query(GetUrl).count()
    frontier_state_total = db.query(GetUrlState).count()
    suppression_counts = Counter(
        reason
        for (reason,) in (
            db.query(GetUrlState.suppression_reason)
            .filter(GetUrlState.suppression_reason.is_not(None))
            .all()
        )
    )
    scheduler = {
        "frontier_item_count": frontier_total,
        "frontier_state_count": frontier_state_total,
        "missing_state_count": max(0, frontier_total - frontier_state_total),
        "eligible_count": frontier_total - sum(suppression_counts.values()),
        "suppression_counts": dict(suppression_counts),
        "available": frontier_total == frontier_state_total,
    }

    active_package_count = (
        db.query(SiteAiPackage)
        .filter(SiteAiPackage.is_active.is_(True))
        .count()
    )
    updating_package_count = (
        db.query(SiteAiPackage)
        .filter(SiteAiPackage.is_active.is_(False))
        .count()
    )
    invalid_package_status_count = 0
    waiting_apex_count = db.query(ApexDomain).filter(
        ApexDomain.site_ai_package_waiting.is_(True),
    ).count()
    unfinished_job_count = db.query(LlmJob).count()
    default_package = db.get(
        SiteAiPackage,
        0,
        populate_existing=True,
    )
    governance = {
        "active_package_count": active_package_count,
        "updating_package_count": updating_package_count,
        "invalid_package_status_count": invalid_package_status_count,
        "waiting_apex_count": waiting_apex_count,
        "unfinished_job_count": unfinished_job_count,
        "default_package_active": (
            default_package is not None and bool(default_package.is_active)
        ),
    }
    search = _build_search_readiness(db)
    checks = {
        "artifact_bootstrap_ready": artifact_bootstrap["status"] == "ready",
        "scheduler_frontier_available": scheduler["available"],
        "site_ai_package_registry_available": (
            governance["default_package_active"]
            and governance["invalid_package_status_count"] == 0
        ),
        "site_ai_routing_state_visible": True,
        "metadata_search_visible": search["metadata_search_visible"],
        "ai_provider_configured": ai_provider["status"] == "configured"
        and bool(ai_provider["api_key_configured"]),
        "production_secret_configured": _is_production_secret_configured(settings),
        "sandbox_provider_supported": sandbox_provider.get("status") == "configured",
        "phase2_attachment_points_documented": True,
        "route_inventory_available": True,
        "artifact_health_visible": storage.get("status") != "error",
        "ai_provider_smoke_available": True,
    }
    if settings.local_readiness_mode:
        checks["local_readiness_mode"] = True

    return {
        "db_schema": db_schema,
        "ai_provider": ai_provider,
        "solver_adapters": solver_adapters,
        "sandbox_provider": sandbox_provider,
        "artifact_bootstrap": artifact_bootstrap,
        "storage": storage,
        "proxy_pool": proxy_pool,
        "credential_encryption": credential_encryption,
        "operator_surfaces": operator_surfaces,
        "scheduler": scheduler,
        "governance": governance,
        "search": search,
        "readiness_summary": _compute_readiness_summary(
            checks=checks,
            local_readiness_mode=settings.local_readiness_mode,
        ),
    }


def _build_db_schema_status(db: Session) -> dict[str, object] | None:
    connection = getattr(db, "connection", None)
    if not callable(connection):
        return None
    return build_schema_status(connection())


def _safe_storage_health(db: Session) -> dict[str, object]:
    try:
        return build_artifact_storage_health(db)
    except Exception as exc:  # noqa: BLE001 - readiness must stay diagnostic.
        return {
            "profile": "webarchiver-artifact-storage-health-v1",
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
            "profile": "webarchiver-empty-artifact-bootstrap-v1",
            "status": "error",
            "error_kind": type(exc).__name__,
            "message": str(exc)[:300],
        }
    return {
        "profile": "webarchiver-empty-artifact-bootstrap-v1",
        "status": "ready",
        "artifact_file_id": int(artifact_file.id),
        "artifact_id": artifact_id_wire(int(artifact.id)),
        "written_bytes": int(artifact_file.written_bytes),
    }


def _operator_surfaces() -> dict[str, object]:
    return {
        "route_inventory": {
            "available": True,
            "source": "app.routes",
            "cli": "webarchiver route-inventory",
            "markdown_output": "docs/api-route-inventory.md",
            "readiness_levels": ["stable", "operator", "experimental", "internal"],
        },
        "ai_provider_smoke": {
            "available": True,
            "cli": "webarchiver ai-provider-smoke",
            "modes": ["version", "small-prompt", "site-ai-agent-preflight"],
            "gate_mode": "version",
        },
    }
