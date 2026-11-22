"""Persisted CLI profiles and the live policy for each LLM invocation."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from migagent import Configuration, Profile, ScenePolicy as AgentScenePolicy
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.authoring.llm import LLMConfig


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


GENERATION_SCENES = frozenset(Scene) - {
    Scene.DISCOVERY,
    Scene.MANUAL_LABELS,
    Scene.AUTO_LABELS,
    Scene.REVIEW,
}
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
    Scene.REVIEW: "LLM 审核",
}


class PolicyModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


Effort = Literal["low", "medium", "high", "xhigh", "max", "ultra"]


class CLICommand(PolicyModel):
    adapter: Literal["codex", "claude"]
    command: str = Field(min_length=1)
    model: str = Field(min_length=1)
    effort: Effort
    extra_args: list[str] = Field(default_factory=list)

    @field_validator("command", "model")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("value must be nonblank and contain no NUL")
        return value.strip()

    @field_validator("extra_args")
    @classmethod
    def preserve_protocol(cls, values: list[str]) -> list[str]:
        reserved = {
            "--json",
            "--output-schema",
            "--output-last-message",
            "-o",
            "--model",
            "-m",
            "--config",
            "-c",
            "--resume",
            "-r",
            "--print",
            "-p",
            "--verbose",
            "--output-format",
            "--json-schema",
            "--settings",
            "--safe-mode",
            "--effort",
            "--skip-git-repo-check",
        }
        if any(
            "\x00" in value or value.split("=", 1)[0] in reserved for value in values
        ):
            raise ValueError("extra arguments cannot override managed CLI options")
        return values

    def llm_config(self) -> LLMConfig:
        return LLMConfig(
            self.adapter, self.model, self.effort, self.command, tuple(self.extra_args)
        )


class CLIProfile(CLICommand):
    id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=120)
    timeout_seconds: float = Field(gt=0, allow_inf_nan=False)

    @field_validator("id", "name")
    @classmethod
    def nonblank_identity(cls, value: str) -> str:
        return cls.nonblank(value)


class ScenePolicy(AgentScenePolicy):
    review_mode: Literal["manual", "llm", "none"] = "manual"
    max_revision_rounds: int = Field(default=3, ge=0, strict=True)
    on_limit: Literal["manual", "stop"] = "manual"


class ConcurrencyPolicy(PolicyModel):
    authoring: int = Field(default=5, ge=1, strict=True)
    labeling: int = Field(default=5, ge=1, strict=True)


class ExecutionPolicy(PolicyModel):
    profiles: list[CLIProfile] = Field(min_length=1)
    scenes: dict[Scene, ScenePolicy]
    concurrency: ConcurrencyPolicy = Field(default_factory=ConcurrencyPolicy)

    def agent_configuration(self) -> Configuration:
        """Project the saved settings into the shared runner's policy contract."""
        return Configuration(
            profiles=[Profile.model_validate(profile.model_dump()) for profile in self.profiles],
            scenes={
                scene.value: AgentScenePolicy.model_validate(rule.model_dump(include=set(AgentScenePolicy.model_fields)))
                for scene, rule in self.scenes.items()
            },
        )

    @model_validator(mode="after")
    def check_references(self) -> ExecutionPolicy:
        self.agent_configuration()
        if set(self.scenes) != set(Scene):
            raise ValueError("every LLM scene must have a policy")
        for scene, policy in self.scenes.items():
            if scene not in GENERATION_SCENES and policy.review_mode != "manual":
                raise ValueError(f"{scene.value}: review mode is not applicable")
            if scene not in GENERATION_SCENES and policy.session_mode != "new":
                raise ValueError(
                    f"{scene.value}: this scene starts an independent session"
                )
        return self


def default_profile(adapter: str = "codex") -> CLIProfile:
    return CLIProfile(
        id="default",
        name="默认配置",
        adapter=adapter,
        command="codex" if adapter == "codex" else "claude1",
        model="gpt-6.1-sol" if adapter == "codex" else "sonnet",
        effort="max",
        timeout_seconds=5400,
    )


def default_execution_policy(
    config: LLMConfig | None = None, timeout: float = 5400
) -> ExecutionPolicy:
    profile = default_profile(config.adapter if config is not None else "codex")
    if config is not None:
        profile = CLIProfile.model_validate(profile.model_dump() | {
            "command": config.executable,
            "model": config.model,
            "effort": config.effort,
            "extra_args": list(config.extra_args),
            "timeout_seconds": timeout,
        })
    return ExecutionPolicy(
        profiles=[profile],
        scenes={
            scene: ScenePolicy(
                profiles=[profile.id],
                session_mode=("resume" if scene == Scene.VALIDATION_REPAIR else "new"),
            )
            for scene in Scene
        },
    )


class ExecutionPolicyRepository:
    def read(self, db: Session) -> ExecutionPolicy:
        from aichiver.db.models import LlmExecutionPolicy

        row = db.get(LlmExecutionPolicy, 1, populate_existing=True)
        if row is None:
            raise RuntimeError(
                "LLM execution policy has not been initialized; rebuild the database"
            )
        return ExecutionPolicy.model_validate(row.document)

    def save(self, db: Session, policy: ExecutionPolicy) -> ExecutionPolicy:
        from aichiver.db.models import LlmExecutionPolicy

        row = db.scalar(
            select(LlmExecutionPolicy)
            .where(LlmExecutionPolicy.id == 1)
            .with_for_update()
        )
        if row is None:
            raise RuntimeError(
                "LLM execution policy has not been initialized; rebuild the database"
            )
        row.document = policy.model_dump(mode="json")
        db.flush()
        return policy
