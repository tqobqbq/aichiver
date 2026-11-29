"""Strict terminal envelopes for Discovery and Authoring/Repair.

Every field is required (nullable or empty when unused) so the generated JSON
schema also satisfies strict structured-output providers.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Reason = Field(min_length=1, pattern=r"\S")


class ControlEnvelope(BaseModel):
    """The complete Authoring/Repair terminal result."""

    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["submit", "refuse"] = Field(
        title="提交动作",
        json_schema_extra={
            "x-enum-labels": {
                "submit": "提交候选验证 (submit)",
                "refuse": "拒绝生成 (refuse)",
            }
        },
    )
    reason: str = Field(min_length=1, pattern=r"\S", title="说明")
    bind_apexes: list[str] = Field(title="附加绑定主域")

    @model_validator(mode="after")
    def bindings_belong_to_a_submission(self) -> ControlEnvelope:
        if self.bind_apexes and self.action != "submit":
            raise ValueError("only submit can bind additional apexes")
        return self


class RuntimeRepairEnvelope(ControlEnvelope):
    action: Literal["submit", "refuse", "resume"] = Field(
        title="诊断结论",
        json_schema_extra={
            "x-enum-labels": {
                "submit": "提交修复候选 (submit)",
                "resume": "保持现版恢复运行 (resume)",
                "refuse": "拒绝修复 (refuse)",
            }
        },
    )


class ConversationEnvelope(ControlEnvelope):
    """A human turn may finish with an explanation without submitting changes."""

    action: Literal["submit", "refuse", "answer"] = Field(
        title="对话回复动作",
        json_schema_extra={
            "x-enum-labels": {
                "submit": "提交改动候选 (submit)",
                "answer": "仅文字答复 (answer)",
                "refuse": "拒绝执行 (refuse)",
            }
        },
    )


class DiscoveryEnvelope(BaseModel):
    """The complete Discovery terminal result."""

    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["create", "reuse", "wait", "skip", "blacklist"] = Field(
        title="选包动作",
        json_schema_extra={
            "x-enum-labels": {
                "create": "新建站点包 (create)",
                "reuse": "复用已有包 (reuse)",
                "wait": "等待关联任务 (wait)",
                "skip": "跳过此站点 (skip)",
                "blacklist": "加入黑名单 (blacklist)",
            }
        },
    )
    package_id: int | None = Field(title="复用包 ID（仅 reuse 填写）")
    apex_id: int | None = Field(title="等待主域 ID（仅 wait 填写）")
    reason: str = Field(min_length=1, pattern=r"\S", title="原因说明")

    @model_validator(mode="after")
    def target_matches_action(self) -> DiscoveryEnvelope:
        if (self.package_id is not None) != (self.action == "reuse"):
            raise ValueError("package_id is required for reuse and null otherwise")
        if (self.apex_id is not None) != (self.action == "wait"):
            raise ValueError("apex_id is required for wait and null otherwise")
        return self


class ReviewEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["accept", "modify", "reject"] = Field(
        title="审核结论",
        json_schema_extra={
            "x-enum-labels": {
                "accept": "接受并发布 (accept)",
                "modify": "要求修改 (modify)",
                "reject": "拒绝候选 (reject)",
            }
        },
    )
    reason: str = Field(min_length=1, pattern=r"\S", title="说明")


__all__ = [
    "ControlEnvelope",
    "ConversationEnvelope",
    "DiscoveryEnvelope",
    "ReviewEnvelope",
    "RuntimeRepairEnvelope",
]
