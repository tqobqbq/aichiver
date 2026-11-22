"""Durable LLM jobs with serialized registration and a completed-prefix cursor."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import case, select, update
from sqlalchemy.orm import Session

from aichiver.authoring.state import WorkflowConflict
from aichiver.db.enums import LlmJobPhase, LlmJobState, LlmOperation, TERMINAL_LLM_JOB_STATES
from aichiver.db.models import AuthoringWorkflow, LlmJob, LlmSchedulerState


@dataclass(frozen=True, slots=True)
class QueuedJob:
    job_id: int
    workflow_id: int
    phase: LlmJobPhase
    priority: int


_PRIORITY = case(
    (AuthoringWorkflow.runtime_error.is_not(None) & (AuthoringWorkflow.target_package_id == 0), 0),
    (AuthoringWorkflow.runtime_error.is_not(None), 1),
    (AuthoringWorkflow.candidate_commit_oid.is_not(None) | (AuthoringWorkflow.operation == LlmOperation.REPAIR), 2),
    (AuthoringWorkflow.operation == LlmOperation.SELECT, 3),
    else_=4,
)
_QUEUED = select(LlmJob.id, LlmJob.workflow_id, LlmJob.phase, _PRIORITY).join(
    AuthoringWorkflow, AuthoringWorkflow.id == LlmJob.workflow_id,
).where(LlmJob.state == LlmJobState.QUEUED)


class LlmJobRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, workflow: AuthoringWorkflow, phase: LlmJobPhase) -> int:
        if workflow.llm_job_id is not None:
            previous = self.db.get(LlmJob, workflow.llm_job_id)
            if previous is not None and previous.state not in TERMINAL_LLM_JOB_STATES:
                if previous.phase != phase:
                    raise WorkflowConflict("an unfinished LLM job owns another phase")
                return previous.id
        identity = self.db.scalar(update(LlmSchedulerState).where(LlmSchedulerState.id == 1).values(
            registered_tail=LlmSchedulerState.registered_tail + 1,
        ).returning(LlmSchedulerState.registered_tail))
        if identity is None:
            raise RuntimeError("LLM scheduler state is not initialized")
        self.db.add(LlmJob(id=identity, workflow_id=workflow.id, phase=phase, state=LlmJobState.QUEUED))
        workflow.llm_job_id = identity
        self.db.flush()
        return identity

    def watermarks(self) -> tuple[int, int]:
        return tuple(self.db.execute(select(
            LlmSchedulerState.completed_cursor, LlmSchedulerState.registered_tail,
        ).where(LlmSchedulerState.id == 1)).one())

    def page(self, after: int, tail: int, limit: int) -> tuple[QueuedJob, ...]:
        return tuple(QueuedJob(*row) for row in self.db.execute(
            _QUEUED.where(LlmJob.id > after, LlmJob.id <= tail).order_by(LlmJob.id).limit(limit),
        ))

    def queued(self, identities: set[int]) -> tuple[QueuedJob, ...]:
        if not identities:
            return ()
        return tuple(QueuedJob(*row) for row in self.db.execute(
            _QUEUED.where(LlmJob.id.in_(identities)).order_by(LlmJob.id),
        ))

    def start(self, identity: int) -> None:
        row = self.db.get(LlmJob, identity, with_for_update=True)
        if row is None or row.state != LlmJobState.QUEUED:
            raise WorkflowConflict("LLM job is no longer queued")
        row.state = LlmJobState.RUNNING
        self.db.flush()

    def finish(self, identity: int, state: LlmJobState) -> None:
        if state not in TERMINAL_LLM_JOB_STATES:
            raise ValueError("LLM jobs finish in a terminal state")
        # Serialize terminal writes before reading the prefix. Registering a job
        # locks this same row until its transaction commits or rolls back.
        cursor = self.db.scalar(select(LlmSchedulerState).where(
            LlmSchedulerState.id == 1,
        ).with_for_update().execution_options(populate_existing=True))
        row = self.db.get(LlmJob, identity, with_for_update=True)
        if row is None:
            raise WorkflowConflict("LLM job does not exist")
        if row.state in TERMINAL_LLM_JOB_STATES:
            if row.state != state:
                raise WorkflowConflict("a finished LLM job cannot change state")
            return
        row.state = state
        self.db.flush()
        if identity == cursor.completed_cursor + 1:
            first = self.db.scalar(select(LlmJob.id).where(
                LlmJob.id > cursor.completed_cursor,
                LlmJob.state.in_((LlmJobState.QUEUED, LlmJobState.RUNNING)),
            ).order_by(LlmJob.id).limit(1))
            cursor.completed_cursor = cursor.registered_tail if first is None else first - 1
            self.db.flush()

    def release(self, workflow_id: int) -> None:
        row = self.db.scalar(select(LlmJob).where(
            LlmJob.workflow_id == workflow_id, LlmJob.state == LlmJobState.RUNNING,
        ).with_for_update())
        if row is not None:
            row.state = LlmJobState.QUEUED
            self.db.flush()

    def recover(self, active: set[int] = frozenset()) -> None:
        # Called only after obtaining leadership and reaping old CLI processes.
        self.db.execute(update(LlmJob).where(
            LlmJob.state == LlmJobState.RUNNING, LlmJob.workflow_id.not_in(active),
        ).values(
            state=LlmJobState.QUEUED,
        ))
