"""Durable LLM jobs and the candidate query for authoring dispatch."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session, aliased

from aichiver.authoring.state import WorkflowConflict
from aichiver.db.enums import LlmJobPhase, LlmJobState, LlmOperation, LlmState, TERMINAL_LLM_JOB_STATES
from aichiver.db.models import AuthoringWorkflow, LlmJob


@dataclass(frozen=True, slots=True)
class QueuedJob:
    job_id: int
    workflow_id: int
    phase: LlmJobPhase
    priority: int
    target_package_id: int | None = None
    is_auto_repair: bool = False


_PRIOR_WORKFLOW = aliased(AuthoringWorkflow)
_PRIOR_AUTO_REPAIRS = (
    select(func.count(_PRIOR_WORKFLOW.id))
    .where(
        _PRIOR_WORKFLOW.target_package_id == AuthoringWorkflow.target_package_id,
        _PRIOR_WORKFLOW.operation == LlmOperation.REPAIR,
        _PRIOR_WORKFLOW.runtime_error.is_not(None),
        _PRIOR_WORKFLOW.state == LlmState.SUCCEEDED,
        _PRIOR_WORKFLOW.id < AuthoringWorkflow.id,
    )
    .correlate(AuthoringWorkflow)
    .scalar_subquery()
)
_IS_AUTO_REPAIR = (
    (AuthoringWorkflow.operation == LlmOperation.REPAIR)
    & AuthoringWorkflow.runtime_error.is_not(None)
    & AuthoringWorkflow.target_package_id.is_not(None)
    & (AuthoringWorkflow.target_package_id != 0)
)
_PRIORITY = case(
    (AuthoringWorkflow.runtime_error.is_not(None) & (AuthoringWorkflow.target_package_id == 0), 0),
    (AuthoringWorkflow.runtime_error.is_not(None) & (_PRIOR_AUTO_REPAIRS < 2), 1),
    (
        AuthoringWorkflow.candidate_commit_oid.is_not(None)
        | ((AuthoringWorkflow.operation == LlmOperation.REPAIR) & AuthoringWorkflow.runtime_error.is_(None)),
        2,
    ),
    (AuthoringWorkflow.runtime_error.is_not(None), 4),
    (AuthoringWorkflow.operation != LlmOperation.SELECT, 3),
    else_=5,
)
_QUEUED = select(
    LlmJob.id, LlmJob.workflow_id, LlmJob.phase, _PRIORITY,
    AuthoringWorkflow.target_package_id, _IS_AUTO_REPAIR,
).join(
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
        job = LlmJob(workflow_id=workflow.id, phase=phase, state=LlmJobState.QUEUED)
        self.db.add(job)
        self.db.flush()
        workflow.llm_job_id = job.id
        self.db.flush()
        return job.id

    def queued_tail(self) -> int | None:
        return self.db.scalar(select(func.max(LlmJob.id)).where(LlmJob.state == LlmJobState.QUEUED))

    def page(self, after: int, tail: int, limit: int) -> tuple[QueuedJob, ...]:
        return tuple(_queued_job(row) for row in self.db.execute(
            _QUEUED.where(LlmJob.id > after, LlmJob.id <= tail).order_by(LlmJob.id).limit(limit),
        ))

    def queued(self, identities: set[int]) -> tuple[QueuedJob, ...]:
        if not identities:
            return ()
        return tuple(_queued_job(row) for row in self.db.execute(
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
        row = self.db.get(LlmJob, identity, with_for_update=True, populate_existing=True)
        if row is None:
            raise WorkflowConflict("LLM job does not exist")
        if row.state in TERMINAL_LLM_JOB_STATES:
            if row.state != state:
                raise WorkflowConflict("a finished LLM job cannot change state")
            return
        row.state = state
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


def _queued_job(row) -> QueuedJob:
    return QueuedJob(row[0], row[1], row[2], row[3], row[4], bool(row[5]))
