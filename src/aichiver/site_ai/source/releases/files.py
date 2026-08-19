"""Durable release-file primitives and runtime-storage inventory."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4

from aichiver.site_ai.package.layout import PackageLayout, nondefault_package_id
from aichiver.site_ai.package.tree import PackageTree
from aichiver.site_ai.source.contracts import PackageReleaseError
from aichiver.site_ai.source.release_integrity import (
    COMPLETE_MARKER as _COMPLETE_MARKER,
    DEFAULT_DEPLOYMENT_PROFILE as _DEFAULT_DEPLOYMENT_PROFILE,
    DEFAULT_POINTER_PROFILE as _DEFAULT_POINTER_PROFILE,
    POINTER_PROFILE as _POINTER_PROFILE,
    RELEASE_MANIFEST as _RELEASE_MANIFEST,
    RELEASE_PROFILE as _RELEASE_PROFILE,
    canonical_json as _canonical_json,
    complete_bytes as _complete_bytes,
    metadata_fingerprint as _metadata_fingerprint,
    object_id as _object_id,
    read_plain_file as _read_plain_file,
    require_plain_directory as _require_plain_directory,
    require_read_only_release_tree as _require_read_only_tree,
    sha256_digest as _sha256,
)

_STAGING_NAME_RE = re.compile(r"(?P<package>-?[1-9][0-9]*)-[0-9a-f]{32}\Z")
_POINTER_TEMP_RE = re.compile(
    r"\.(?P<package>-?[1-9][0-9]*)\.json\.[0-9a-f]{32}\.tmp\Z"
)


@dataclass(frozen=True, slots=True)
class _Durability:
    publish_directory: Callable[[Path, Path], None]
    sync_directory: Callable[[Path], None]
    sync_directory_tree: Callable[[Path], None]


class _ReleaseFilesMixin:
    layout: PackageLayout
    _durability: _Durability

    def release_commits(self, package_id_value: object) -> tuple[str, ...]:
        """List immutable releases without trusting directory entry names."""

        package = nondefault_package_id(package_id_value)
        root = self.layout.package_releases(package)
        if not root.exists() and not root.is_symlink():
            return ()
        _require_plain_directory(root, label="package release directory")
        try:
            children = tuple(root.iterdir())
        except OSError as exc:
            raise PackageReleaseError(
                "package release directory cannot be listed"
            ) from exc
        commits: list[str] = []
        for child in children:
            commit = _object_id(child.name, label="release directory")
            _require_plain_directory(child, label="runtime release")
            commits.append(commit)
        return tuple(sorted(commits))

    def runtime_package_ids(self) -> tuple[int, ...]:
        """List every non-default package represented in runtime storage."""

        self.layout.ensure_directories()
        packages: set[int] = set()
        try:
            release_roots = tuple(self.layout.releases.iterdir())
            pointers = tuple(self.layout.pointers.iterdir())
        except OSError as exc:
            raise PackageReleaseError("runtime storage cannot be listed") from exc
        for root in release_roots:
            package = nondefault_package_id(root.name)
            _require_plain_directory(root, label="package release directory")
            packages.add(package)
        for pointer in pointers:
            if _POINTER_TEMP_RE.fullmatch(pointer.name):
                continue
            if pointer.suffix != ".json":
                raise PackageReleaseError("runtime pointer filename is invalid")
            package = nondefault_package_id(pointer.stem)
            try:
                metadata = pointer.lstat()
            except OSError as exc:
                raise PackageReleaseError("runtime pointer is unavailable") from exc
            if not stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
                raise PackageReleaseError("runtime pointer is not a plain file")
            packages.add(package)
        return tuple(sorted(packages))

    def transient_package_ids(self) -> tuple[int, ...]:
        """List package owners of strictly named runtime crash leftovers."""

        staged, pointers = self._transient_entries()
        packages = {
            nondefault_package_id(match.group("package"))
            for path in staged
            if (match := _STAGING_NAME_RE.fullmatch(path.name)) is not None
        }
        packages.update(
            nondefault_package_id(match.group("package"))
            for path in pointers
            if (match := _POINTER_TEMP_RE.fullmatch(path.name)) is not None
        )
        return tuple(sorted(packages))

    def cleanup_transients(
        self,
        package_id_value: object,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Remove one package's crash leftovers under its outer asset lock.

        Materialization and pointer replacement hold the same per-package
        lock. The caller additionally owns the package asset lock and has made
        a fresh database proof, so a matching temporary can only be an
        unreachable crash artifact.
        """

        package_id = nondefault_package_id(package_id_value)
        staged, pointers = self._transient_entries()

        removed_staging: list[str] = []
        for path in staged:
            match = _STAGING_NAME_RE.fullmatch(path.name)
            if match is None:
                raise PackageReleaseError("runtime staging name is invalid")
            package = nondefault_package_id(match.group("package"))
            if package != package_id:
                continue
            with self._pointer_lock(package):
                if not path.exists() and not path.is_symlink():
                    continue
                _require_plain_directory(path, label="runtime staging directory")
                _remove_private_tree(path)
                self._durability.sync_directory(path.parent)
                removed_staging.append(path.name)

        removed_pointers: list[str] = []
        for path in pointers:
            match = _POINTER_TEMP_RE.fullmatch(path.name)
            if match is None:
                continue
            package = nondefault_package_id(match.group("package"))
            if package != package_id:
                continue
            with self._pointer_lock(package):
                if not path.exists() and not path.is_symlink():
                    continue
                metadata = path.lstat()
                if not stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
                    raise PackageReleaseError(
                        "runtime pointer temporary is not a plain file"
                    )
                path.unlink()
                self._durability.sync_directory(path.parent)
                removed_pointers.append(path.name)

        # Retry barriers are useful even when a previous call removed the
        # entry and then lost the fsync result.
        durability = self._durability
        durability.sync_directory(self.layout.release_staging)
        durability.sync_directory(self.layout.pointers)
        durability.sync_directory(self.layout.releases)
        return tuple(sorted(removed_staging)), tuple(sorted(removed_pointers))

    def _transient_entries(self) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
        self.layout.ensure_directories()
        try:
            staged = tuple(self.layout.release_staging.iterdir())
            pointers = tuple(self.layout.pointers.iterdir())
        except OSError as exc:
            raise PackageReleaseError(
                "runtime transient storage cannot be listed"
            ) from exc
        for path in staged:
            if _STAGING_NAME_RE.fullmatch(path.name) is None:
                raise PackageReleaseError("runtime staging name is invalid")
        return staged, pointers


