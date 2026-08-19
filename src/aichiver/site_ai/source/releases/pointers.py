"""Runtime current-pointer validation, CAS, and locking."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
import stat
from typing import Iterator

from aichiver.site_ai.package.asset_lock import (
    PackageAssetLockError,
    package_asset_lock,
)
from aichiver.site_ai.package.layout import (
    PackageLayout,
    nondefault_package_id,
)
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.source.contracts import (
    AcceptedSource,
    PackageReleaseError,
    RuntimePointerConflict,
    RuntimeSnapshot,
)
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.release_integrity import (
    read_default_pointer,
    read_runtime_pointer,
    verify_default_deployment,
)

from .files import (
    _POINTER_PROFILE,
    _Durability,
    _canonical_json,
    _object_id,
    _sync_regular_file_durably,
    _replace_file_durably,
)
from .models import PackageRelease


class _RuntimePointersMixin:
    layout: PackageLayout
    repository: PackageRepository
    _durability: _Durability

    def activate(
        self,
        release: PackageRelease,
        *,
        expected_current: str | None,
    ) -> RuntimeSnapshot:
        if expected_current is not None:
            expected_current = _object_id(
                expected_current,
                label="expected runtime commit",
            )

        with self._pointer_lock(release.package_id):
            verified = self.verify_release(
                package_id=release.package_id,
                commit_oid=release.commit_oid,
                expected_digest=release.digest,
            )
            if (
                self.repository.accepted_commit(verified.package_id)
                != verified.commit_oid
            ):
                raise PackageReleaseError(
                    "runtime pointer cannot advance before the accepted Git ref"
                )
            observed = self._read_pointer_or_none(verified.package_id)
            if observed is not None and _pointer_matches_release(observed, verified):
                self._stabilize_pointer(verified)
                return _snapshot(verified)
            observed_commit = (
                str(observed["commit_oid"]) if observed is not None else None
            )
            if observed_commit != expected_current:
                raise RuntimePointerConflict(
                    "runtime pointer changed before compare-and-swap"
                )
            payload = _pointer_payload(self.layout, verified)
            _replace_file_durably(
                self.layout.pointer(verified.package_id),
                _canonical_json(payload),
                self._durability,
            )
            self._stabilize_pointer(verified)
        return _snapshot(verified)

    def _stabilize_pointer(self, release: PackageRelease) -> None:
        _sync_regular_file_durably(
            self.layout.pointer(release.package_id),
            self._durability,
        )
        _raw, pointer = self._read_pointer(release.package_id)
        if not _pointer_matches_release(pointer, release):
            raise RuntimePointerConflict(
                "runtime pointer changed during durability recovery"
            )
        if self.repository.accepted_commit(release.package_id) != release.commit_oid:
            raise PackageReleaseError(
                "runtime pointer differs from the accepted Git ref"
            )

    def current(self, package_id_value: object) -> RuntimeSnapshot:
        return CurrentReleaseReader(
            self.layout,
            _RepositoryAcceptedSources(self.repository),
        ).current(package_id_value)

    def clear_pointer(
        self,
        package_id_value: object,
        *,
        expected_commit: object,
    ) -> bool:
        package = nondefault_package_id(package_id_value)
        expected = _object_id(expected_commit, label="expected runtime commit")
        with self._pointer_lock(package):
            observed = self._read_pointer_or_none(package)
            if observed is None:
                return False
            if observed.get("commit_oid") != expected:
                raise RuntimePointerConflict("runtime pointer changed before deletion")
            pointer = self.layout.pointer(package)
            pointer.unlink()
            self._durability.sync_directory(pointer.parent)
            return True

    def pointer_commit(self, package_id_value: object) -> str | None:
        package = nondefault_package_id(package_id_value)
        observed = self._read_pointer_or_none(package)
        return None if observed is None else str(observed["commit_oid"])

    def _read_pointer(self, package: int) -> tuple[bytes, dict[str, object]]:
        return read_runtime_pointer(self.layout, package)

    def _read_pointer_or_none(self, package: int) -> dict[str, object] | None:
        try:
            _raw, payload = self._read_pointer(package)
        except FileNotFoundError:
            return None
        return payload

    def _current_default(self) -> RuntimeSnapshot:
        return CurrentReleaseReader(
            self.layout,
            _RepositoryAcceptedSources(self.repository),
        ).current(0)

    def _verify_default_deployment(self, digest: str) -> RuntimeSnapshot:
        return verify_default_deployment(self.layout, digest)

    def _read_default_pointer(self) -> tuple[bytes, dict[str, object]]:
        return read_default_pointer(self.layout)

    @contextmanager
    def _default_deployment_lock(self) -> Iterator[None]:
        root = self.layout.default_deployment_root
        path = self.layout.default_deployment_lock
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        directory = getattr(os, "O_DIRECTORY", 0)
        if not nofollow or not directory:
            raise PackageReleaseError(
                "secure Package 0 deployment locking is unavailable"
            )
        cloexec = getattr(os, "O_CLOEXEC", 0)
        root_fd: int | None = None
        lock_fd: int | None = None
        try:
            root_fd = os.open(root, os.O_RDONLY | directory | nofollow | cloexec)
            lock_fd = os.open(
                path.name,
                os.O_RDWR | os.O_CREAT | nofollow | cloexec,
                0o600,
                dir_fd=root_fd,
            )
            opened = os.fstat(lock_fd)
            if not stat.S_ISREG(opened.st_mode):
                raise PackageReleaseError(
                    "Package 0 deployment lock is not a regular file"
                )
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            visible = os.stat(path.name, dir_fd=root_fd, follow_symlinks=False)
            if (visible.st_dev, visible.st_ino) != (opened.st_dev, opened.st_ino):
                raise PackageReleaseError("Package 0 deployment lock changed")
            yield
            visible = os.stat(path.name, dir_fd=root_fd, follow_symlinks=False)
            if (visible.st_dev, visible.st_ino) != (opened.st_dev, opened.st_ino):
                raise PackageReleaseError("Package 0 deployment lock changed")
        except PackageReleaseError:
            raise
        except OSError as exc:
            raise PackageReleaseError(
                "Package 0 deployment lock is unavailable"
            ) from exc
        finally:
            if lock_fd is not None:
                os.close(lock_fd)
            if root_fd is not None:
                os.close(root_fd)

    @contextmanager
    def _pointer_lock(self, package: int) -> Iterator[None]:
        try:
            with package_asset_lock(self.layout, package) as lease:
                yield
                lease.validate()
        except PackageAssetLockError as exc:
            raise PackageReleaseError("runtime pointer lock is unavailable") from exc


class _RepositoryAcceptedSources:
    __slots__ = ("__repository",)

    def __init__(self, repository: PackageRepository) -> None:
        self.__repository = repository

    def accepted(self, package_id: object) -> AcceptedSource | None:
        commit = self.__repository.accepted_commit(package_id)
        if commit is None:
            return None
        return AcceptedSource(
            package_id=nondefault_package_id(package_id),
            commit_oid=commit,
            tree_oid=self.__repository.commit_tree_oid(commit),
        )


def _pointer_payload(
    layout: PackageLayout,
    release: PackageRelease,
) -> dict[str, object]:
    return {
        "profile": _POINTER_PROFILE,
        "package_id": release.package_id,
        "commit_oid": release.commit_oid,
        "tree_oid": release.tree_oid,
        "candidate_digest": release.digest,
        "release": release.root.relative_to(layout.runtime).as_posix(),
    }


def _pointer_matches_release(
    pointer: dict[str, object],
    release: PackageRelease,
) -> bool:
    return (
        pointer.get("package_id") == release.package_id
        and pointer.get("commit_oid") == release.commit_oid
        and pointer.get("tree_oid") == release.tree_oid
        and pointer.get("candidate_digest") == release.digest
    )


def _snapshot(release: PackageRelease) -> RuntimeSnapshot:
    return RuntimeSnapshot(
        package_id=release.package_id,
        source=release.source,
        digest=release.digest,
        commit_oid=release.commit_oid,
        tree_oid=release.tree_oid,
    )
