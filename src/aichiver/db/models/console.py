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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import (
    HumanJudgment,
    HumanSubjectKind,
    LlmOperation,
    LlmState,
)
from aichiver.db.models.base import (
    Base,
    PROJECT_SECOND_NOW_SQL,
    ProjectSecond,
    SignedInt16Enum,
    SignedInt32,
    SignedInt64,
)


class RuntimeSetting(Base):
    """DB overlay for whitelisted runtime parameters.

    The whitelist and value validation live in the application layer; only
    already-validated JSON values are stored. Sensitive settings (connection
    strings, secrets) must never be written here.
    """

    __tablename__ = "runtime_settings"
    __table_args__ = (
        CheckConstraint(
            "created_at >= 0",
            name="ck_runtime_settings_created_at_project_second",
        ),
        CheckConstraint(
            "updated_at >= 0",
            name="ck_runtime_settings_updated_at_project_second",
        ),
    )

    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        onupdate=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(120), nullable=True)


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
            "created_at >= 0",
            name="ck_llm_jobs_created_at_project_second",
        ),
        CheckConstraint(
            "updated_at >= 0",
            name="ck_llm_jobs_updated_at_project_second",
        ),
        CheckConstraint(
            "((state = ANY (ARRAY[3, 4])) = "
            "(activation_expected_current_package_id IS NOT NULL))",
            name="ck_llm_jobs_activation_journal_shape",
        ),
    )

    claim_expires_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond(deadline=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        onupdate=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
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
    candidate_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_owner: Mapped[str | None] = mapped_column(String(120), nullable=True)
    activation_expected_current_package_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        nullable=True,
    )


class HumanLabel(Base):
    """Append-only human judgment over one of the supported subject tables."""

    __tablename__ = "human_labels"
    __table_args__ = (
        CheckConstraint(
            "created_at >= 0",
            name="ck_human_labels_created_at_project_second",
        ),
    )
    subject_id: Mapped[int] = mapped_column(SignedInt64, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    subject_kind: Mapped[HumanSubjectKind] = mapped_column(
        SignedInt16Enum(HumanSubjectKind),
        nullable=False,
    )
    judgment: Mapped[HumanJudgment] = mapped_column(
        SignedInt16Enum(HumanJudgment),
        nullable=False,
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


Index(
    "ix_human_labels_subject_judgment_history",
    HumanLabel.subject_kind,
    HumanLabel.judgment,
    HumanLabel.subject_id,
    HumanLabel.id.desc(),
)
