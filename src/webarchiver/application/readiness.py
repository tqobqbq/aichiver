from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Callable

from sqlalchemy import func
from sqlalchemy.orm import Session

from webarchiver.ai.codex_config import CodexAIConfig, CodexAIConfigError, resolve_codex_ai_config
from webarchiver.application.frontier import FrontierRunner
from webarchiver.db.models import (
    CaptureSearchDocument,
    CrawlerScript,
    DomainRoutePackage,
    FrontierReadyQueue,
    GetCapture,
    PostCapture,
    ScriptTrial,
)
from webarchiver.script_runtime.helpers import meets_trial_gate
from webarchiver.settings import DEFAULT_SECRET_KEY, Settings, get_settings

_SCHEDULER_STATUSES = ("queued", "blocked", "retry", "revisit")
_GOVERNANCE_STATUSES = ("trial", "validated", "active")
_ROUTE_PACKAGE_STATUSES = ("draft", "validated", "trial", "active", "disabled", "rejected", "rolled_back")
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
_EXPECTED_SCHEMA_HEAD = "0099_add_capture_search_document_search_vector"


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
        "scheduler_domain_budget_visible",
        "governance_trial_surface_available",
        "governance_active_selection_visible",
        "route_package_selection_visible",
        "search_index_visible",
        "ai_provider_configured",
        "production_secret_configured",
        "phase2_attachment_points_documented",
    )
    for check_name in required_check_names:
        checks[check_name]

    critical_missing_messages = {
        "scheduler_projection_available": "frontier projection is unavailable",
        "scheduler_domain_budget_visible": "domain cooldown state is not visible",
        "governance_trial_surface_available": "trial evidence is not visible",
        "governance_active_selection_visible": "active script selection is not visible",
        "route_package_selection_visible": "route package selection is not visible",
        "search_index_visible": "search index visibility is unavailable",
        "ai_provider_configured": "AI provider configuration is unavailable",
        "production_secret_configured": "production secret key is not configured",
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
        "domain cooldown state is visible",
        "trial evidence is visible",
        "active scripts are visible through stable governance state",
        "route package selection is visible",
        "search index visibility is available",
    ]
    if checks["ai_provider_configured"]:
        ready_reasons.append("AI provider configuration is available")
    if checks["production_secret_configured"]:
        ready_reasons.append("production secret key is configured")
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


def build_ai_provider_status(
    *,
    config_resolver: Callable[[], CodexAIConfig] = resolve_codex_ai_config,
) -> dict[str, object]:
    try:
        config = config_resolver()
    except CodexAIConfigError as exc:
        return {
            "status": "not_configured",
            "error": str(exc),
            "api_key_configured": False,
        }

    lineage = config.public_lineage()
    return {
        "status": "configured",
        "model": lineage["model"],
        "provider_id": lineage["provider_id"],
        "provider_name": lineage["provider_name"],
        "base_url": lineage["base_url"],
        "wire_api": lineage["wire_api"],
        "config_path": lineage["config_path"],
        "api_key_configured": bool(config.api_key),
        "api_key_source": config.api_key_source,
    }


def _build_search_readiness(db: Session) -> dict[str, object]:
    try:
        capture_count = (
            db.query(GetCapture).filter(GetCapture.is_deleted.is_(False)).count()
            + db.query(PostCapture).filter(PostCapture.is_deleted.is_(False)).count()
        )
        index_document_count = db.query(CaptureSearchDocument).count()
    except Exception as exc:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            rollback()
        return {
            "capture_count": None,
            "index_document_count": None,
            "unindexed_capture_count": None,
            "index_visible": False,
            "ranking_visible": False,
            "schema": {
                "status": "drift",
                "expected_head": _EXPECTED_SCHEMA_HEAD,
                "action": "make local-migrate",
                "error_kind": type(exc).__name__,
                "error": _compact_error_message(exc),
            },
        }
    return {
        "capture_count": capture_count,
        "index_document_count": index_document_count,
        "unindexed_capture_count": max(capture_count - index_document_count, 0),
        "index_visible": True,
        "ranking_visible": True,
    }


def _compact_error_message(exc: Exception) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return text[:240]


