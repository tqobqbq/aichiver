"""One immutable-terminal LLM execution and its transactional ID watermarks."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Index, text
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import LlmJobPhase, LlmJobState
from aichiver.db.models.base import Base, SignedInt16, SignedInt16Enum, SignedInt32, SignedInt64


class LlmJob(Base):
    __tablename__ = "llm_jobs"
    __table_args__ = (
        Index("ix_llm_jobs_workflow_id_id", "workflow_id", "id"),
        Index("ix_llm_jobs_unfinished_id", "id", postgresql_where=text("state IN (0, 1)"),
              sqlite_where=text("state IN (0, 1)")),
        Index("uq_llm_jobs_workflow_active", "workflow_id", unique=True,
              postgresql_where=text("state IN (0, 1)"), sqlite_where=text("state IN (0, 1)")),
    )

    # Allocated by updating LlmSchedulerState in the INSERT transaction. A
    # rollback returns the number; a smaller ID can never commit afterwards.
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True, autoincrement=False)
    workflow_id: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    phase: Mapped[LlmJobPhase] = mapped_column(SignedInt16Enum(LlmJobPhase), nullable=False)
    state: Mapped[LlmJobState] = mapped_column(SignedInt16Enum(LlmJobState), nullable=False)


class LlmSchedulerState(Base):
    __tablename__ = "llm_scheduler_state"
    __table_args__ = (
        CheckConstraint("completed_cursor <= registered_tail", name="ck_llm_scheduler_watermarks"),
    )

    id: Mapped[int] = mapped_column(SignedInt16, primary_key=True, autoincrement=False)
    registered_tail: Mapped[int] = mapped_column(SignedInt64, nullable=False, default=-1, server_default=text("-1"))
    completed_cursor: Mapped[int] = mapped_column(SignedInt64, nullable=False, default=-1, server_default=text("-1"))
