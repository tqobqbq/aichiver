"""Operator-console persistence models kept off crawl and replay hot paths."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, CheckConstraint, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import LlmOperation, LlmState, TERMINAL_LLM_STATES
from aichiver.db.models.base import (
    Base,
    SignedInt16Enum,
    SignedInt32,
    SignedInt16,
    ProjectSecond,
    surrogate_id,
)


class LlmExecutionPolicy(Base):
    __tablename__ = "llm_execution_policy"

    id: Mapped[int] = mapped_column(SignedInt16, primary_key=True, autoincrement=False)
    document: Mapped[dict] = mapped_column(JSONB, nullable=False)


class LlmConversation(Base):
    """A durable work conversation, independent of its execution jobs."""

    __tablename__ = "llm_conversations"

    id: Mapped[int] = surrogate_id(SignedInt32)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(ProjectSecond(), default=lambda: datetime.now(UTC))


class LlmConversationMessage(Base):
    """User instructions recorded in the same transaction as their execution."""

    __tablename__ = "llm_conversation_messages"
    __table_args__ = (Index("ix_llm_conversation_messages_conversation_id_id", "conversation_id", "id"),)

    id: Mapped[int] = surrogate_id(SignedInt32)
    conversation_id: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    job_id: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(ProjectSecond(), default=lambda: datetime.now(UTC))


_unfinished = ','.join(str(state.code) for state in LlmState if state not in TERMINAL_LLM_STATES)
_apex_writer = text(f"state IN ({_unfinished}) AND operation != {LlmOperation.REPAIR.code}")
_package_writer = text(f"state IN ({_unfinished}) AND target_package_id IS NOT NULL")


class AuthoringWorkflow(Base):
    """Package ownership, candidates and review across several LLM jobs."""

    __tablename__ = "authoring_workflows"
    __table_args__ = (
        Index("ix_authoring_workflows_conversation_id_id", "conversation_id", "id"),
        Index(
            "ix_authoring_workflows_target_package_id",
            "target_package_id",
            postgresql_where=text("target_package_id IS NOT NULL"),
        ),
        Index("uq_authoring_workflows_apex_workflow", "apex_domain_id", unique=True,
              postgresql_where=_apex_writer, sqlite_where=_apex_writer),
        Index("uq_authoring_workflows_package_writer", "target_package_id", unique=True,
              postgresql_where=_package_writer, sqlite_where=_package_writer),
        CheckConstraint(
            f"(operation = {LlmOperation.SELECT.code} AND target_package_id IS NULL) OR "
            f"(operation != {LlmOperation.SELECT.code} AND target_package_id IS NOT NULL)",
            name="ck_authoring_workflows_target_scope",
        ),
        CheckConstraint(f"operation = {LlmOperation.REPAIR.code} OR apex_domain_id IS NOT NULL",
                        name="ck_authoring_workflows_apex_scope"),
        CheckConstraint(
            f"(state = {LlmState.WAITING_DEPENDENCY.code} AND operation = {LlmOperation.SELECT.code} "
            "AND wait_for_apex_id IS NOT NULL AND wait_for_apex_id != apex_domain_id) OR "
            f"(state != {LlmState.WAITING_DEPENDENCY.code} AND wait_for_apex_id IS NULL)",
            name="ck_authoring_workflows_discovery_dependency",
        ),
    )

    id: Mapped[int] = surrogate_id(SignedInt32)
    conversation_id: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    conversation_mode: Mapped[str | None] = mapped_column(String(8), nullable=True)
    llm_job_id: Mapped[int | None] = mapped_column(SignedInt32, nullable=True)
    validation_feedback: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    validation_failures: Mapped[list | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    allow_answer: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    apex_domain_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        nullable=True,
        index=True,
    )
    target_package_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        nullable=True,
    )
    wait_for_apex_id: Mapped[int | None] = mapped_column(SignedInt32, nullable=True)
    claim_epoch: Mapped[int] = mapped_column(
        SignedInt32,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    operation: Mapped[LlmOperation] = mapped_column(
        SignedInt16Enum(LlmOperation),
        nullable=False,
    )
    state: Mapped[LlmState] = mapped_column(
        SignedInt16Enum(LlmState),
        nullable=False,
    )
    review_instruction: Mapped[str | None] = mapped_column(Text, nullable=True)
    runtime_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation_scene: Mapped[str] = mapped_column(String(32), default="initial_generation", server_default="initial_generation")
    review_scene: Mapped[str | None] = mapped_column(String(32), nullable=True)
    review_rounds: Mapped[int] = mapped_column(SignedInt32, default=0, server_default=text("0"))
    manual_review_required: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    candidate_commit_oid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    base_commit_oid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Additional apexes the candidate routes to its package, as planned when it was submitted.
    apex_bindings: Mapped[list[dict] | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    activation_expected_current_package_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        nullable=True,
    )
    activation_expected_current_commit_oid: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
