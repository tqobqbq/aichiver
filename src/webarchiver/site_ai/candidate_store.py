"""Crash-durable candidates isolated by job and monotonically fenced claim."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
from typing import Callable, Iterator
from uuid import uuid4

from webarchiver.integer_limits import (
    validate_nonzero_signed_int32,
    validate_signed_int32,
)
from webarchiver.site_ai.package_tree import (
    EXECUTABLE_FILE_MODE,
    PackageTree,
    PackageTreeChanged,
    PackageTreeEntry,
    SITE_AI_CANDIDATE_TREE_LIMITS,
)
from webarchiver.site_ai.limits import LifecycleLimits, normalize_limit_config
from webarchiver.site_ai.workflow_state import require_candidate_digest

_MANIFEST_NAME = "seal.json"
_TREE_NAME = "tree"
_REVIEWED_NAME = "reviewed.json"
_CLAIM_NAME = "claim.json"
_LOCKS_NAME = ".locks"
_MANIFEST_VERSION = 1
_REVIEW_VERSION = 1
_OWNER_VERSION = 1


class CandidateStoreError(RuntimeError):
    """A candidate workspace or sealed snapshot cannot be trusted."""


@dataclass(frozen=True, slots=True)
class CandidateScope:
    job_id: int
    claim_epoch: int

    def __post_init__(self) -> None:
        _job_id(self.job_id)
        _positive_int(self.claim_epoch, label="claim_epoch")


@dataclass(frozen=True, slots=True)
class CandidateSeal:
    job_id: int
    digest: str
    creator_epoch: int

    def __post_init__(self) -> None:
        _job_id(self.job_id)
        require_candidate_digest(self.digest)
        _positive_int(self.creator_epoch, label="creator_epoch")


@dataclass(frozen=True, slots=True)
class CandidateReview:
    seal: CandidateSeal
    effective_limits: LifecycleLimits

    @property
    def job_id(self) -> int:
        return self.seal.job_id

    @property
    def digest(self) -> str:
        return self.seal.digest

    @property
    def reviewed_epoch(self) -> int:
        return self.seal.creator_epoch


class CandidateStore:
    """Mutable claim workspaces plus immutable job/content snapshots.

    Work lives at ``<job>/claims/<epoch>/work``.  Validation and review use a
    separately materialized ``<job>/snapshots/<digest>/tree`` so releasing or
    taking over a claim never changes the bytes that a human accepted.
    """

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
        return self.root / _LOCKS_NAME

    def package_hint(self, job_id: int) -> int:
        """Read an untrusted-to-staleness package hint for lock ordering.

        A reconciler may use this value only to acquire that package's asset
        lock.  It must then call a mutating method with
        ``expected_package_id`` so the owner marker is reread under the stable
        job lock.  The hint is never authority by itself.
        """

        job = _job_id(job_id)
        return _read_owner(self._owner_path(job), expected_job_id=job)

    def workspace_path(self, scope: CandidateScope) -> Path:
        return self._job_root(scope.job_id) / "claims" / str(scope.claim_epoch) / "work"

    def snapshot_path(self, seal: CandidateSeal) -> Path:
        return self._snapshot_root(seal.job_id, seal.digest) / _TREE_NAME

    def create_workspace(
        self,
        scope: CandidateScope,
        *,
        package_id: int,
        source: (
            CandidateReview | CandidateSeal | PackageTree | str | Path | None
        ) = None,
    ) -> Path:
        """Create one writable workspace; an epoch is never reused in place."""

        with self._job_lock(scope.job_id) as job_root:
            _bind_owner(
                self._owner_path(scope.job_id),
                job_id=scope.job_id,
                package_id=package_id,
            )
            _ensure_plain_directory(job_root)
            _sync_directory(job_root.parent)
            work = self.workspace_path(scope)
            claim_root = work.parent
            if _path_exists(claim_root):
                raise CandidateStoreError(
                    f"candidate claim epoch already exists: {scope}"
                )
            _ensure_plain_directory(claim_root.parent)
            _sync_directory(claim_root.parent)
            claim_root.mkdir(mode=0o700)
            try:
                tree = self._source_tree(source)
                work.mkdir(mode=0o700)
                _materialize_tree(tree, work, readonly=False)
                _sync_tree(work)
                _sync_directory(claim_root)
                _sync_directory(claim_root.parent)
            except BaseException:
                shutil.rmtree(claim_root, ignore_errors=True)
                _sync_directory(claim_root.parent)
                raise
            return work

    def capture_workspace(self, scope: CandidateScope) -> PackageTree:
        work = self.workspace_path(scope)
        try:
            _require_plain_descendant(self.root, work)
            return PackageTree.capture(
                work,
                limits=SITE_AI_CANDIDATE_TREE_LIMITS,
            )
        except (OSError, ValueError) as exc:
            raise CandidateStoreError(
                f"candidate workspace is invalid: {scope}"
            ) from exc

    def freeze(self, scope: CandidateScope) -> CandidateSeal:
        """Capture exact bytes once and publish a read-only content snapshot."""

        tree = self.capture_workspace(scope)
        seal = CandidateSeal(
            job_id=scope.job_id,
            digest=tree.digest,
            creator_epoch=scope.claim_epoch,
        )
        destination = self._snapshot_root(scope.job_id, tree.digest)
        if _path_exists(destination):
            verified = self._verify_at(
                destination, expected=seal, allow_creator_mismatch=True
            )
            # A previous call may have completed the rename but lost the
            # parent-fsync reply.  Candidate bytes were synchronized before
            # rename; retry the directory barriers instead of merely trusting
            # the visible entry.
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
            tree_root = temporary / _TREE_NAME
            tree_root.mkdir(mode=0o700)
            _materialize_tree(tree, tree_root, readonly=True)
            manifest = _manifest_bytes(seal)
            manifest_path = temporary / _MANIFEST_NAME
            _write_new_file(manifest_path, manifest, mode=0o400)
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
        return self._verify_at(destination, expected=seal, allow_creator_mismatch=True)

    def verify(self, seal: CandidateSeal) -> CandidateSeal:
        return self._verify_at(
            self._snapshot_root(seal.job_id, seal.digest),
            expected=seal,
            allow_creator_mismatch=False,
        )

    def tree(self, seal: CandidateSeal) -> PackageTree:
        verified = self.verify(seal)
        tree = PackageTree.capture(
            self.snapshot_path(verified),
            limits=SITE_AI_CANDIDATE_TREE_LIMITS,
        )
        tree.require_digest(verified.digest)
        return tree

    def find(self, job_id: int, digest: str) -> CandidateSeal:
        """Resolve and verify a sealed digest without trusting caller metadata."""

        expected_job_id = _job_id(job_id)
        expected_digest = require_candidate_digest(digest)
        root = self._snapshot_root(expected_job_id, expected_digest)
        manifest = _read_manifest(root / _MANIFEST_NAME)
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
        return self.verify(seal)

    def fence_claim(
        self,
        scope: CandidateScope,
        *,
        package_id: int,
        retain_reviewed: bool,
    ) -> None:
        """Publish the newest filesystem epoch before that worker can write.

        Database claim CAS remains authoritative.  This second, monotonically
        increasing fence prevents a process that lost its database claim from
        replacing ``reviewed.json`` after a newer worker has taken over.
        """

        with self._job_lock(scope.job_id) as job_root:
            _bind_owner(
                self._owner_path(scope.job_id),
                job_id=scope.job_id,
                package_id=package_id,
            )
            _ensure_plain_directory(job_root)
            _sync_directory(job_root.parent)
            path = job_root / _CLAIM_NAME
            current = _read_claim_epoch(path, expected_job_id=scope.job_id)
            if current is not None and current > scope.claim_epoch:
                raise CandidateStoreError("candidate filesystem claim is stale")
            _replace_file(path, _claim_bytes(scope))
            if not retain_reviewed:
                _unlink_pointer(job_root / _REVIEWED_NAME)

    def mark_reviewed(
        self,
        seal: CandidateSeal,
        *,
        claim_scope: CandidateScope,
        effective_limits: LifecycleLimits,
    ) -> CandidateReview:
        """Durably remember the exact snapshot offered for human review.

        The coordination row remains authoritative while it is in
        ``awaiting_review``.  This tiny pointer exists solely so a successful
        ``modify`` CAS, which deliberately clears the database digest, can seed
        the next claim from the bytes the reviewer actually saw.
        """
        verified = self.verify(seal)
        if claim_scope.job_id != verified.job_id:
            raise CandidateStoreError("review claim belongs to another job")
        pointer = CandidateSeal(
            job_id=verified.job_id,
            digest=verified.digest,
            # The immutable snapshot may have been materialized by an earlier
            # claim.  The pointer records the claim that most recently ran the
            # full validation pass over those exact bytes.
            creator_epoch=claim_scope.claim_epoch,
        )
        review = CandidateReview(
            seal=pointer,
            effective_limits=normalize_limit_config(
                effective_limits.as_dict(),
                label="reviewed effective limits",
            ),
        )
        with self._job_lock(verified.job_id) as job_root:
            _require_plain_descendant(self.root, job_root)
            _require_existing_plain_directory(job_root, label="candidate job root")
            current_epoch = _read_claim_epoch(
                job_root / _CLAIM_NAME,
                expected_job_id=verified.job_id,
            )
            if current_epoch != pointer.creator_epoch:
                raise CandidateStoreError(
                    "reviewed candidate was produced by a stale claim"
                )
            path = job_root / _REVIEWED_NAME
            existing = _read_reviewed_pointer(path, allow_missing=True)
            if existing is not None:
                if existing.reviewed_epoch > pointer.creator_epoch:
                    raise CandidateStoreError(
                        "a newer claim already published a reviewed candidate"
                    )
                if (
                    existing.reviewed_epoch == pointer.creator_epoch
                    and existing != review
                ):
                    raise CandidateStoreError(
                        "one claim epoch cannot change its reviewed proof"
                    )
                if existing == review:
                    _sync_file(path)
                    _sync_directory(path.parent)
                    return existing
            _replace_file(path, _review_bytes(review))
        return review

    def reviewed(
        self,
        job_id: int,
        *,
        expected_creator_epoch: int | None = None,
    ) -> CandidateReview | None:
        job_root = self._job_root(job_id)
        if not _path_exists(job_root):
            return None
        _require_plain_descendant(self.root, job_root)
        _require_existing_plain_directory(job_root, label="candidate job root")
        path = job_root / _REVIEWED_NAME
        if not path.exists() and not path.is_symlink():
            return None
        review = _read_reviewed_pointer(path)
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
        # Pointer epoch and immutable snapshot creator are intentionally
        # different concepts.  Verify the trusted snapshot by job+digest.
        self.find(job_id, review.digest)
        return review

    def clear_reviewed(self, scope: CandidateScope) -> bool:
        """Remove the review pointer only for the current filesystem claim."""

        with self._job_lock(scope.job_id) as job_root:
            _require_plain_descendant(self.root, job_root)
            _require_existing_plain_directory(job_root, label="candidate job root")
            current_epoch = _read_claim_epoch(
                job_root / _CLAIM_NAME,
                expected_job_id=scope.job_id,
            )
            if current_epoch != scope.claim_epoch:
                raise CandidateStoreError("candidate filesystem claim is stale")
            return _unlink_pointer(job_root / _REVIEWED_NAME)

    def discard_reviewed(
        self,
        job_id: int,
        *,
        expected_package_id: int,
    ) -> bool:
        """Administratively remove a review pointer without a worker claim."""

        with self._job_lock(job_id) as job_root:
            if not _path_exists(job_root):
                return False
            _require_plain_descendant(self.root, job_root)
            _require_existing_plain_directory(job_root, label="candidate job root")
            _require_owner(
                self._owner_path(job_id),
                job_id=job_id,
                expected_package_id=expected_package_id,
            )
            return _unlink_pointer(job_root / _REVIEWED_NAME)

    def checkout(
        self,
        seal: CandidateSeal,
        scope: CandidateScope,
        *,
        package_id: int,
    ) -> Path:
        """Start a later fenced claim from the exact reviewed snapshot."""

        if seal.job_id != scope.job_id:
            raise CandidateStoreError("candidate snapshot belongs to another job")
        tree = self.tree(seal)
        return self.create_workspace(scope, package_id=package_id, source=tree)

    def discard_workspace(
        self,
        scope: CandidateScope,
        *,
        expected_package_id: int,
    ) -> bool:
        with self._job_lock(scope.job_id) as job_root:
            if not _path_exists(job_root):
                return False
            _require_plain_descendant(self.root, job_root)
            _require_existing_plain_directory(job_root, label="candidate job root")
            _require_owner(
                self._owner_path(scope.job_id),
                job_id=scope.job_id,
                expected_package_id=expected_package_id,
            )
            claim_root = self.workspace_path(scope).parent
            if not _path_exists(claim_root):
                return False
            _require_plain_descendant(self.root, claim_root)
            _require_existing_plain_directory(
                claim_root,
                label="candidate claim root",
            )
            _make_writable(claim_root)
            shutil.rmtree(claim_root)
            _sync_directory(claim_root.parent)
            return True

    def job_ids(self) -> tuple[int, ...]:
        """List candidate owners without trusting directory entry names."""

        self.ensure()
        try:
            roots = tuple(self.root.iterdir())
        except OSError as exc:
            raise CandidateStoreError("candidate store cannot be listed") from exc
        job_ids: list[int] = []
        for root in roots:
            if root.name == _LOCKS_NAME:
                _require_plain_descendant(self.root, root)
                _require_existing_plain_directory(
                    root,
                    label="candidate lock directory",
                )
                continue
            try:
                job_id = int(root.name)
            except ValueError as exc:
                raise CandidateStoreError(
                    "candidate job directory name is invalid"
                ) from exc
            try:
                job_id = _job_id(job_id)
            except CandidateStoreError as exc:
                raise CandidateStoreError(
                    "candidate job directory name is invalid"
                ) from exc
            if str(job_id) != root.name:
                raise CandidateStoreError("candidate job directory name is invalid")
            _require_plain_descendant(self.root, root)
            try:
                metadata = root.lstat()
            except OSError as exc:
                raise CandidateStoreError(
                    "candidate job directory is unavailable"
                ) from exc
            if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
                raise CandidateStoreError("candidate job root is not a plain directory")
            job_ids.append(job_id)
        return tuple(sorted(job_ids))

    def discard_job(
        self,
        job_id: int,
        *,
        expected_package_id: int,
    ) -> bool:
        """Remove all candidates only after the coordinating job is settled."""

        with self._job_lock(job_id) as job_root:
            if not _path_exists(job_root):
                return False
            _require_plain_descendant(self.root, job_root)
            _require_existing_plain_directory(job_root, label="candidate job root")
            _require_owner(
                self._owner_path(job_id),
                job_id=job_id,
                expected_package_id=expected_package_id,
            )
            return self._discard_job_locked(job_root)

    def discard_orphan_job(
        self,
        job_id: int,
        *,
        expected_package_id: int,
        prove_absent: Callable[[int, int], bool],
    ) -> bool:
        """Delete an orphan only after a fresh proof inside both locks.

        The caller first reads :meth:`package_hint`, then acquires that
        package's asset lock.  This method takes the stable job lock, rereads
        the immutable owner marker, and invokes ``prove_absent`` immediately
        before deletion.  A stale hint or non-boolean proof fails closed.
        """

        if not callable(prove_absent):
            raise TypeError("prove_absent must be callable")
        with self._job_lock(job_id) as job_root:
            if not _path_exists(job_root):
                return False
            _require_plain_descendant(self.root, job_root)
            _require_existing_plain_directory(job_root, label="candidate job root")
            _require_owner(
                self._owner_path(job_id),
                job_id=job_id,
                expected_package_id=expected_package_id,
            )
            if prove_absent(job_id, expected_package_id) is not True:
                raise CandidateStoreError(
                    "candidate orphan deletion was not freshly authorized"
                )
            return self._discard_job_locked(job_root)

    def _discard_job_locked(self, job_root: Path) -> bool:
        _make_writable(job_root)
        shutil.rmtree(job_root)
        _sync_directory(job_root.parent)
        return True

    def _source_tree(
        self,
        source: CandidateReview | CandidateSeal | PackageTree | str | Path | None,
    ) -> PackageTree:
        if source is None:
            return PackageTree.from_entries(())
        if isinstance(source, CandidateReview):
            return self.tree(self.find(source.job_id, source.digest))
        if isinstance(source, CandidateSeal):
            return self.tree(source)
        if isinstance(source, PackageTree):
            return source
        try:
            return PackageTree.capture(
                source,
                limits=SITE_AI_CANDIDATE_TREE_LIMITS,
            )
        except (OSError, ValueError) as exc:
            raise CandidateStoreError("candidate source tree is invalid") from exc

    def _verify_at(
        self,
        snapshot_root: Path,
        *,
        expected: CandidateSeal,
        allow_creator_mismatch: bool,
    ) -> CandidateSeal:
        _require_plain_descendant(self.root, snapshot_root)
        manifest = _read_manifest(snapshot_root / _MANIFEST_NAME)
        observed = CandidateSeal(
            job_id=manifest["job_id"],
            digest=manifest["digest"],
            creator_epoch=manifest["creator_epoch"],
        )
        if observed.job_id != expected.job_id or observed.digest != expected.digest:
            raise CandidateStoreError("candidate seal identity does not match its path")
        if (
            not allow_creator_mismatch
            and observed.creator_epoch != expected.creator_epoch
        ):
            raise CandidateStoreError("candidate seal creator epoch changed")
        try:
            tree = PackageTree.capture(
                snapshot_root / _TREE_NAME,
                limits=SITE_AI_CANDIDATE_TREE_LIMITS,
            )
            tree.require_digest(expected.digest)
        except (OSError, ValueError, PackageTreeChanged) as exc:
            raise CandidateStoreError("sealed candidate bytes changed") from exc
        return observed

    def _job_root(self, job_id: int) -> Path:
        return self.root / str(_job_id(job_id))

    def _snapshot_root(self, job_id: int, digest: str) -> Path:
        return self._job_root(job_id) / "snapshots" / require_candidate_digest(digest)

    def _owner_path(self, job_id: int) -> Path:
        job = _job_id(job_id)
        return self._locks_root / f"{job}.owner.json"

    @contextmanager
    def _job_lock(self, job_id: int) -> Iterator[Path]:
        job = _job_id(job_id)
        self.ensure()
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        directory = getattr(os, "O_DIRECTORY", 0)
        if not nofollow or not directory:
            raise CandidateStoreError("secure candidate job locking is unavailable")
        cloexec = getattr(os, "O_CLOEXEC", 0)
        root_fd: int | None = None
        locks_fd: int | None = None
        lock_fd: int | None = None
        try:
            root_fd = os.open(
                self.root,
                os.O_RDONLY | nofollow | directory | cloexec,
            )
            root_identity = _directory_identity(root_fd, self.root)
            locks_fd = os.open(
                _LOCKS_NAME,
                os.O_RDONLY | nofollow | directory | cloexec,
                dir_fd=root_fd,
            )
            locks_identity = _directory_identity(locks_fd, self._locks_root)
            path = self._locks_root / f"{job}.lock"
            lock_fd = os.open(
                path.name,
                os.O_RDWR | os.O_CREAT | nofollow | cloexec,
                0o600,
                dir_fd=locks_fd,
            )
            os.fchmod(lock_fd, 0o600)
            os.fsync(lock_fd)
            os.fsync(locks_fd)
            lock_identity = _lock_identity(os.fstat(lock_fd), path)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            _verify_job_lock(
                root_fd=root_fd,
                locks_fd=locks_fd,
                lock_fd=lock_fd,
                root_identity=root_identity,
                locks_identity=locks_identity,
                lock_identity=lock_identity,
                root=self.root,
                locks_root=self._locks_root,
                path=path,
            )
        except CandidateStoreError:
            _close_descriptors(lock_fd, locks_fd, root_fd)
            raise
        except OSError as exc:
            _close_descriptors(lock_fd, locks_fd, root_fd)
            raise CandidateStoreError("candidate job lock is unavailable") from exc
        failure: BaseException | None = None
        try:
            yield self._job_root(job)
            assert root_fd is not None and locks_fd is not None and lock_fd is not None
            _verify_job_lock(
                root_fd=root_fd,
                locks_fd=locks_fd,
                lock_fd=lock_fd,
                root_identity=root_identity,
                locks_identity=locks_identity,
                lock_identity=lock_identity,
                root=self.root,
                locks_root=self._locks_root,
                path=path,
            )
        except BaseException as exc:
            failure = exc
            raise
        finally:
            close_error = _close_descriptors(lock_fd, locks_fd, root_fd)
            if close_error is not None:
                if failure is not None:
                    failure.add_note(
                        f"candidate job lock descriptor close also failed: "
                        f"{close_error!r}"
                    )
                else:
                    raise CandidateStoreError(
                        "candidate job lock descriptor could not be closed"
                    ) from close_error


def _directory_identity(descriptor: int, path: Path) -> tuple[int, int]:
    try:
        metadata = os.fstat(descriptor)
    except OSError as exc:
        raise CandidateStoreError(
            f"candidate lock directory is unavailable: {path}"
        ) from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise CandidateStoreError(f"candidate lock path is not a directory: {path}")
    return metadata.st_dev, metadata.st_ino


def _lock_identity(metadata: os.stat_result, path: Path) -> tuple[int, int]:
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise CandidateStoreError(
            f"candidate job lock is not a private regular file: {path}"
        )
    return metadata.st_dev, metadata.st_ino


def _verify_job_lock(
    *,
    root_fd: int,
    locks_fd: int,
    lock_fd: int,
    root_identity: tuple[int, int],
    locks_identity: tuple[int, int],
    lock_identity: tuple[int, int],
    root: Path,
    locks_root: Path,
    path: Path,
) -> None:
    try:
        opened_root = os.fstat(root_fd)
        opened_locks = os.fstat(locks_fd)
        opened_lock = os.fstat(lock_fd)
        visible_root = root.lstat()
        visible_locks = os.stat(
            _LOCKS_NAME,
            dir_fd=root_fd,
            follow_symlinks=False,
        )
        visible_lock = os.stat(
            path.name,
            dir_fd=locks_fd,
            follow_symlinks=False,
        )
    except OSError as exc:
        raise CandidateStoreError("candidate job lock path is unavailable") from exc
    if (
        not stat.S_ISDIR(opened_root.st_mode)
        or (opened_root.st_dev, opened_root.st_ino) != root_identity
        or stat.S_ISLNK(visible_root.st_mode)
        or not stat.S_ISDIR(visible_root.st_mode)
        or (visible_root.st_dev, visible_root.st_ino) != root_identity
    ):
        raise CandidateStoreError("candidate store root changed while locked")
    if (
        not stat.S_ISDIR(opened_locks.st_mode)
        or (opened_locks.st_dev, opened_locks.st_ino) != locks_identity
        or stat.S_ISLNK(visible_locks.st_mode)
        or not stat.S_ISDIR(visible_locks.st_mode)
        or (visible_locks.st_dev, visible_locks.st_ino) != locks_identity
    ):
        raise CandidateStoreError(
            f"candidate lock directory changed while locked: {locks_root}"
        )
    if (
        not stat.S_ISREG(opened_lock.st_mode)
        or opened_lock.st_nlink != 1
        or (opened_lock.st_dev, opened_lock.st_ino) != lock_identity
        or not stat.S_ISREG(visible_lock.st_mode)
        or visible_lock.st_nlink != 1
        or (visible_lock.st_dev, visible_lock.st_ino) != lock_identity
    ):
        raise CandidateStoreError("candidate job lock changed while held")


def _close_descriptors(*descriptors: int | None) -> OSError | None:
    first_error: OSError | None = None
    for descriptor in descriptors:
        if descriptor is None:
            continue
        try:
            os.close(descriptor)
        except OSError as exc:
            if first_error is None:
                first_error = exc
    return first_error


def _materialize_tree(tree: PackageTree, destination: Path, *, readonly: bool) -> None:
    for entry in tree.entries:
        target = destination.joinpath(*entry.path.split("/"))
        # Seal directories only after every entry has been materialized.
        # Creating a nested file directly below a 0500 directory only happened
        # to work in root-run tests.
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _require_beneath(destination, target)
        mode = _file_mode(entry, readonly=readonly)
        _write_new_file(target, entry.data, mode=mode)
    if readonly:
        directories = sorted(
            (path for path in destination.rglob("*") if path.is_dir()),
            key=lambda path: len(path.parts),
            reverse=True,
        )
        for directory in directories:
            os.chmod(directory, 0o555)
        os.chmod(destination, 0o555)


def _file_mode(entry: PackageTreeEntry, *, readonly: bool) -> int:
    executable = entry.mode == EXECUTABLE_FILE_MODE
    if readonly:
        # Validation runs under a dedicated UID.  The snapshot is hidden by
        # its mount namespace and must remain readable after dropping host
        # privileges; the bind mount supplies the write prohibition.
        return 0o555 if executable else 0o444
    return 0o700 if executable else 0o600


def _manifest_bytes(seal: CandidateSeal) -> bytes:
    return (
        json.dumps(
            {
                "creator_epoch": seal.creator_epoch,
                "digest": seal.digest,
                "job_id": seal.job_id,
                "version": _MANIFEST_VERSION,
            },
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("ascii")
        + b"\n"
    )


def _review_bytes(review: CandidateReview) -> bytes:
    return (
        json.dumps(
            {
                "digest": review.digest,
                "effective_limits": review.effective_limits.as_dict(),
                "job_id": review.job_id,
                "reviewed_epoch": review.reviewed_epoch,
                "version": _REVIEW_VERSION,
            },
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("ascii")
        + b"\n"
    )


def _claim_bytes(scope: CandidateScope) -> bytes:
    return (
        json.dumps(
            {
                "claim_epoch": scope.claim_epoch,
                "job_id": scope.job_id,
                "version": _MANIFEST_VERSION,
            },
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("ascii")
        + b"\n"
    )


def _owner_bytes(*, job_id: int, package_id: int) -> bytes:
    payload = {
        "job_id": _job_id(job_id),
        "package_id": _package_id(package_id),
        "version": _OWNER_VERSION,
    }
    return (
        json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("ascii")
        + b"\n"
    )


def _bind_owner(path: Path, *, job_id: int, package_id: int) -> None:
    expected = _package_id(package_id)
    if _path_exists(path):
        observed = _read_owner(path, expected_job_id=job_id)
        if observed != expected:
            raise CandidateStoreError(
                "candidate job is already bound to another package"
            )
        _sync_file(path)
        _sync_directory(path.parent)
        return
    temporary = path.with_name(f".{path.name}.pending")
    if _path_exists(temporary):
        try:
            metadata = temporary.lstat()
        except OSError as exc:
            raise CandidateStoreError(
                "candidate owner pending file cannot be inspected"
            ) from exc
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
        ):
            raise CandidateStoreError(
                "candidate owner pending path is not a private plain file"
            )
        temporary.unlink()
        _sync_directory(path.parent)
    try:
        _write_new_file(
            temporary,
            _owner_bytes(job_id=job_id, package_id=expected),
            mode=0o600,
        )
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _require_owner(
    path: Path,
    *,
    job_id: int,
    expected_package_id: int,
) -> None:
    expected = _package_id(
        expected_package_id,
        label="expected_package_id",
    )
    if _read_owner(path, expected_job_id=job_id) != expected:
        raise CandidateStoreError("candidate job belongs to another package")


def _read_owner(path: Path, *, expected_job_id: int) -> int:
    if not _path_exists(path):
        raise CandidateStoreError("candidate package owner marker is missing")
    try:
        raw = _read_stable_plain_file(path, max_bytes=1024)
        value = json.loads(raw)
    except CandidateStoreError:
        raise
    except (ValueError, TypeError) as exc:
        raise CandidateStoreError(
            "candidate package owner marker is unreadable"
        ) from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"job_id", "package_id", "version"}
        or value.get("version") != _OWNER_VERSION
        or isinstance(value.get("job_id"), bool)
        or not isinstance(value.get("job_id"), int)
        or isinstance(value.get("package_id"), bool)
        or not isinstance(value.get("package_id"), int)
        or value.get("job_id") != expected_job_id
    ):
        raise CandidateStoreError("candidate package owner marker is malformed")
    package = _package_id(value["package_id"])
    if raw != _owner_bytes(job_id=expected_job_id, package_id=package):
        raise CandidateStoreError("candidate package owner marker is not canonical")
    return package


def _read_claim_epoch(path: Path, *, expected_job_id: int) -> int | None:
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise CandidateStoreError("candidate claim marker is not a plain file")
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
    except (OSError, ValueError, TypeError) as exc:
        raise CandidateStoreError("candidate claim marker is unreadable") from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"claim_epoch", "job_id", "version"}
        or value.get("version") != _MANIFEST_VERSION
        or isinstance(value.get("claim_epoch"), bool)
        or not isinstance(value.get("claim_epoch"), int)
        or isinstance(value.get("job_id"), bool)
        or not isinstance(value.get("job_id"), int)
    ):
        raise CandidateStoreError("candidate claim marker is malformed")
    if value["job_id"] != expected_job_id:
        raise CandidateStoreError("candidate claim marker belongs to another job")
    return _positive_int(value["claim_epoch"], label="claim_epoch")


def _read_reviewed_pointer(
    path: Path,
    *,
    allow_missing: bool = False,
) -> CandidateReview | None:
    if not path.exists() and not path.is_symlink():
        if allow_missing:
            return None
        raise CandidateStoreError("reviewed candidate pointer is missing")
    if path.is_symlink() or not path.is_file():
        raise CandidateStoreError("reviewed candidate pointer is not a plain file")
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError, TypeError) as exc:
        raise CandidateStoreError("reviewed candidate pointer is unreadable") from exc
    if (
        not isinstance(value, dict)
        or set(value)
        != {"digest", "effective_limits", "job_id", "reviewed_epoch", "version"}
        or value.get("version") != _REVIEW_VERSION
        or isinstance(value.get("job_id"), bool)
        or not isinstance(value.get("job_id"), int)
        or isinstance(value.get("reviewed_epoch"), bool)
        or not isinstance(value.get("reviewed_epoch"), int)
        or not isinstance(value.get("digest"), str)
    ):
        raise CandidateStoreError("reviewed candidate pointer is malformed")
    try:
        limits = normalize_limit_config(
            value["effective_limits"],
            label="reviewed effective limits",
        )
        seal = CandidateSeal(
            job_id=value["job_id"],
            digest=value["digest"],
            creator_epoch=value["reviewed_epoch"],
        )
    except (ValueError, TypeError) as exc:
        raise CandidateStoreError("reviewed candidate pointer is malformed") from exc
    return CandidateReview(seal=seal, effective_limits=limits)


def _unlink_pointer(path: Path) -> bool:
    if not path.exists() and not path.is_symlink():
        return False
    try:
        if path.is_symlink() or not path.is_file():
            raise CandidateStoreError("candidate pointer to remove is not a plain file")
        path.unlink()
    except FileNotFoundError:
        return False
    _sync_directory(path.parent)
    return True


def _read_manifest(path: Path) -> dict[str, object]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
    except (OSError, ValueError, TypeError) as exc:
        raise CandidateStoreError("candidate seal manifest is unreadable") from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"creator_epoch", "digest", "job_id", "version"}
        or value.get("version") != _MANIFEST_VERSION
        or isinstance(value.get("job_id"), bool)
        or not isinstance(value.get("job_id"), int)
        or isinstance(value.get("creator_epoch"), bool)
        or not isinstance(value.get("creator_epoch"), int)
        or not isinstance(value.get("digest"), str)
    ):
        raise CandidateStoreError("candidate seal manifest is malformed")
    return value


def _write_new_file(path: Path, data: bytes, *, mode: int) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, mode)
    try:
        view = memoryview(data)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise CandidateStoreError(f"could not write candidate file: {path}")
            view = view[written:]
        os.fchmod(descriptor, mode)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _read_stable_plain_file(path: Path, *, max_bytes: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise CandidateStoreError(f"candidate marker is unavailable: {path}") from exc
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size < 0
            or before.st_size > max_bytes
        ):
            raise CandidateStoreError(
                f"candidate marker is not a private plain file: {path}"
            )
        payload = bytearray()
        while len(payload) <= max_bytes:
            chunk = os.read(descriptor, max_bytes + 1 - len(payload))
            if not chunk:
                break
            payload.extend(chunk)
        after = os.fstat(descriptor)
    except CandidateStoreError:
        raise
    except OSError as exc:
        raise CandidateStoreError(f"candidate marker cannot be read: {path}") from exc
    finally:
        os.close(descriptor)
    if len(payload) > max_bytes or _file_fingerprint(after) != _file_fingerprint(
        before
    ):
        raise CandidateStoreError(f"candidate marker changed while reading: {path}")
    try:
        visible = path.lstat()
    except OSError as exc:
        raise CandidateStoreError(
            f"candidate marker path changed while reading: {path}"
        ) from exc
    if _file_fingerprint(visible) != _file_fingerprint(before):
        raise CandidateStoreError(
            f"candidate marker path changed while reading: {path}"
        )
    return bytes(payload)


def _file_fingerprint(metadata: os.stat_result) -> tuple[int, ...]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _replace_file(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.tmp-{uuid4().hex}")
    try:
        _write_new_file(temporary, data, mode=0o600)
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _sync_tree(root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_file():
            _sync_file(path)
    directories = [root, *(path for path in root.rglob("*") if path.is_dir())]
    for directory in sorted(
        directories, key=lambda item: len(item.parts), reverse=True
    ):
        _sync_directory(directory)


def _sync_file(path: Path) -> None:
    descriptor = os.open(
        path,
        os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_directory(path: Path) -> None:
    descriptor = os.open(
        path,
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _make_writable(root: Path) -> None:
    if root.is_symlink():
        raise CandidateStoreError(f"candidate store entry became a symlink: {root}")
    for path in root.rglob("*"):
        if path.is_symlink():
            raise CandidateStoreError(f"candidate store entry became a symlink: {path}")
        try:
            current = path.stat().st_mode
            os.chmod(
                path, current | stat.S_IWUSR | (stat.S_IXUSR if path.is_dir() else 0)
            )
        except FileNotFoundError:
            continue
    current = root.stat().st_mode
    os.chmod(root, current | stat.S_IWUSR | stat.S_IXUSR)


def _ensure_plain_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise CandidateStoreError(
            f"candidate store path is not a plain directory: {path}"
        )


def _path_exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _require_existing_plain_directory(path: Path, *, label: str) -> None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        raise CandidateStoreError(f"{label} is missing: {path}") from None
    except OSError as exc:
        raise CandidateStoreError(f"{label} is unavailable: {path}") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise CandidateStoreError(f"{label} is not a plain directory: {path}")


def _require_plain_descendant(root: Path, path: Path) -> None:
    _require_beneath(root, path)
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise CandidateStoreError(
                f"candidate store path contains a symlink: {current}"
            )


def _require_beneath(root: Path, path: Path) -> None:
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise CandidateStoreError("candidate path escapes its store") from exc


def _positive_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CandidateStoreError(f"{label} must be a positive integer")
    return value


def _job_id(value: object) -> int:
    try:
        return validate_signed_int32(value, label="job_id")
    except ValueError as exc:
        raise CandidateStoreError(str(exc)) from exc


def _package_id(value: object, *, label: str = "package_id") -> int:
    try:
        return validate_nonzero_signed_int32(value, label=label)
    except ValueError as exc:
        raise CandidateStoreError(str(exc)) from exc


def _absolute(path: str | Path) -> Path:
    return Path(os.path.abspath(os.fspath(Path(path).expanduser())))


__all__ = [
    "CandidateReview",
    "CandidateScope",
    "CandidateSeal",
    "CandidateStore",
    "CandidateStoreError",
]
