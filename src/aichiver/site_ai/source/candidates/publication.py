"""Immutable candidate snapshot publication and verification."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
from typing import Callable, Protocol
from uuid import uuid4

from aichiver.site_ai.package.tree import (
    PackageTree,
    PackageTreeChanged,
    SITE_AI_CANDIDATE_TREE_LIMITS,
)
from aichiver.site_ai.source.contracts import require_candidate_digest

from .files import (
    _ensure_plain_directory,
    _make_writable,
    _materialize_tree,
    _path_exists,
    _require_plain_descendant,
    _sync_directory,
    _sync_file,
    _sync_tree,
)
from .metadata import MANIFEST_NAME, TREE_NAME, manifest_bytes, read_manifest
from .models import CandidateScope, CandidateSeal, CandidateStoreError, _job_id


class _PublicationStore(Protocol):
    root: Path

    def capture_workspace(self, scope: CandidateScope) -> PackageTree: ...

    def snapshot_path(self, seal: CandidateSeal) -> Path: ...

    def _snapshot_root(self, job_id: int, digest: str) -> Path: ...

    def verify(self, seal: CandidateSeal) -> CandidateSeal: ...


def freeze(
    store: _PublicationStore,
    scope: CandidateScope,
    *,
    write_file: Callable[..., None],
) -> CandidateSeal:
    """Capture exact bytes once and publish a read-only content snapshot."""

    tree = store.capture_workspace(scope)
    seal = CandidateSeal(
        job_id=scope.job_id,
        digest=tree.digest,
        creator_epoch=scope.claim_epoch,
    )
    destination = store._snapshot_root(scope.job_id, tree.digest)
    if _path_exists(destination):
        verified = _verify_at(
            store,
            destination,
            expected=seal,
            allow_creator_mismatch=True,
        )
        # A previous call may have completed the rename but lost a parent-fsync.
        _sync_directory(destination.parent)
        _sync_directory(destination.parent.parent)
        _sync_directory(destination.parent.parent.parent)
        return verified

    snapshots = destination.parent
    _ensure_plain_directory(snapshots)
    _sync_directory(snapshots.parent)
    _sync_directory(snapshots.parent.parent)
    temporary = snapshots / f".tmp-{tree.digest}-{uuid4().hex}"
    temporary.mkdir(mode=0o700)
    try:
        tree_root = temporary / TREE_NAME
        tree_root.mkdir(mode=0o700)
        _materialize_tree(
            tree,
            tree_root,
            readonly=True,
            write_file=write_file,
        )
        manifest_path = temporary / MANIFEST_NAME
        write_file(manifest_path, manifest_bytes(seal), mode=0o400)
        _sync_tree(tree_root)
        _sync_file(manifest_path)
        _sync_directory(temporary)
        os.chmod(temporary, 0o500)
        _sync_directory(temporary)
        try:
            os.rename(temporary, destination)
        except OSError:
            if not destination.exists():
                raise
            _make_writable(temporary)
            shutil.rmtree(temporary)
        _sync_directory(snapshots)
    except BaseException:
        if temporary.exists():
            _make_writable(temporary)
            shutil.rmtree(temporary, ignore_errors=True)
        raise
    return _verify_at(
        store,
        destination,
        expected=seal,
        allow_creator_mismatch=True,
    )


def verify(store: _PublicationStore, seal: CandidateSeal) -> CandidateSeal:
    return _verify_at(
        store,
        store._snapshot_root(seal.job_id, seal.digest),
        expected=seal,
        allow_creator_mismatch=False,
    )


def tree(store: _PublicationStore, seal: CandidateSeal) -> PackageTree:
    verified = store.verify(seal)
    captured = PackageTree.capture(
        store.snapshot_path(verified),
        limits=SITE_AI_CANDIDATE_TREE_LIMITS,
    )
    captured.require_digest(verified.digest)
    return captured


def find(store: _PublicationStore, job_id: int, digest: str) -> CandidateSeal:
    """Resolve and verify a sealed digest without trusting caller metadata."""

    expected_job_id = _job_id(job_id)
    expected_digest = require_candidate_digest(digest)
    root = store._snapshot_root(expected_job_id, expected_digest)
    manifest = read_manifest(root / MANIFEST_NAME)
    if (
        manifest.get("job_id") != expected_job_id
        or manifest.get("digest") != expected_digest
    ):
        raise CandidateStoreError("sealed candidate manifest identity mismatch")
    seal = CandidateSeal(
        job_id=int(manifest["job_id"]),
        digest=str(manifest["digest"]),
        creator_epoch=int(manifest["creator_epoch"]),
    )
    return store.verify(seal)


def _verify_at(
    store: _PublicationStore,
    snapshot_root: Path,
    *,
    expected: CandidateSeal,
    allow_creator_mismatch: bool,
) -> CandidateSeal:
    _require_plain_descendant(store.root, snapshot_root)
    manifest = read_manifest(snapshot_root / MANIFEST_NAME)
    observed = CandidateSeal(
        job_id=manifest["job_id"],
        digest=manifest["digest"],
        creator_epoch=manifest["creator_epoch"],
    )
    if observed.job_id != expected.job_id or observed.digest != expected.digest:
        raise CandidateStoreError("candidate seal identity does not match its path")
    if not allow_creator_mismatch and observed.creator_epoch != expected.creator_epoch:
        raise CandidateStoreError("candidate seal creator epoch changed")
    try:
        captured = PackageTree.capture(
            snapshot_root / TREE_NAME,
            limits=SITE_AI_CANDIDATE_TREE_LIMITS,
        )
        captured.require_digest(expected.digest)
    except (OSError, ValueError, PackageTreeChanged) as exc:
        raise CandidateStoreError("sealed candidate bytes changed") from exc
    return observed
