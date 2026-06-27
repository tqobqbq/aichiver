from __future__ import annotations

import os
import shutil
from collections import Counter

from sqlalchemy import func
from sqlalchemy.orm import Session

from webarchiver.ai.cli_runtime import build_sandbox_provider_status
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.storage_lifecycle import build_artifact_storage_health
from webarchiver.application.worker_preflight import build_worker_preflight
from webarchiver.capture.escalation.adapters import solver_statuses
from webarchiver.capture.escalation.credentials import build_credential_encryption_status
from webarchiver.capture.escalation.proxy_pool import build_proxy_pool_status
from webarchiver.db.models import (
    CrawlerScript,
    GetCapture,
    PostCapture,
    ScriptTrial,
)
from webarchiver.db.schema_status import build_schema_status
from webarchiver.script_runtime.helpers import meets_trial_gate
from webarchiver.settings import DEFAULT_SECRET_KEY, Settings, get_settings

_SCHEDULER_STATUSES = ("queued", "blocked", "retry", "revisit")
_GOVERNANCE_STATUSES = ("trial", "validated", "active")
_SUPPRESSION_HINTS = (
    "failure-backoff",
    "search-results",
    "auth-required",
    "non-html-asset",
    "terminal-http",
)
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
    gray_zone_count: int,
    local_readiness_mode: bool = False,
) -> dict[str, object]:
    required_check_names = (
        "scheduler_projection_available",
        "governance_trial_surface_available",
        "governance_active_selection_visible",
        "metadata_search_visible",
        "ai_provider_configured",
        "production_secret_configured",
        "sandbox_provider_supported",
        "phase2_attachment_points_documented",
    )
    for check_name in required_check_names:
        checks[check_name]

    critical_missing_messages = {
        "scheduler_projection_available": "frontier projection is unavailable",
        "governance_trial_surface_available": "trial evidence is not visible",
        "governance_active_selection_visible": "active script selection is not visible",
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

    if gray_zone_count > 0:
        return {
            "status": "needs_review",
            "reasons": ["active scripts need stronger trial evidence review"],
            "checks": checks,
        }

    ready_reasons = [
        "frontier projection is available",
        "trial evidence is visible",
        "active scripts are visible through stable governance state",
        "route package selection is visible",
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
    capture_count = (
        db.query(GetCapture).filter(GetCapture.is_deleted.is_(False)).count()
        + db.query(PostCapture).filter(PostCapture.is_deleted.is_(False)).count()
    )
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

    projected_items = FrontierRunner().project_frontier(db, limit=500, include_suppressed=True)
    ai_provider = build_ai_provider_status()
    solver_adapters = solver_statuses(settings)
    sandbox_provider = build_sandbox_provider_status()
    storage = _safe_storage_health(db)
    worker = build_worker_preflight(settings=settings, check_db=False)
    proxy_pool = build_proxy_pool_status(db, settings)
    credential_encryption = build_credential_encryption_status(db, settings)
    operator_surfaces = _operator_surfaces()

    scheduler_status_counts = {status: 0 for status in _SCHEDULER_STATUSES}
    suppression_counts: Counter[str] = Counter({hint: 0 for hint in _SUPPRESSION_HINTS})

    for item in projected_items:
        if item.status in scheduler_status_counts:
            scheduler_status_counts[item.status] += 1

        suppression_hint = item.hints.suppression_hint
        if suppression_hint is not None:
            suppression_counts[suppression_hint] += 1

    scheduler = {
        "frontier_item_count": len(projected_items),
        "status_counts": scheduler_status_counts,
        "suppression_counts": dict(suppression_counts),
        "projection_available": True,
        "durable_queue_enabled": False,
    }

    script_rows = db.query(CrawlerScript).order_by(CrawlerScript.id.asc()).all()
    recent_trial_rows = db.query(ScriptTrial).order_by(ScriptTrial.id.desc()).limit(20).all()
    successful_validated_trial_counts = {
        script_id: successful_validated_trial_count
        for script_id, successful_validated_trial_count in (
            db.query(
                ScriptTrial.script_id,
                func.count(ScriptTrial.id),
            )
            .filter(
                ScriptTrial.success.is_(True),
                ScriptTrial.self_validation_passed.is_(True),
            )
            .group_by(ScriptTrial.script_id)
            .all()
        )
    }

    governance_status_counts = {status: 0 for status in _GOVERNANCE_STATUSES}
    active_script_count = 0
    ddl_ready_script_count = 0
    gray_zone_count = 0

    for script in script_rows:
        status_value = getattr(script.status, "value", script.status)
        if status_value in governance_status_counts:
            governance_status_counts[status_value] += 1

        if script.is_active:
            active_script_count += 1

        if meets_trial_gate(
            successful_validated_trials=successful_validated_trial_counts.get(script.id, 0),
            reviewed_at=script.reviewed_at,
        ):
            ddl_ready_script_count += 1

        if script.is_active and script.reviewed_at is None:
            gray_zone_count += 1

    recent_trial_summary = {
        "total": len(recent_trial_rows),
        "successful": sum(1 for trial in recent_trial_rows if trial.success),
        "failed": sum(1 for trial in recent_trial_rows if not trial.success),
        "validated": sum(1 for trial in recent_trial_rows if trial.self_validation_passed),
    }
    governance = {
        "script_count": len(script_rows),
        "active_script_count": active_script_count,
        "status_counts": governance_status_counts,
        "recent_trial_summary": recent_trial_summary,
        "ddl_ready_script_count": ddl_ready_script_count,
        "trial_surface_available": True,
        "active_selection_visible": True,
        "gray_zone_count": gray_zone_count,
    }
    search = _build_search_readiness(db)
    checks = {
        "scheduler_projection_available": scheduler["projection_available"],
        "governance_trial_surface_available": governance["trial_surface_available"],
        "governance_active_selection_visible": governance["active_selection_visible"],
        "metadata_search_visible": search["metadata_search_visible"],
        "ai_provider_configured": ai_provider["status"] == "configured"
        and bool(ai_provider["api_key_configured"]),
        "production_secret_configured": _is_production_secret_configured(settings),
        "sandbox_provider_supported": sandbox_provider.get("status") == "configured",
        "phase2_attachment_points_documented": True,
        "route_inventory_available": True,
        "artifact_health_visible": storage.get("status") != "error",
        "worker_preflight_visible": True,
        "ai_provider_smoke_available": True,
    }
    if settings.local_readiness_mode:
        checks["local_readiness_mode"] = True

    return {
        "db_schema": db_schema,
        "ai_provider": ai_provider,
        "solver_adapters": solver_adapters,
        "sandbox_provider": sandbox_provider,
        "storage": storage,
        "worker": worker,
        "proxy_pool": proxy_pool,
        "credential_encryption": credential_encryption,
        "operator_surfaces": operator_surfaces,
        "scheduler": scheduler,
        "governance": governance,
        "search": search,
        "readiness_summary": _compute_readiness_summary(
            checks=checks,
            gray_zone_count=governance["gray_zone_count"],
            local_readiness_mode=settings.local_readiness_mode,
        ),
    }


def _build_db_schema_status(db: Session) -> dict[str, object] | None:
    get_bind = getattr(db, "get_bind", None)
    if not callable(get_bind):
        return None
    return build_schema_status(get_bind())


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
