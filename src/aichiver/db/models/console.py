"""Operator-console persistence models kept off crawl and replay hot paths."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import LlmOperation, LlmState
from aichiver.db.models.base import (
    Base,
    ProjectSecond,
    SignedInt16Enum,
    SignedInt32,
    surrogate_id,
)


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

    claim_expires_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond(deadline=True),
        nullable=True,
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
    candidate_commit_oid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_owner: Mapped[str | None] = mapped_column(String(120), nullable=True)
    activation_expected_current_package_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        nullable=True,
    )
    activation_expected_current_commit_oid: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
