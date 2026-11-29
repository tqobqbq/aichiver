"""Database-backed, inputs for workflow generation."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, AuthoringWorkflow, SiteAiPackage
from aichiver.authoring.state import JobSnapshot, OP_CREATE, OP_REPAIR


SessionScope = Callable[[], AbstractContextManager[Session]]
_MAX_RECENT_REPAIRS = 5


def _recent_runtime_repairs(
    db: Session, package_id: int, *, before_job_id: int, limit: int = _MAX_RECENT_REPAIRS,
) -> list[dict[str, object]]:
    if not isinstance(db, Session):
        return []
    rows = db.scalars(
        select(AuthoringWorkflow)
        .where(
            AuthoringWorkflow.target_package_id == package_id,
            AuthoringWorkflow.operation == OP_REPAIR,
            AuthoringWorkflow.runtime_error.is_not(None),
            AuthoringWorkflow.id < before_job_id,
        )
        .order_by(AuthoringWorkflow.id.desc())
        .limit(limit)
    ).all()
    history: list[dict[str, object]] = []
    for row in rows:
        try:
            err = json.loads(row.runtime_error) if row.runtime_error else {}
        except ValueError:
            err = {}
        entry: dict[str, object] = {
            "workflow_id": row.id,
            "state": row.state.value if hasattr(row.state, "value") else str(row.state),
            "entry": err.get("entry"),
            "function": err.get("function"),
            "url": err.get("url"),
            "type": err.get("type"),
            "message": str(err.get("message") or "")[:240],
        }
        if row.resolution:
            entry["resolution"] = row.resolution[:160]
        history.append(entry)
    return history


def load_task_context(
    sessions: SessionScope,
    subject_term: str,
    job: JobSnapshot,
    *,
    subject_aliases: Sequence[str] = (),
    discovery_reason: str | None = None,
) -> dict[str, object]:
    """The host's task facts, shared by generation and independent review."""
    recent_repairs: list[dict[str, object]] = []
    with sessions() as db:
        apex = db.get(ApexDomain, job.apex_domain_id) if job.apex_domain_id is not None else None
        package = db.get(SiteAiPackage, job.target_package_id) if job.target_package_id is not None else None
        if job.operation == OP_REPAIR and job.runtime_error is not None and job.target_package_id not in (None, 0):
            recent_repairs = _recent_runtime_repairs(db, job.target_package_id, before_job_id=job.job_id)
        context: dict[str, object] = {
            "apex_domain_id": None if apex is None else apex.id,
            "apex_domain": "" if apex is None else apex.apex_hostname,
            "subject_term": subject_term,
            "target_package_id": job.target_package_id,
            "current_commit_oid": None if package is None else package.current_commit_oid,
            "candidate_commit_oid": job.candidate_commit_oid,
            "operation": "create" if job.operation == OP_CREATE else "repair" if job.operation == OP_REPAIR else "reuse",
        }
        if subject_aliases:
            context["subject_aliases"] = list(subject_aliases)
    for name, value in (
        ("review_instruction", job.review_instruction),
        ("runtime_error", None if job.runtime_error is None else json.loads(job.runtime_error)),
        ("recent_runtime_repairs", recent_repairs or None),
        ("discovery_reason", discovery_reason),
        # The durable resolution retains Discovery's evidence across a restart
        # between selecting the target and the first generation turn.
        ("previous_resolution", job.resolution if discovery_reason is None else None),
    ):
        if value is not None:
            context[name] = value
    return context


__all__ = ["SessionScope", "load_task_context"]
