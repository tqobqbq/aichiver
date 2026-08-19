"""Public facade for crash-durable candidate workspaces and snapshots."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, ContextManager

from aichiver.site_ai.package.tree import PackageTree
from aichiver.site_ai.source.contracts import require_candidate_digest

from .files import (
    _absolute,
    _ensure_plain_directory,
    _sync_directory,
    _write_new_file,
)
from .lock import LOCKS_NAME, job_lock
from .maintenance import (
    discard_job as _discard_job,
    discard_orphan_job as _discard_orphan_job,
    discard_workspace as _discard_workspace,
    job_ids as _job_ids,
)
from .metadata import TREE_NAME, read_owner
from .models import (
    CandidateReview,
    CandidateScope,
    CandidateSeal,
    CandidateStoreError,
    _job_id,
)
from .publication import (
    find as _find,
    freeze as _freeze,
    tree as _tree,
    verify as _verify,
)
from .reviews import (
    clear_reviewed as _clear_reviewed,
    discard_reviewed as _discard_reviewed,
    fence_claim as _fence_claim,
    mark_reviewed as _mark_reviewed,
    reviewed as _reviewed,
)
from .workspace import (
    CandidateSource,
    capture_workspace as _capture_workspace,
    checkout as _checkout,
    create_workspace as _create_workspace,
)


class CandidateStore:
    """One facade over mutable claim workspaces and immutable snapshots."""

    def __init__(self, root: str | Path) -> None:
        self.root = _absolute(root)

    def ensure(self) -> None:
        _ensure_plain_directory(self.root)
        _ensure_plain_directory(self._locks_root)
        _sync_directory(self._locks_root)
        _sync_directory(self.root)
        _sync_directory(self.root.parent)

    @property
    def _locks_root(self) -> Path:
        return self.root / LOCKS_NAME

    def package_hint(self, job_id: int) -> int:
        """Read an owner hint which must be rechecked under the job lock."""

        job = _job_id(job_id)
        return read_owner(self._owner_path(job), expected_job_id=job)

    def workspace_path(self, scope: CandidateScope) -> Path:
        return self._job_root(scope.job_id) / "claims" / str(scope.claim_epoch) / "work"

    def snapshot_path(self, seal: CandidateSeal) -> Path:
        return self._snapshot_root(seal.job_id, seal.digest) / TREE_NAME

    def create_workspace(
        self,
        scope: CandidateScope,
        *,
        package_id: int,
        source: CandidateSource = None,
    ) -> Path:
        return _create_workspace(
            self,
            scope,
            package_id=package_id,
            source=source,
            write_file=_write_new_file,
        )

    def capture_workspace(self, scope: CandidateScope) -> PackageTree:
        return _capture_workspace(self, scope)

    def freeze(self, scope: CandidateScope) -> CandidateSeal:
        return _freeze(self, scope, write_file=_write_new_file)

    def verify(self, seal: CandidateSeal) -> CandidateSeal:
        return _verify(self, seal)

    def tree(self, seal: CandidateSeal) -> PackageTree:
        return _tree(self, seal)

    def find(self, job_id: int, digest: str) -> CandidateSeal:
        return _find(self, job_id, digest)

    def fence_claim(
        self,
        scope: CandidateScope,
        *,
        package_id: int,
        retain_reviewed: bool,
    ) -> None:
        _fence_claim(
            self,
            scope,
            package_id=package_id,
            retain_reviewed=retain_reviewed,
            write_file=_write_new_file,
        )

    def mark_reviewed(
        self,
        seal: CandidateSeal,
        *,
        claim_scope: CandidateScope,
    ) -> CandidateReview:
        return _mark_reviewed(
            self,
            seal,
            claim_scope=claim_scope,
            write_file=_write_new_file,
        )

    def reviewed(
        self,
        job_id: int,
        *,
        expected_creator_epoch: int | None = None,
    ) -> CandidateReview | None:
        return _reviewed(
            self,
            job_id,
            expected_creator_epoch=expected_creator_epoch,
        )

    def clear_reviewed(self, scope: CandidateScope) -> bool:
        return _clear_reviewed(self, scope)

    def discard_reviewed(
        self,
        job_id: int,
        *,
        expected_package_id: int,
    ) -> bool:
        return _discard_reviewed(
            self,
            job_id,
            expected_package_id=expected_package_id,
        )

    def checkout(
        self,
        seal: CandidateSeal,
        scope: CandidateScope,
        *,
        package_id: int,
    ) -> Path:
        return _checkout(
            self,
            seal,
            scope,
            package_id=package_id,
            write_file=_write_new_file,
        )

    def discard_workspace(
        self,
        scope: CandidateScope,
        *,
        expected_package_id: int,
    ) -> bool:
        return _discard_workspace(
            self,
            scope,
            expected_package_id=expected_package_id,
        )

    def job_ids(self) -> tuple[int, ...]:
        return _job_ids(self)

    def discard_job(
        self,
        job_id: int,
        *,
        expected_package_id: int,
    ) -> bool:
        return _discard_job(
            self,
            job_id,
            expected_package_id=expected_package_id,
        )

    def discard_orphan_job(
        self,
        job_id: int,
        *,
        expected_package_id: int,
        prove_absent: Callable[[int, int], bool],
    ) -> bool:
        return _discard_orphan_job(
            self,
            job_id,
            expected_package_id=expected_package_id,
            prove_absent=prove_absent,
        )

    def _job_root(self, job_id: int) -> Path:
        return self.root / str(_job_id(job_id))

    def _snapshot_root(self, job_id: int, digest: str) -> Path:
        return self._job_root(job_id) / "snapshots" / require_candidate_digest(digest)

    def _owner_path(self, job_id: int) -> Path:
        job = _job_id(job_id)
        return self._locks_root / f"{job}.owner.json"

    def _job_lock(self, job_id: int) -> ContextManager[Path]:
        return job_lock(
            root=self.root,
            locks_root=self._locks_root,
            job_root=self._job_root,
            ensure=self.ensure,
            job_id=job_id,
        )


__all__ = [
    "CandidateReview",
    "CandidateScope",
    "CandidateSeal",
    "CandidateStore",
    "CandidateStoreError",
]
