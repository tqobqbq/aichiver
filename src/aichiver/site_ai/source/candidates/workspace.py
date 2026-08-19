"""Mutable candidate workspace lifecycle."""

from __future__ import annotations

from pathlib import Path
import shutil
from typing import Callable, ContextManager, Protocol

from aichiver.site_ai.package.tree import PackageTree, SITE_AI_CANDIDATE_TREE_LIMITS

from .files import (
    _ensure_plain_directory,
    _materialize_tree,
    _path_exists,
    _require_plain_descendant,
    _sync_directory,
    _sync_tree,
)
from .metadata import bind_owner
from .models import (
    CandidateReview,
    CandidateScope,
    CandidateSeal,
    CandidateStoreError,
)


CandidateSource = CandidateReview | CandidateSeal | PackageTree | str | Path | None


class _WorkspaceStore(Protocol):
    root: Path

    def _job_lock(self, job_id: int) -> ContextManager[Path]: ...

    def _owner_path(self, job_id: int) -> Path: ...

    def workspace_path(self, scope: CandidateScope) -> Path: ...

    def find(self, job_id: int, digest: str) -> CandidateSeal: ...

    def tree(self, seal: CandidateSeal) -> PackageTree: ...


def create_workspace(
    store: _WorkspaceStore,
    scope: CandidateScope,
    *,
    package_id: int,
    source: CandidateSource = None,
    write_file: Callable[..., None],
) -> Path:
    """Create one writable workspace; an epoch is never reused in place."""

    with store._job_lock(scope.job_id) as job_root:
        bind_owner(
            store._owner_path(scope.job_id),
            job_id=scope.job_id,
            package_id=package_id,
            write_file=write_file,
        )
        _ensure_plain_directory(job_root)
        _sync_directory(job_root.parent)
        work = store.workspace_path(scope)
        claim_root = work.parent
        if _path_exists(claim_root):
            raise CandidateStoreError(f"candidate claim epoch already exists: {scope}")
        _ensure_plain_directory(claim_root.parent)
        _sync_directory(claim_root.parent)
        claim_root.mkdir(mode=0o700)
        try:
            tree = _source_tree(store, source)
            work.mkdir(mode=0o700)
            _materialize_tree(
                tree,
                work,
                readonly=False,
                write_file=write_file,
            )
            _sync_tree(work)
            _sync_directory(claim_root)
            _sync_directory(claim_root.parent)
        except BaseException:
            shutil.rmtree(claim_root, ignore_errors=True)
            _sync_directory(claim_root.parent)
            raise
        return work


def capture_workspace(store: _WorkspaceStore, scope: CandidateScope) -> PackageTree:
    work = store.workspace_path(scope)
    try:
        _require_plain_descendant(store.root, work)
        return PackageTree.capture(work, limits=SITE_AI_CANDIDATE_TREE_LIMITS)
    except (OSError, ValueError) as exc:
        raise CandidateStoreError(f"candidate workspace is invalid: {scope}") from exc


def checkout(
    store: _WorkspaceStore,
    seal: CandidateSeal,
    scope: CandidateScope,
    *,
    package_id: int,
    write_file: Callable[..., None],
) -> Path:
    """Start a later fenced claim from the exact reviewed snapshot."""

    if seal.job_id != scope.job_id:
        raise CandidateStoreError("candidate snapshot belongs to another job")
    return create_workspace(
        store,
        scope,
        package_id=package_id,
        source=store.tree(seal),
        write_file=write_file,
    )


def _source_tree(store: _WorkspaceStore, source: CandidateSource) -> PackageTree:
    if source is None:
        return PackageTree.from_entries(())
    if isinstance(source, CandidateReview):
        return store.tree(store.find(source.job_id, source.digest))
    if isinstance(source, CandidateSeal):
        return store.tree(source)
    if isinstance(source, PackageTree):
        return source
    try:
        return PackageTree.capture(source, limits=SITE_AI_CANDIDATE_TREE_LIMITS)
    except (OSError, ValueError) as exc:
        raise CandidateStoreError("candidate source tree is invalid") from exc
