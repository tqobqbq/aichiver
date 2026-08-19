"""Immutable values exchanged across repository operations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class AcceptedRefState(str, Enum):
    """Relationship between an existing package's activation base and ref."""

    UNCHANGED = "unchanged"
    ADVANCED = "advanced"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class PreparedPackageCommit:
    package_id: int
    job_id: str
    digest: str
    tree_oid: str
    commit_oid: str
    expected_accepted: str | None
    runtime_predecessor_oid: str | None
    base_oid: str | None
    accepted_ref: str
    candidate_ref: str
    base_ref: str
    created_commit: bool
    is_new_package: bool


@dataclass(frozen=True, slots=True)
class PublishingRefs:
    package_id: int
    job_id: str
    base_oid: str | None
    candidate_oid: str | None


class GitMaintenanceStatus(str, Enum):
    BUSY = "busy"
    NOT_DUE = "not_due"
    COMPLETED = "completed"


@dataclass(frozen=True, slots=True)
class GitMaintenanceReport:
    status: GitMaintenanceStatus
    last_success_at: datetime | None
    prune_before: datetime | None = None


__all__ = [
    "AcceptedRefState",
    "GitMaintenanceReport",
    "GitMaintenanceStatus",
    "PreparedPackageCommit",
    "PublishingRefs",
]
