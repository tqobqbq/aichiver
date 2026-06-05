from __future__ import annotations

import contextlib
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from webarchiver.api.background_maintenance import (
    BackgroundMaintenanceService,
    build_default_background_maintenance_service,
    maintenance_lifespan,
)
from webarchiver.api.routes_auth import router as auth_router
from webarchiver.api.routes_captures import router as captures_router
from webarchiver.api.routes_domains import router as domains_router
from webarchiver.api.routes_executions import router as executions_router
from webarchiver.api.routes_frontier import router as frontier_router
from webarchiver.api.routes_generated_scripts import router as generated_scripts_router
from webarchiver.api.routes_human_handoff import router as human_handoff_router
from webarchiver.api.routes_overview import router as overview_router
from webarchiver.api.routes_plugin import router as plugin_router
from webarchiver.api.routes_replay import router as replay_router
from webarchiver.api.routes_route_packages import router as route_packages_router
from webarchiver.api.routes_readiness import router as readiness_router
from webarchiver.api.routes_review_dashboard import router as review_dashboard_router
from webarchiver.api.routes_scripts import router as scripts_router
from webarchiver.api.routes_script_templates import router as script_templates_router
from webarchiver.api.routes_search import router as search_router
from webarchiver.api.routes_site_ai import router as site_ai_router
from webarchiver.api.routes_topic_review import router as topic_review_router
from webarchiver.api.routes_tables import router as tables_router
from webarchiver.settings import get_settings

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
STATIC_DIR = WEB_DIR / "static"
INDEX_TEMPLATE = WEB_DIR / "templates" / "index.html"


def create_app(
    *,
    background_maintenance_service: BackgroundMaintenanceService | None = None,
) -> FastAPI:
    settings = get_settings()
    maintenance_service = background_maintenance_service or build_default_background_maintenance_service()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        async with maintenance_lifespan(maintenance_service):
            yield

    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    app.state.background_maintenance_service = maintenance_service
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/health")
    def health() -> JSONResponse:
        background_maintenance = maintenance_service.status_snapshot()
        status = "degraded" if _background_maintenance_has_current_error(background_maintenance) else "ok"
        return JSONResponse(
            {
                "status": status,
                "app": settings.app_name,
                "background_maintenance": background_maintenance,
                "operations_profile": _health_operations_profile(
                    service_status=status,
                    background_maintenance=background_maintenance,
                ),
            }
        )

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return INDEX_TEMPLATE.read_text(encoding="utf-8")

    app.include_router(auth_router)
    app.include_router(domains_router)
    app.include_router(executions_router)
    app.include_router(overview_router)
    app.include_router(captures_router)
    app.include_router(frontier_router)
    app.include_router(review_dashboard_router)
    app.include_router(scripts_router)
    app.include_router(script_templates_router)
    app.include_router(generated_scripts_router)
    app.include_router(search_router)
    app.include_router(site_ai_router)
    app.include_router(topic_review_router)
    app.include_router(tables_router)
    app.include_router(replay_router)
    app.include_router(plugin_router)
    app.include_router(readiness_router)
    app.include_router(route_packages_router)
    app.include_router(human_handoff_router)
    return app


def _background_maintenance_has_current_error(snapshot: dict[str, object]) -> bool:
    return any(
        isinstance(task_snapshot, dict) and bool(task_snapshot.get("last_error"))
        for task_snapshot in snapshot.values()
    )


def _health_operations_profile(
    *,
    service_status: str,
    background_maintenance: dict[str, object],
) -> dict[str, object]:
    task_status_counts: dict[str, int] = {}
    error_type_counts: dict[str, int] = {}
    advisory_lock_last_acquired_counts: dict[str, int] = {}
    task_count = 0
    current_error_task_count = 0
    advisory_lock_enabled_task_count = 0
    advisory_lock_skipped_total = 0
    for task_snapshot in background_maintenance.values():
        if not isinstance(task_snapshot, dict) or "status" not in task_snapshot:
            continue
        task_count += 1
        task_status = _low_cardinality_status(task_snapshot.get("status"))
        task_status_counts[task_status] = task_status_counts.get(task_status, 0) + 1
        error_type = _low_cardinality_error_type(task_snapshot.get("last_error"))
        if error_type is not None:
            current_error_task_count += 1
            error_type_counts[error_type] = error_type_counts.get(error_type, 0) + 1
        advisory_lock = task_snapshot.get("advisory_lock")
        if not isinstance(advisory_lock, dict):
            continue
        if advisory_lock.get("enabled") is True:
            advisory_lock_enabled_task_count += 1
        skipped_count = advisory_lock.get("skipped_count")
        if isinstance(skipped_count, int) and not isinstance(skipped_count, bool) and skipped_count > 0:
            advisory_lock_skipped_total += skipped_count
        acquired_bucket = _advisory_lock_acquired_bucket(advisory_lock.get("last_acquired"))
        if acquired_bucket is not None:
            advisory_lock_last_acquired_counts[acquired_bucket] = (
                advisory_lock_last_acquired_counts.get(acquired_bucket, 0) + 1
            )

    return {
        "profile": "opentelemetry-prometheus-inspired-api-health-operations-profile-v1",
        "source": "api.app.health",
        "service_status": _low_cardinality_status(service_status),
        "background_maintenance_enabled": background_maintenance.get("enabled") is True,
        "task_count": task_count,
        "task_status_counts": dict(sorted(task_status_counts.items())),
        "current_error_task_count": current_error_task_count,
        "error_type_counts": dict(sorted(error_type_counts.items())),
        "advisory_lock_enabled_task_count": advisory_lock_enabled_task_count,
        "advisory_lock_skipped_total": advisory_lock_skipped_total,
        "advisory_lock_last_acquired_counts": dict(sorted(advisory_lock_last_acquired_counts.items())),
        "limitations": [
            "compact_health_profile_only",
            "low_cardinality_fields_only",
            "not_raw_error_text",
            "not_raw_advisory_lock_keys",
            "not_worker_identity",
            "not_raw_urls",
        ],
    }


def _low_cardinality_status(value: object) -> str:
    if not isinstance(value, str):
        return "unknown"
    text = value.strip().lower()
    return text if text in {"ok", "degraded", "active", "disabled", "unknown"} else "unknown"


def _low_cardinality_error_type(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    prefix = text.split(":", 1)[0].strip()
    if not prefix:
        return "error"
    if len(prefix) > 80 or not all(character.isalnum() or character in {"_", "."} for character in prefix):
        return "error"
    return prefix


def _advisory_lock_acquired_bucket(value: object) -> str | None:
    if value is True:
        return "acquired"
    if value is False:
        return "busy"
    return None


app = create_app()
