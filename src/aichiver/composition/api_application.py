"""Production composition root for the FastAPI application."""

from __future__ import annotations

from fastapi import FastAPI

from aichiver.api.app import create_app
from aichiver.api.background import (
    BackgroundMaintenanceService,
    build_default_background_maintenance_service,
)
from aichiver.api.lifecycle import ApiRuntimeBindings
from aichiver.api.runtime import ApiRuntime
from aichiver.composition.api import (
    ApiRuntimeManager,
    build_api_runtime_manager,
)


def build_api_application(
    *,
    runtime_manager: ApiRuntimeManager | None = None,
    background_maintenance_service: BackgroundMaintenanceService | None = None,
    site_ai_frontend: object | None = None,
    site_ai_package_render: object | None = None,
) -> FastAPI:
    runtime = runtime_manager or build_api_runtime_manager()

    def bind_runtime_services(started: ApiRuntime) -> ApiRuntimeBindings:
        try:
            execution = started.require_execution()
        except Exception:
            execution = None
        frontend = (
            site_ai_frontend
            if site_ai_frontend is not None
            else getattr(execution, "frontend_runtime", None)
        )
        package_render = (
            site_ai_package_render
            if site_ai_package_render is not None
            else getattr(execution, "package_render_service", None)
        )
        maintenance = background_maintenance_service
        frontier_runner = getattr(execution, "frontier_runner", None)
        if maintenance is None and frontier_runner is not None:
            maintenance = build_default_background_maintenance_service(
                frontier_runner=frontier_runner,
            )
        return ApiRuntimeBindings(
            frontend=frontend,
            package_render=package_render,
            background_maintenance=maintenance,
        )

    application = create_app(
        runtime_manager=runtime,
        runtime_binding_factory=bind_runtime_services,
    )
    application.state.site_ai_frontend = site_ai_frontend
    application.state.site_ai_package_render = site_ai_package_render
    application.state.background_maintenance_service = (
        background_maintenance_service
    )
    return application


app = build_api_application()


__all__ = ["app", "build_api_application"]
