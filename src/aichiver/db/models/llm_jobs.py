"""One immutable-terminal LLM execution."""

from __future__ import annotations

from sqlalchemy import Index, text
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import LlmJobPhase, LlmJobState
from aichiver.db.models.base import Base, SignedInt16Enum, SignedInt32, surrogate_id


class LlmJob(Base):
    __tablename__ = "llm_jobs"
    __table_args__ = (
        Index("ix_llm_jobs_workflow_id_id", "workflow_id", "id"),
        Index("ix_llm_jobs_queued_id", "id", postgresql_where=text("state = 0"),
              sqlite_where=text("state = 0")),
        Index("uq_llm_jobs_workflow_active", "workflow_id", unique=True,
              postgresql_where=text("state IN (0, 1)"), sqlite_where=text("state IN (0, 1)")),
    )

    id: Mapped[int] = surrogate_id(SignedInt32)
    workflow_id: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    phase: Mapped[LlmJobPhase] = mapped_column(SignedInt16Enum(LlmJobPhase), nullable=False)
    state: Mapped[LlmJobState] = mapped_column(SignedInt16Enum(LlmJobState), nullable=False)
