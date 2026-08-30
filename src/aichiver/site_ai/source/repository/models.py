"""Immutable values exchanged across repository operations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path


@dataclass(frozen=True, slots=True)
class CandidateCommit:
    """One claim-scoped candidate revision retained by its current job ref."""

    package_id: int
    job_id: str
    claim_epoch: int
    commit_oid: str
    created_commit: bool


@dataclass(frozen=True, slots=True)
class CommitExport:
    """Exact files exported from one immutable Git commit."""

    commit_oid: str
    source: Path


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
    "CandidateCommit",
    "CommitExport",
    "GitMaintenanceReport",
    "GitMaintenanceStatus",
]
