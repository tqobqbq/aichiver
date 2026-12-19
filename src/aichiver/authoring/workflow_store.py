"""Persist migagent checkpoints on their authoring workflow rows."""

from __future__ import annotations

from migagent.sqlalchemy import RowTasks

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


AUTHORING_WORKFLOW = "aichiver.authoring"
TASKS = RowTasks(
    key=AuthoringWorkflow.id, checkpoint=AuthoringWorkflow.workflow_checkpoint,
    to_key=_job_id, to_id=flow_id_for_job,
)
