"""Bounded evidence for the current package revision."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from datetime import datetime
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.archive.replay import capture_lookup
from aichiver.authoring.state import JobSnapshot, OP_CHANGE, OP_CREATE, OP_REPAIR, OP_REUSE, STATE_SUCCEEDED
from aichiver.capture_identity import capture_finished_at
from aichiver.db.models import ApexDomain, AuthoringWorkflow, SiteAiPackage


SessionScope = Callable[[], AbstractContextManager[Session]]
_MAX_RECENT_REPAIRS = 5


def _release_evidence(db: Session, job: JobSnapshot, commit: str) -> dict:
    """Use the workflow for this exact release, including out-of-order publications."""
    completed = AuthoringWorkflow.workflow_checkpoint["updated_at"].as_string()
    release = db.execute(select(AuthoringWorkflow.id, completed).where(
        AuthoringWorkflow.target_package_id == job.target_package_id,
        AuthoringWorkflow.candidate_commit_oid == commit,
        AuthoringWorkflow.state == STATE_SUCCEEDED,
    ).order_by(completed.desc().nulls_last()).limit(1)).first()
    if not release or not release[1]:
        return {}
    workflow_id, timestamp = release
    summary = {"workflow_id": workflow_id, "updated_at": timestamp}
    if job.operation == OP_CHANGE:
        ids = capture_lookup.domain_capture_ids(
            db, capture_kind="get", apex_domain_id=job.apex_domain_id, max_capture_id=None, limit=5,
        )
        cutoff = datetime.fromisoformat(timestamp)
        summary["later_get_sample"] = [i for i in ids if capture_finished_at(i) > cutoff]
    return summary


def _recent_runtime_repairs(
    db: Session, package_id: int, *, before_job_id: int, limit: int = _MAX_RECENT_REPAIRS,
) -> list[dict[str, object]]:
    rows = db.execute(
        select(AuthoringWorkflow.id, AuthoringWorkflow.state, AuthoringWorkflow.runtime_error,
               AuthoringWorkflow.resolution, AuthoringWorkflow.candidate_commit_oid)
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
        err = json.loads(row.runtime_error)
        entry: dict[str, object] = {
            "workflow_id": row.id,
            "state": row.state,
            "entry": err.get("entry"),
            "function": err.get("function"),
            "url": (err.get("url") or "")[:240],
            "type": err.get("type"),
            "message": str(err.get("message") or "")[:240],
        }
        if row.resolution:
            entry["resolution"] = row.resolution[:160]
        if err.get("revision"):
            entry["failed_revision"] = err["revision"][:12]
        if row.state == STATE_SUCCEEDED and row.candidate_commit_oid:
            entry["published_revision"] = row.candidate_commit_oid[:12]
        history.append({key: value for key, value in entry.items() if value is not None and value != ""})
    return history


def load_task_context(
    sessions: SessionScope,
    subject_term: str,
    job: JobSnapshot,
    *,
    subject_aliases: Sequence[str] = (),
    discovery_reason: str | None = None,
) -> dict[str, object]:
    """The host's task facts, used for generation and validation evidence."""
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
        if job.operation in (OP_CHANGE, OP_REUSE) and package and package.current_commit_oid:
            context["same_binding"] = job.operation == OP_CHANGE
            if evidence := _release_evidence(db, job, package.current_commit_oid):
                context["release_workflow"] = evidence
    for name, value in (
        ("instruction", job.instruction),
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