def _stale_claimed_ready_queue_count(db: Session, *, now: datetime) -> int:
    try:
        rows = (
            db.query(FrontierReadyQueue)
            .filter(FrontierReadyQueue.crawl_status == "claimed")
            .limit(1000)
            .all()
        )
    except Exception:
        return 0
    stale_count = 0
    for row in rows:
        claim = getattr(row, "row_key_json", None)
        claim = claim.get("claim") if isinstance(claim, dict) else None
        claim_expires_at = claim.get("claim_expires_at") if isinstance(claim, dict) else None
        if isinstance(claim_expires_at, str):
            try:
                claim_expires_at = datetime.fromisoformat(claim_expires_at)
            except ValueError:
                claim_expires_at = None
        if isinstance(claim_expires_at, datetime):
            if claim_expires_at.tzinfo is None:
                claim_expires_at = claim_expires_at.replace(tzinfo=UTC)
            if claim_expires_at <= now:
                stale_count += 1
    return stale_count


def build_readiness_snapshot(db: Session, *, settings: Settings | None = None) -> dict[str, object]:
    settings = settings or get_settings()
    projected_items = FrontierRunner().project_frontier(db, limit=500, include_suppressed=True)
    ai_provider = build_ai_provider_status()
    now = datetime.now(UTC)

    scheduler_status_counts = {status: 0 for status in _SCHEDULER_STATUSES}
    suppression_counts: Counter[str] = Counter({hint: 0 for hint in _SUPPRESSION_HINTS})
    active_cooldown_domains: set[int] = set()

    for item in projected_items:
        if item.status in scheduler_status_counts:
            scheduler_status_counts[item.status] += 1

        suppression_hint = item.hints.suppression_hint
        if suppression_hint is not None:
            suppression_counts[suppression_hint] += 1

        if not item.eligible_by_domain and item.next_eligible_at is not None:
            domain_id = getattr(item.apex_domain, "id", None)
            active_cooldown_domains.add(id(item.apex_domain) if domain_id is None else domain_id)

    stale_claimed_claim_count = _stale_claimed_ready_queue_count(db, now=now)

    scheduler = {
        "frontier_item_count": len(projected_items),
        "status_counts": scheduler_status_counts,
        "suppression_counts": dict(suppression_counts),
        "cooldown_domain_count": len(active_cooldown_domains),
        "stale_claimed_claim_count": stale_claimed_claim_count,
        "projection_available": True,
        "domain_budget_visible": True,
    }

    script_rows = db.query(CrawlerScript).order_by(CrawlerScript.id.asc()).all()
    route_package_rows = db.query(DomainRoutePackage).order_by(DomainRoutePackage.id.asc()).all()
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
    route_package_status_counts = {status: 0 for status in _ROUTE_PACKAGE_STATUSES}
    active_script_count = 0
    active_route_package_count = 0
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

    for route_package in route_package_rows:
        status_value = getattr(route_package.status, "value", route_package.status)
        if status_value in route_package_status_counts:
            route_package_status_counts[status_value] += 1
        if status_value == "active":
            active_route_package_count += 1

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
        "route_package_count": len(route_package_rows),
        "active_route_package_count": active_route_package_count,
        "route_package_status_counts": route_package_status_counts,
        "trial_surface_available": True,
        "active_selection_visible": True,
        "route_package_selection_visible": True,
        "gray_zone_count": gray_zone_count,
    }
    search = _build_search_readiness(db)
    checks = {
        "scheduler_projection_available": scheduler["projection_available"],
        "scheduler_domain_budget_visible": scheduler["domain_budget_visible"],
        "governance_trial_surface_available": governance["trial_surface_available"],
        "governance_active_selection_visible": governance["active_selection_visible"],
        "route_package_selection_visible": governance["route_package_selection_visible"],
        "search_index_visible": search["index_visible"],
        "ai_provider_configured": ai_provider["status"] == "configured"
        and bool(ai_provider["api_key_configured"]),
        "production_secret_configured": _is_production_secret_configured(settings),
        "phase2_attachment_points_documented": True,
    }
    if settings.local_readiness_mode:
        checks["local_readiness_mode"] = True

    return {
        "ai_provider": ai_provider,
        "scheduler": scheduler,
        "governance": governance,
        "search": search,
        "readiness_summary": _compute_readiness_summary(
            checks=checks,
            gray_zone_count=governance["gray_zone_count"],
            local_readiness_mode=settings.local_readiness_mode,
        ),
    }
