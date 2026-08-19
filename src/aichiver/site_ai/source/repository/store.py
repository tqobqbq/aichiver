"""Public facade for the durable Git-backed package source repository."""

from __future__ import annotations

import math
from threading import Lock

from aichiver.site_ai.package.layout import PackageLayout

from .errors import (
    PackageRefConflict,
    PackageRepositoryError,
    PackageRepositoryTimeout,
)
from .lock import RepositoryOperationLock, repository_operation_lock
from .maintenance import _RepositoryMaintenanceMixin
from .models import (
    AcceptedRefState,
    GitMaintenanceReport,
    GitMaintenanceStatus,
    PreparedPackageCommit,
    PublishingRefs,
)
from .process import _RepositoryProcessMixin
from .publication import _RepositoryPublicationMixin
from .refs import _RepositoryRefsMixin
from .trees import _RepositoryTreesMixin


class PackageRepository(
    _RepositoryPublicationMixin,
    _RepositoryMaintenanceMixin,
    _RepositoryTreesMixin,
    _RepositoryRefsMixin,
    _RepositoryProcessMixin,
):
    """One shared bare Git repository with an independent ref per package."""

    def __init__(
        self,
        layout: PackageLayout,
        *,
        git_timeout_seconds: float = 30.0,
    ) -> None:
        if (
            isinstance(git_timeout_seconds, bool)
            or not isinstance(git_timeout_seconds, (int, float))
            or not math.isfinite(float(git_timeout_seconds))
            or git_timeout_seconds <= 0
        ):
            raise ValueError("git_timeout_seconds must be positive and finite")
        self.layout = layout
        self.path = layout.repository
        self.git_timeout_seconds = float(git_timeout_seconds)
        self._object_id_length: int | None = None
        self._ensure_lock = Lock()
        self._repository_entry_synced = False
        self._managed_ref_locks_clean = False


__all__ = [
    "AcceptedRefState",
    "GitMaintenanceReport",
    "GitMaintenanceStatus",
    "PackageRefConflict",
    "PackageRepository",
    "PackageRepositoryError",
    "PackageRepositoryTimeout",
    "PreparedPackageCommit",
    "PublishingRefs",
    "RepositoryOperationLock",
    "repository_operation_lock",
]