def _write_package_tree(root: Path, tree: PackageTree) -> None:
    for entry in tree.entries:
        target = root.joinpath(*entry.path.split("/"))
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _write_new_file(
            target,
            entry.data,
            mode=0o555 if entry.executable else 0o444,
        )


def _write_new_file(path: Path, payload: bytes, *, mode: int) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        view = memoryview(payload)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short package release write")
            view = view[written:]
        os.fchmod(descriptor, mode)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _make_tree_read_only(root: Path) -> None:
    directories = [path for path in root.rglob("*") if path.is_dir()]
    for directory in sorted(
        directories, key=lambda path: len(path.parts), reverse=True
    ):
        directory.chmod(0o555)
    root.chmod(0o555)


def _sync_regular_file_durably(path: Path, durability: _Durability) -> None:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise PackageReleaseError(f"runtime pointer is unavailable: {path}") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise PackageReleaseError("runtime pointer is not a regular file")
        os.fsync(descriptor)
        after = os.fstat(descriptor)
    except PackageReleaseError:
        raise
    except OSError as exc:
        raise PackageReleaseError("runtime pointer cannot be synchronized") from exc
    finally:
        os.close(descriptor)
    if _metadata_fingerprint(after) != _metadata_fingerprint(before):
        raise PackageReleaseError("runtime pointer changed while being synchronized")
    durability.sync_directory(path.parent)


def _replace_file_durably(
    path: Path,
    payload: bytes,
    durability: _Durability,
) -> None:
    _ensure_plain_directory(path.parent)
    if path.exists() or path.is_symlink():
        metadata = path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
            raise PackageReleaseError("runtime pointer is not a regular file")
    temporary = path.parent / f".{path.name}.{uuid4().hex}.tmp"
    try:
        _write_new_file(temporary, payload, mode=0o444)
        os.replace(temporary, path)
        durability.sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _ensure_plain_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _require_plain_directory(path, label="package release directory")


def _remove_private_tree(path: Path) -> None:
    for directory, _subdirectories, _files in os.walk(path, topdown=False):
        try:
            Path(directory).chmod(0o700)
        except FileNotFoundError:
            pass
    shutil.rmtree(path, ignore_errors=False)
