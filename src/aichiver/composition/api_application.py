"""Production composition root for the FastAPI application."""

from __future__ import annotations

from fastapi import FastAPI

from aichiver.api.app import create_app
from aichiver.api.lifecycle import ApiRuntimeBindings
from aichiver.api.runtime import ApiRuntime
from aichiver.composition.api import (
    ApiRuntimeManager,
    build_api_runtime_manager,
)
from aichiver.application.learning.page_predictor import (
    DurablePageModelPredictor,
)
from aichiver.learning.discovery.policy import (
    PolicyError,
    load_topic_learning_policy,
)
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.settings import learning_settings


def build_api_application(
    *,
    runtime_manager: ApiRuntimeManager | None = None,
    site_ai_frontend: object | None = None,
    site_ai_package_render: object | None = None,
    topic_page_label_provider: object | None = None,
    topic_page_model_predictor: object | None = None,
    learning_checkpoint_reader: object | None = None,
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
        return ApiRuntimeBindings(
            frontend=frontend,
            package_render=package_render,
        )

    application = create_app(
        runtime_manager=runtime,
        runtime_binding_factory=bind_runtime_services,
    )
    application.state.site_ai_frontend = site_ai_frontend
    application.state.site_ai_package_render = site_ai_package_render
    page_model_predictor = topic_page_model_predictor
    checkpoint_reader = learning_checkpoint_reader
    if page_model_predictor is None or checkpoint_reader is None:
        checkpoint_store = FamilyCheckpointStore(
            learning_settings().learning_checkpoint_path
        )
        if page_model_predictor is None and _page_predictions_enabled():
            page_model_predictor = DurablePageModelPredictor(checkpoint_store)
        if checkpoint_reader is None:
            checkpoint_reader = checkpoint_store
    application.state.topic_page_label_provider = topic_page_label_provider
    application.state.topic_page_model_predictor = page_model_predictor
    application.state.learning_checkpoint_reader = checkpoint_reader
    return application


def _page_predictions_enabled() -> bool:
    try:
        return load_topic_learning_policy().mode.predicts
    except (PolicyError, OSError, UnicodeError):
        return False


app = build_api_application()


__all__ = ["app", "build_api_application"]
