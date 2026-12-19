"""Mount migagent's configuration, call-site, preview and upstream-health panel."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from migagent.web import create_router
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.authoring.execution import aichiver_adapter_options
from aichiver.authoring.execution_policy import (
    SCENE_META,
    SCOPE_LABELS,
    ExecutionPolicy,
    ExecutionPolicyRepository,
)
from aichiver.authoring.generation import prompts as _authoring_prompts  # noqa: F401
from aichiver.authoring.generation import (
    target_catalog as _target_catalog,  # noqa: F401
)
from aichiver.crawl.learning import llm_labels as _llm_labels  # noqa: F401
from migagent import Configuration, RuntimeGroup


class _PolicyBridge:
    def __init__(self, request: Request, db: Session):
        self._request = request
        self._db = db

    def read_state(self) -> tuple[Configuration, dict[str, dict[str, Any]]]:
        return self._state(lock=self._request.method in {"PATCH", "PUT", "DELETE"})

    def _state(self, *, lock: bool) -> tuple[Configuration, dict[str, dict[str, Any]]]:
        policy = ExecutionPolicyRepository().read(self._db, lock=lock)
        return policy.configuration, policy.scene_extras

    def save_state(
        self,
        configuration: Configuration,
        scene_extras: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[Configuration, dict[str, dict[str, Any]]]:
        repo = ExecutionPolicyRepository()
        if scene_extras is None:
            _, scene_extras = self._state(lock=True)
        validated = ExecutionPolicy.model_validate({"configuration": configuration, "scene_extras": scene_extras})
        saved = repo.save(self._db, validated)
        self._db.commit()
        return saved.configuration, saved.scene_extras

    def get_capacity(self) -> Any:
        resources = getattr(self._request.app.state, "resources", None)
        authoring = getattr(resources, "authoring", None)
        return None if authoring is None else authoring.executor.capacity

    def get_runner(self):
        resources = getattr(self._request.app.state, "resources", None)
        authoring = getattr(resources, "authoring", None)
        return authoring.executor.runner if authoring is not None else None

    def get_runtime(self):
        resources = self._request.app.state.resources
        workflow = getattr(resources, "workflow", None)
        if workflow is None:
            return None
        labels = getattr(resources, "topic_page_label_provider", None)
        runtimes = [workflow.engine]
        if getattr(labels, "runtime", None):
            runtimes.append(labels.runtime)
        return RuntimeGroup(runtimes, read_only=resources.console_only)


def _bridge(request: Request, db: Annotated[Session, Depends(db_session)]) -> _PolicyBridge:
    return _PolicyBridge(request, db)


router = APIRouter()
router.include_router(
    create_router(
        bridge_dependency=_bridge,
        adapter_options=aichiver_adapter_options,
        scopes=SCOPE_LABELS,
        scene_meta=SCENE_META,
        show_jobs=True,
        allow_submit=False,
        show_runs=True,
        show_total_concurrency=False,
    ),
    prefix="/llm-config",
)
