"""Fenced claim and human-review pointer publication."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, ContextManager, Protocol

from .files import (
    _ensure_plain_directory,
    _path_exists,
    _require_existing_plain_directory,
    _require_plain_descendant,
    _sync_directory,
    _sync_file,
)
from .metadata import (
    CLAIM_NAME,
    REVIEWED_NAME,
    bind_owner,
    claim_bytes,
    read_claim_epoch,
    read_reviewed_pointer,
    replace_record,
    require_owner,
    review_bytes,
    unlink_pointer,
)
from .models import (
    CandidateReview,
    CandidateScope,
    CandidateSeal,
    CandidateStoreError,
)


class _ReviewStore(Protocol):
    root: Path

    def _job_lock(self, job_id: int) -> ContextManager[Path]: ...

    def _job_root(self, job_id: int) -> Path: ...

    def _owner_path(self, job_id: int) -> Path: ...

    def verify(self, seal: CandidateSeal) -> CandidateSeal: ...

    def find(self, job_id: int, digest: str) -> CandidateSeal: ...


def fence_claim(
    store: _ReviewStore,
    scope: CandidateScope,
    *,
    package_id: int,
    retain_reviewed: bool,
    write_file: Callable[..., None],
) -> None:
    """Publish the newest filesystem epoch before that worker can write."""

    with store._job_lock(scope.job_id) as job_root:
        bind_owner(
            store._owner_path(scope.job_id),
            job_id=scope.job_id,
            package_id=package_id,
            write_file=write_file,
        )
        _ensure_plain_directory(job_root)
        _sync_directory(job_root.parent)
        path = job_root / CLAIM_NAME
        current = read_claim_epoch(path, expected_job_id=scope.job_id)
        if current is not None and current > scope.claim_epoch:
            raise CandidateStoreError("candidate filesystem claim is stale")
        replace_record(path, claim_bytes(scope), write_file=write_file)
        if not retain_reviewed:
            unlink_pointer(job_root / REVIEWED_NAME)


def mark_reviewed(
    store: _ReviewStore,
    seal: CandidateSeal,
    *,
    claim_scope: CandidateScope,
    write_file: Callable[..., None],
) -> CandidateReview:
    """Durably remember the exact snapshot offered for human review."""

    verified = store.verify(seal)
    if claim_scope.job_id != verified.job_id:
        raise CandidateStoreError("review claim belongs to another job")
    pointer = CandidateSeal(
        job_id=verified.job_id,
        digest=verified.digest,
        creator_epoch=claim_scope.claim_epoch,
    )
    review = CandidateReview(seal=pointer)
    with store._job_lock(verified.job_id) as job_root:
        _require_plain_descendant(store.root, job_root)
        _require_existing_plain_directory(job_root, label="candidate job root")
        current_epoch = read_claim_epoch(
            job_root / CLAIM_NAME,
            expected_job_id=verified.job_id,
        )
        if current_epoch != pointer.creator_epoch:
            raise CandidateStoreError("reviewed candidate was produced by a stale claim")
        path = job_root / REVIEWED_NAME
        existing = read_reviewed_pointer(path, allow_missing=True)
        if existing is not None:
            if existing.reviewed_epoch > pointer.creator_epoch:
                raise CandidateStoreError(
                    "a newer claim already published a reviewed candidate"
                )
            if existing.reviewed_epoch == pointer.creator_epoch and existing != review:
                raise CandidateStoreError(
                    "one claim epoch cannot change its reviewed proof"
                )
            if existing == review:
                _sync_file(path)
                _sync_directory(path.parent)
                return existing
        replace_record(path, review_bytes(review), write_file=write_file)
    return review


def reviewed(
    store: _ReviewStore,
    job_id: int,
    *,
    expected_creator_epoch: int | None = None,
) -> CandidateReview | None:
    job_root = store._job_root(job_id)
    if not _path_exists(job_root):
        return None
    _require_plain_descendant(store.root, job_root)
    _require_existing_plain_directory(job_root, label="candidate job root")
    path = job_root / REVIEWED_NAME
    if not path.exists() and not path.is_symlink():
        return None
    review = read_reviewed_pointer(path)
    assert review is not None
    if review.job_id != job_id:
        raise CandidateStoreError("reviewed candidate belongs to another job")
    if (
        expected_creator_epoch is not None
        and review.reviewed_epoch != expected_creator_epoch
    ):
        raise CandidateStoreError(
            "reviewed candidate does not belong to the preceding claim"
        )
    store.find(job_id, review.digest)
    return review


def clear_reviewed(store: _ReviewStore, scope: CandidateScope) -> bool:
    """Remove the review pointer only for the current filesystem claim."""

    with store._job_lock(scope.job_id) as job_root:
        _require_plain_descendant(store.root, job_root)
        _require_existing_plain_directory(job_root, label="candidate job root")
        current_epoch = read_claim_epoch(
            job_root / CLAIM_NAME,
            expected_job_id=scope.job_id,
        )
        if current_epoch != scope.claim_epoch:
            raise CandidateStoreError("candidate filesystem claim is stale")
        return unlink_pointer(job_root / REVIEWED_NAME)


def discard_reviewed(
    store: _ReviewStore,
    job_id: int,
    *,
    expected_package_id: int,
) -> bool:
    """Administratively remove a review pointer without a worker claim."""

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
        return unlink_pointer(job_root / REVIEWED_NAME)
