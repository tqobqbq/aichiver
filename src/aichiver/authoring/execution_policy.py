"""Persisted execution policy: migagent.Configuration plus host review rules."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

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
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session


class Scene(str, Enum):
    DISCOVERY = "discovery"
    INITIAL_GENERATION = "initial_generation"
    VALIDATION_REPAIR = "validation_repair"
    REVIEW_REVISION = "review_revision"
    ACTIVATION_REPAIR = "activation_repair"
    MANUAL_REPAIR = "manual_repair"
    RUNTIME_DIAGNOSIS = "runtime_diagnosis"
    MANUAL_LABELS = "manual_labels"
    AUTO_LABELS = "auto_labels"
    REVIEW = "review"

    @property
    def scope(self) -> str:
        return "labeling" if self in STATELESS_LABEL_SCENES else "authoring"


GENERATION_SCENES = frozenset(Scene) - {
    Scene.DISCOVERY,
    Scene.MANUAL_LABELS,
    Scene.AUTO_LABELS,
    Scene.REVIEW,
}
STATELESS_LABEL_SCENES = frozenset({Scene.MANUAL_LABELS, Scene.AUTO_LABELS})
SCENE_LABELS = {
    Scene.DISCOVERY: "站点选择",
    Scene.INITIAL_GENERATION: "初始生成 / 复用适配",
    Scene.VALIDATION_REPAIR: "验证失败返修",
    Scene.REVIEW_REVISION: "审核要求修改",
    Scene.ACTIVATION_REPAIR: "发布准备失败返修",
    Scene.MANUAL_REPAIR: "新建手动修复",
    Scene.RUNTIME_DIAGNOSIS: "运行异常诊断",
    Scene.MANUAL_LABELS: "手动批量页面标注",
    Scene.AUTO_LABELS: "自动抽样页面标注",
    Scene.REVIEW: "审核（人工 / LLM / 跳过）",
}
SCOPE_LABELS = {
    "authoring": "脚本任务",
    "labeling": "页面标注",
}


class PolicyModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReviewLoopPolicy(PolicyModel):
    """Revision loop bounds attached to the review call site when using automated LLM review."""

    max_revision_rounds: int = Field(
        default=3,
        ge=0,
        strict=True,
        title="最多自动返修轮数",
        description="仅自动 LLM 审核返回 modify 时生效；0 表示不自动返修。",
    )
    on_limit: Literal["human", "stop"] = Field(
        default="human",
        title="达到上限后",
        json_schema_extra={
            "x-enum-labels": {
                "human": "转人工审核",
                "stop": "停止并标记失败",
            }
        },
    )


DEFAULT_REVIEW_SKIP_OUTPUT: dict[str, Any] = {
    "action": "accept",
    "reason": "Review is skipped by policy; exact-commit validation passed.",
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

_REVIEW_LOOP_SCHEMA = ReviewLoopPolicy.model_json_schema()
SCENE_META: dict[str, dict[str, Any]] = {
    scene.value: {
        "scope_path": [scene.scope],
        "allows_http": scene in STATELESS_LABEL_SCENES,
        "allows_human": scene in {Scene.REVIEW, Scene.DISCOVERY},
        "allows_skip": scene in {Scene.REVIEW, Scene.DISCOVERY, *STATELESS_LABEL_SCENES},
        "session_mode_locked": scene not in GENERATION_SCENES,
        **(
            {"extra_schema": _REVIEW_LOOP_SCHEMA, "extra_title": "自动审核返修上限"}
            if scene == Scene.REVIEW
            else {}
        ),
    }
    for scene in Scene
}


class SceneExtras(PolicyModel):
    review: ReviewLoopPolicy = Field(default_factory=ReviewLoopPolicy)


class ExecutionPolicy(ConfigBundle):
    """Host validation and typed scene settings for the portable migagent configuration."""

    scene_extras: SceneExtras = Field(default_factory=SceneExtras)

    @property
    def review_loop(self) -> ReviewLoopPolicy:
        return self.scene_extras.review

    @property
    def authoring_concurrency(self) -> int:
        return self.configuration.concurrency.scopes["authoring"]

    @property
    def labeling_concurrency(self) -> int:
        return self.configuration.concurrency.scopes["labeling"]

    def scene_primary_adapter(self, scene: Scene) -> str:
        return self.configuration.resolve_profile(scene.value, [scene.scope]).adapter

    def review_primary_adapter(self) -> str:
        return self.scene_primary_adapter(Scene.REVIEW)

    def review_is_human(self) -> bool:
        return self.review_primary_adapter() == "human"

    def review_is_skip(self) -> bool:
        rule = self.configuration.resolve_scene(Scene.REVIEW.value, [Scene.REVIEW.scope])
        return len(rule.profiles) == 1 and self.review_primary_adapter() == "skip"

    def discovery_is_human(self) -> bool:
        return self.scene_primary_adapter(Scene.DISCOVERY) == "human"

    def discovery_is_skip(self) -> bool:
        return self.scene_primary_adapter(Scene.DISCOVERY) == "skip"

    def review_skip_output(self) -> dict[str, Any]:
        configured = self.configuration.resolve_scene(Scene.REVIEW.value, [Scene.REVIEW.scope]).skip_output
        return dict(DEFAULT_REVIEW_SKIP_OUTPUT if configured is None else configured)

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
        else Profile.model_validate(profile.model_dump() | {"id": "default", "timeout_seconds": timeout})
    )
    human = default_profile("human", id="human", name="人工处理")
    skip = default_profile("skip", id="skip", name="跳过（默认输出）")
    scenes: dict[str, ScenePolicy] = {}
    for scene in Scene:
        if scene == Scene.REVIEW:
            scenes[scene.value] = ScenePolicy(
                profiles=[human.id],
                session_mode="new",
                skip_output=dict(DEFAULT_REVIEW_SKIP_OUTPUT),
            )
        elif scene == Scene.DISCOVERY:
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
                session_mode=("resume" if scene == Scene.VALIDATION_REPAIR else "new"),
            )
    configuration = Configuration(
        profiles=[chosen, human, skip],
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
    "DEFAULT_REVIEW_SKIP_OUTPUT",
    "GENERATION_SCENES",
    "SCENE_LABELS",
    "SCENE_META",
    "SCOPE_LABELS",
    "STATELESS_LABEL_SCENES",
    "ExecutionPolicy",
    "ExecutionPolicyRepository",
    "PolicyModel",
    "ReviewLoopPolicy",
    "Scene",
    "default_execution_policy",
]
