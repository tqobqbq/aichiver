"""Database-backed, inputs for workflow generation."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
import json

from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, SiteAiPackage
from aichiver.authoring.state import JobSnapshot, OP_CREATE, OP_REPAIR


SessionScope = Callable[[], AbstractContextManager[Session]]


def load_task_context(
    sessions: SessionScope,
    subject_term: str,
    job: JobSnapshot,
    *,
    discovery_reason: str | None = None,
) -> dict[str, object]:
    """The host's task facts, shared by generation and independent review."""
    with sessions() as db:
        apex = db.get(ApexDomain, job.apex_domain_id) if job.apex_domain_id is not None else None
        package = db.get(SiteAiPackage, job.target_package_id) if job.target_package_id is not None else None
        context = {
            "apex_domain_id": None if apex is None else apex.id,
            "apex_domain": "" if apex is None else apex.apex_hostname,
            "subject_term": subject_term,
            "target_package_id": job.target_package_id,
            "current_commit_oid": None if package is None else package.current_commit_oid,
            "candidate_commit_oid": job.candidate_commit_oid,
            "operation": "create" if job.operation == OP_CREATE else "repair" if job.operation == OP_REPAIR else "reuse",
        }
    for name, value in (
        ("review_instruction", job.review_instruction),
        ("runtime_error", None if job.runtime_error is None else json.loads(job.runtime_error)),
        ("discovery_reason", discovery_reason),
        # The durable resolution retains Discovery's evidence across a restart
        # between selecting the target and the first generation turn.
        ("previous_resolution", job.resolution if discovery_reason is None else None),
    ):
        if value is not None:
            context[name] = value
    return context


__all__ = ["SessionScope", "load_task_context"]
