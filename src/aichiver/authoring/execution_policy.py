"""Persisted execution policy: migagent configuration for authoring and labeling."""

from __future__ import annotations

from enum import Enum
from typing import Any

from migagent import (
    ConcurrencyPolicy,
    ConfigBundle,
    Configuration,
    Profile,
    ScenePolicy,
    UpstreamPolicy,
    default_profile,
    validate_configuration_constraints,
)
from pydantic import model_validator
from sqlalchemy.orm import Session


class Scene(str, Enum):
    DISCOVERY = "discovery"
    INITIAL_GENERATION = "initial_generation"
    VALIDATION_REPAIR = "validation_repair"
    ACTIVATION_REPAIR = "activation_repair"
    MANUAL_REPAIR = "manual_repair"
    RUNTIME_DIAGNOSIS = "runtime_diagnosis"
    MANUAL_LABELS = "manual_labels"
    AUTO_LABELS = "auto_labels"

    @property
    def scope(self) -> str:
        return "labeling" if self in STATELESS_LABEL_SCENES else "authoring"


GENERATION_SCENES = frozenset(Scene) - {
    Scene.DISCOVERY,
    Scene.MANUAL_LABELS,
    Scene.AUTO_LABELS,
}
STATELESS_LABEL_SCENES = frozenset({Scene.MANUAL_LABELS, Scene.AUTO_LABELS})
SCOPE_LABELS = {
    "authoring": "脚本任务",
    "labeling": "页面标注",
}


DEFAULT_DISCOVERY_SKIP_OUTPUT: dict[str, Any] = {
    "action": "create",
    "package_id": None,
    "apex_id": None,
    "reason": "Discovery is skipped by policy; creating a new package.",
}
DEFAULT_PAGE_LABEL_SKIP_OUTPUT: dict[str, Any] = {
    "direct": "abstain",
    "discovery": "unknown",
}

SCENE_META: dict[str, dict[str, Any]] = {
    scene.value: {
        "scope_path": [scene.scope],
        "allows_http": scene in STATELESS_LABEL_SCENES,
        "allows_human": False,
        "allows_skip": scene in {Scene.DISCOVERY, *STATELESS_LABEL_SCENES},
        # Every call, including repairs, starts its own native session.
        "session_mode_locked": True,
    }
    for scene in Scene
}


class ExecutionPolicy(ConfigBundle):
    """Constrain the shared migagent configuration to the application's call sites."""

    @property
    def authoring_concurrency(self) -> int:
        return self.configuration.concurrency.scopes["authoring"]

    @property
    def labeling_concurrency(self) -> int:
        return self.configuration.concurrency.scopes["labeling"]

    def scene_primary_adapter(self, scene: Scene) -> str:
        return self.configuration.resolve_profile(scene.value, [scene.scope]).adapter

    def discovery_is_skip(self) -> bool:
        return self.scene_primary_adapter(Scene.DISCOVERY) == "skip"

    @model_validator(mode="after")
    def validate_host_invariants(self) -> ExecutionPolicy:
        validate_configuration_constraints(
            self.configuration,
            required_scenes={scene.value for scene in Scene},
            required_scopes=("authoring", "labeling"),
            scene_meta=SCENE_META,
        )
        return self


def default_execution_policy(
    profile: Profile | None = None,
    timeout: float = 5400.0,
    *,
    upstream: UpstreamPolicy | None = None,
) -> ExecutionPolicy:
    chosen = (
        default_profile(timeout_seconds=timeout)
        if profile is None
        else profile.model_copy(update={"id": "default", "timeout_seconds": timeout})
    )
    skip = default_profile("skip", id="skip")
    scenes: dict[str, ScenePolicy] = {}
    for scene in Scene:
        if scene == Scene.DISCOVERY:
            scenes[scene.value] = ScenePolicy(
                profiles=[chosen.id],
                session_mode="new",
                skip_output=dict(DEFAULT_DISCOVERY_SKIP_OUTPUT),
            )
        elif scene in STATELESS_LABEL_SCENES:
            scenes[scene.value] = ScenePolicy(
                profiles=[chosen.id],
                session_mode="new",
                skip_output=dict(DEFAULT_PAGE_LABEL_SKIP_OUTPUT),
            )
        else:
            scenes[scene.value] = ScenePolicy(
                profiles=[chosen.id],
                session_mode="new",
            )
    configuration = Configuration(
        profiles=[chosen, skip],
        scenes=scenes,
        concurrency=ConcurrencyPolicy(
            total=None,
            scopes={"authoring": 5, "labeling": 5},
        ),
        upstream=upstream if upstream is not None else UpstreamPolicy(),
    )
    return ExecutionPolicy(configuration=configuration)


class ExecutionPolicyRepository:
    def read(self, db: Session, *, lock: bool = False) -> ExecutionPolicy:
        from aichiver.db.models import LlmExecutionPolicy

        return ExecutionPolicy.model_validate(LlmExecutionPolicy.read_bundle(db, lock=lock), from_attributes=True)

    def save(self, db: Session, policy: ExecutionPolicy) -> ExecutionPolicy:
        from aichiver.db.models import LlmExecutionPolicy

        LlmExecutionPolicy.write_bundle(db, policy)
        return policy


__all__ = [
    "DEFAULT_DISCOVERY_SKIP_OUTPUT",
    "DEFAULT_PAGE_LABEL_SKIP_OUTPUT",
    "GENERATION_SCENES",
    "SCENE_META",
    "SCOPE_LABELS",
    "STATELESS_LABEL_SCENES",
    "ExecutionPolicy",
    "ExecutionPolicyRepository",
    "Scene",
    "default_execution_policy",
]
