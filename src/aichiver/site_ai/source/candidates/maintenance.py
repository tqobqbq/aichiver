"""Candidate workspace enumeration and deletion after workflow settlement."""

from __future__ import annotations

from pathlib import Path
import shutil
import stat
from typing import Callable, ContextManager, Protocol

from .files import (
    _make_writable,
    _path_exists,
    _require_existing_plain_directory,
    _require_plain_descendant,
    _sync_directory,
)
from .lock import LOCKS_NAME
from .metadata import require_owner
from .models import CandidateScope, CandidateStoreError, _job_id


class _MaintenanceStore(Protocol):
    root: Path

    def ensure(self) -> None: ...

    def _job_lock(self, job_id: int) -> ContextManager[Path]: ...

    def _owner_path(self, job_id: int) -> Path: ...

    def workspace_path(self, scope: CandidateScope) -> Path: ...


def discard_workspace(
    store: _MaintenanceStore,
    scope: CandidateScope,
    *,
    expected_package_id: int,
) -> bool:
    with store._job_lock(scope.job_id) as job_root:
        if not _path_exists(job_root):
            return False
        _require_plain_descendant(store.root, job_root)
        _require_existing_plain_directory(job_root, label="candidate job root")
        require_owner(
            store._owner_path(scope.job_id),
            job_id=scope.job_id,
            expected_package_id=expected_package_id,
        )
        claim_root = store.workspace_path(scope).parent
        if not _path_exists(claim_root):
            return False
        _require_plain_descendant(store.root, claim_root)
        _require_existing_plain_directory(claim_root, label="candidate claim root")
        _make_writable(claim_root)
        shutil.rmtree(claim_root)
        _sync_directory(claim_root.parent)
        return True


def job_ids(store: _MaintenanceStore) -> tuple[int, ...]:
    """List candidate owners without trusting directory entry names."""

    store.ensure()
    try:
        roots = tuple(store.root.iterdir())
    except OSError as exc:
        raise CandidateStoreError("candidate store cannot be listed") from exc
    jobs: list[int] = []
    for root in roots:
        if root.name == LOCKS_NAME:
            _require_plain_descendant(store.root, root)
            _require_existing_plain_directory(root, label="candidate lock directory")
            continue
        try:
            job_id = int(root.name)
        except ValueError as exc:
            raise CandidateStoreError("candidate job directory name is invalid") from exc
        try:
            job_id = _job_id(job_id)
        except CandidateStoreError as exc:
            raise CandidateStoreError("candidate job directory name is invalid") from exc
        if str(job_id) != root.name:
            raise CandidateStoreError("candidate job directory name is invalid")
        _require_plain_descendant(store.root, root)
        try:
            metadata = root.lstat()
        except OSError as exc:
            raise CandidateStoreError(
                "candidate job directory is unavailable"
            ) from exc
        if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
            raise CandidateStoreError("candidate job root is not a plain directory")
        jobs.append(job_id)
    return tuple(sorted(jobs))


def discard_job(
    store: _MaintenanceStore,
    job_id: int,
    *,
    expected_package_id: int,
) -> bool:
    """Remove all candidates only after the coordinating job is settled."""

    with store._job_lock(job_id) as job_root:
        if not _path_exists(job_root):
            return False
        _require_plain_descendant(store.root, job_root)
        _require_existing_plain_directory(job_root, label="candidate job root")
        require_owner(
            store._owner_path(job_id),
            job_id=job_id,
            expected_package_id=expected_package_id,
        )
        return _discard_job_locked(job_root)


def discard_orphan_job(
    store: _MaintenanceStore,
    job_id: int,
    *,
    expected_package_id: int,
    prove_absent: Callable[[int, int], bool],
) -> bool:
    """Delete an orphan only after a fresh proof inside both locks."""

    if not callable(prove_absent):
        raise TypeError("prove_absent must be callable")
    with store._job_lock(job_id) as job_root:
        if not _path_exists(job_root):
            return False
        _require_plain_descendant(store.root, job_root)
        _require_existing_plain_directory(job_root, label="candidate job root")
        require_owner(
            store._owner_path(job_id),
            job_id=job_id,
            expected_package_id=expected_package_id,
        )
        if prove_absent(job_id, expected_package_id) is not True:
            raise CandidateStoreError(
                "candidate orphan deletion was not freshly authorized"
            )
        return _discard_job_locked(job_root)


def _discard_job_locked(job_root: Path) -> bool:
    _make_writable(job_root)
    shutil.rmtree(job_root)
    _sync_directory(job_root.parent)
    return True
