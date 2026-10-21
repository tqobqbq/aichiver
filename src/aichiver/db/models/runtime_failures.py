"""Unhandled package failures retained independently of diagnosis batches."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.models.base import (
    Base, ProjectSecond, PROJECT_SECOND_NOW_SQL, SignedInt32, SignedInt64, surrogate_id,
)


class RuntimeFailureEvent(Base):
    __tablename__ = "runtime_failure_events"
    __table_args__ = (
        Index(
            "ix_runtime_failure_events_pending", "package_id", "occurred_at", "id",
            postgresql_where=text("diagnosis_job_id IS NULL AND superseded_at IS NULL"),
        ),
        Index("ix_runtime_failure_events_diagnosis_job_id", "diagnosis_job_id"),
    )

    occurred_at: Mapped[datetime] = mapped_column(
        ProjectSecond, server_default=text(PROJECT_SECOND_NOW_SQL), nullable=False,
    )
    id: Mapped[int] = surrogate_id(SignedInt64)
    package_id: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    revision: Mapped[str] = mapped_column(String(64), nullable=False)
    apex_domain_id: Mapped[int | None] = mapped_column(SignedInt32, nullable=True)
    context: Mapped[dict] = mapped_column(JSONB, nullable=False)
    diagnosis_job_id: Mapped[int | None] = mapped_column(SignedInt32, nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(ProjectSecond, nullable=True)
