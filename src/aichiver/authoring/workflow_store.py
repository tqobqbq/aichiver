"""Persist migagent checkpoints on their authoring workflow rows."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from migagent import WorkflowRun, utc_now
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from aichiver.authoring.job_models import SessionScope
from aichiver.db.models import AuthoringWorkflow


def flow_id_for_job(job_id: int) -> str:
    return f"job-{job_id}"


def _job_id(flow_id: str) -> int:
    try:
        job_id = int(flow_id.removeprefix("job-"))
    except ValueError:
        raise KeyError(flow_id) from None
    if flow_id != flow_id_for_job(job_id):
        raise KeyError(flow_id)
    return job_id


class PostgresWorkflowStore:
    """The nullable checkpoint belongs to exactly one already-created business workflow."""

    def __init__(self, session_scope: SessionScope) -> None:
        self._sessions = session_scope
        self._transaction = ContextVar[Session | None]("workflow_transaction", default=None)

    @contextmanager
    def in_transaction(self, db: Session) -> Iterator[None]:
        token = self._transaction.set(db)
        try:
            yield
        finally:
            self._transaction.reset(token)

    @contextmanager
    def _session(self, *, write: bool = False) -> Iterator[Session]:
        bound = self._transaction.get()
        if bound is not None:
            yield bound
            return
        with self._sessions() as db:
            yield db
            if write:
                db.commit()

    def create(self, run: WorkflowRun) -> WorkflowRun:
        return self._write(run, create=True)

    def save(self, run: WorkflowRun) -> WorkflowRun:
        return self._write(run, create=False)

    def _write(self, run: WorkflowRun, *, create: bool) -> WorkflowRun:
        checkpoint = AuthoringWorkflow.workflow_checkpoint
        stored = run.model_copy(update={"updated_at": utc_now()})
        statement = (
            update(AuthoringWorkflow)
            .where(AuthoringWorkflow.id == _job_id(run.id), checkpoint.is_(None) if create else checkpoint.is_not(None))
            .values(workflow_checkpoint=stored.model_dump(mode="json", exclude={"id"}))
            .returning(AuthoringWorkflow.id)
        )
        with self._session(write=True) as db:
            if db.scalar(statement) is None:
                if create:
                    raise ValueError(f"workflow {run.id!r} requires an existing job without a checkpoint")
                raise KeyError(run.id)
        return stored

    def get(self, flow_id: str) -> WorkflowRun:
        run = self.get_or_none(flow_id)
        if run is None:
            raise KeyError(flow_id)
        return run

    def get_or_none(self, flow_id: str) -> WorkflowRun | None:
        with self._session() as db:
            document = db.scalar(select(AuthoringWorkflow.workflow_checkpoint).where(AuthoringWorkflow.id == _job_id(flow_id)))
        return None if document is None else WorkflowRun.model_validate({**document, "id": flow_id})

    def list(
        self, *, workflow: str | None = None, state: str | None = None, limit: int = 100, offset: int = 0
    ) -> list[WorkflowRun]:
        checkpoint = AuthoringWorkflow.workflow_checkpoint
        query = select(AuthoringWorkflow.id, checkpoint).where(checkpoint.is_not(None))
        if workflow is not None:
            query = query.where(checkpoint["workflow"].as_string() == workflow)
        if state is not None:
            query = query.where(checkpoint["state"].as_string() == state)
        query = query.order_by(checkpoint["updated_at"].as_string().desc(), AuthoringWorkflow.id.desc()).limit(limit).offset(offset)
        with self._session() as db:
            return [WorkflowRun.model_validate({**doc, "id": flow_id_for_job(job_id)}) for job_id, doc in db.execute(query)]
