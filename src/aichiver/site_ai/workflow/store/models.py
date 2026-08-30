"""Durable workflow-store value objects and ORM model bindings."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from aichiver.site_ai.workflow.state import (
    JobSnapshot,
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    WorkflowInvariantError,
    require_commit_oid,
)


@dataclass(frozen=True, slots=True)
class WorkflowModels:
    job: type
    apex: type
    package: type


@dataclass(frozen=True, slots=True)
class ActivationObservation:
    job: JobSnapshot
    apex_current_package_id: int
    apex_pending_package_id: int | None
    apex_waiting: bool
    package_status: str
    package_current_commit_oid: str | None


@dataclass(frozen=True, slots=True)
class PackageCoordination:
    package_id: int
    status: str
    current_commit_oid: str | None
    writer_job_ids: tuple[int, ...]


@lru_cache(maxsize=1)
def default_workflow_models() -> WorkflowModels:
    # Keep ORM loading lazy for pure workflow tests with injected model sets.
    from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage

    return WorkflowModels(job=LlmJob, apex=ApexDomain, package=SiteAiPackage)


def _package_status(package: object) -> str:
    is_active = getattr(package, "is_active", None)
    if is_active is True:
        return PACKAGE_ACTIVE
    if is_active is False:
        return PACKAGE_UPDATING
    raise WorkflowInvariantError("package has an invalid active flag")


def _package_current_commit_oid(package: object) -> str | None:
    package_id = getattr(package, "id", None)
    if isinstance(package_id, bool) or not isinstance(package_id, int):
        raise WorkflowInvariantError("package has an invalid identity")
    value = getattr(package, "current_commit_oid", None)
    if package_id == 0:
        if value is not None:
            raise WorkflowInvariantError("package 0 must not have a current commit")
        return None
    if value is not None:
        return require_commit_oid(value, label="package current commit OID")
    if getattr(package, "is_active", None) is True:
        raise WorkflowInvariantError("active package has no current commit")
    return None


__all__ = [
    "ActivationObservation",
    "PackageCoordination",
    "WorkflowModels",
    "default_workflow_models",
]
