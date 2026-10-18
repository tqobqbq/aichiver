"""Operator-console persistence models kept off crawl and replay hot paths."""

from __future__ import annotations

from sqlalchemy import Boolean, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import LlmOperation, LlmState
from aichiver.db.models.base import (
    Base,
    SignedInt16Enum,
    SignedInt32,
    SignedInt16,
    surrogate_id,
)


class LlmExecutionPolicy(Base):
    __tablename__ = "llm_execution_policy"

    id: Mapped[int] = mapped_column(SignedInt16, primary_key=True, autoincrement=False)
    document: Mapped[dict] = mapped_column(JSONB, nullable=False)


class LlmJob(Base):
    """The coordination state and final result of one package authoring job."""

    __tablename__ = "llm_jobs"
    __table_args__ = (
        Index(
            "ix_llm_jobs_target_package_id",
            "target_package_id",
            postgresql_where=text("target_package_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = surrogate_id(SignedInt32)
    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32,
        nullable=False,
        index=True,
    )
    target_package_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        nullable=True,
    )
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
    activation_expected_current_package_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        nullable=True,
    )
    activation_expected_current_commit_oid: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
