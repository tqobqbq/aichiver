"""Operator-console persistence models kept off crawl and replay hot paths."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import LlmOperation, LlmState
from aichiver.db.models.base import (
    Base,
    ProjectSecond,
    SignedInt16Enum,
    SignedInt32,
)


class LlmJob(Base):
    """The bounded coordination state of one unfinished package workflow."""

    __tablename__ = "llm_jobs"
    __table_args__ = (
        Index(
            "ix_llm_jobs_target_package_id",
            "target_package_id",
            postgresql_where=text("target_package_id IS NOT NULL"),
        ),
        CheckConstraint(
            "claim_expires_at >= 0",
            name="ck_llm_jobs_claim_expires_project_second",
        ),
        CheckConstraint(
            "(state = 0 OR "
            "((state = ANY (ARRAY[1, 2, 3, 4, 8])) = "
            "(candidate_commit_oid IS NOT NULL))) AND "
            "(candidate_commit_oid IS NULL OR candidate_commit_oid <> '')",
            name="ck_llm_jobs_candidate_commit_shape",
        ),
        CheckConstraint(
            "((state = ANY (ARRAY[3, 4])) = "
            "(activation_expected_current_package_id IS NOT NULL)) AND "
            "((state = ANY (ARRAY[3, 4])) OR "
            "activation_expected_current_commit_oid IS NULL) AND "
            "((NOT (state = ANY (ARRAY[3, 4]))) OR "
            "((operation = 1 AND "
            "activation_expected_current_commit_oid IS NULL) OR "
            "(operation = ANY (ARRAY[2, 3, 4]) AND "
            "activation_expected_current_commit_oid IS NOT NULL))) AND "
            "(activation_expected_current_commit_oid IS NULL OR "
            "activation_expected_current_commit_oid <> '')",
            name="ck_llm_jobs_activation_journal_shape",
        ),
    )

    claim_expires_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond(deadline=True),
        nullable=True,
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    apex_domain_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        ForeignKey("apex_domains.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    target_package_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        ForeignKey("site_ai_packages.id", ondelete="RESTRICT"),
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
