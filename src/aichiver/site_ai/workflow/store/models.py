"""Durable workflow-store value objects and ORM model bindings."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from aichiver.site_ai.workflow.state import (
    JobSnapshot,
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    WorkflowInvariantError,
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


@dataclass(frozen=True, slots=True)
class BindingObservation:
    apex_current_package_id: int
    apex_pending_package_id: int | None
    apex_waiting: bool
    package_status: str | None


@dataclass(frozen=True, slots=True)
class PackageCoordination:
    package_id: int
    status: str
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


__all__ = [
    "ActivationObservation",
    "BindingObservation",
    "PackageCoordination",
    "WorkflowModels",
    "default_workflow_models",
]
