from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from typing import Iterator
from uuid import uuid4

from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_asset_lock import (
    PackageAssetLockError,
    package_asset_lock,
)
from webarchiver.site_ai.package_durability import (
    publish_directory_durably,
    sync_directory_durably,
    sync_directory_tree_durably,
)
from webarchiver.site_ai.package_layout import (
    PackageLayout,
    PackageLayoutError,
    nondefault_package_id,
    normalize_object_id,
    package_id,
)
from webarchiver.site_ai.package_repository import (
    PackageRepository,
    PreparedPackageCommit,
)
from webarchiver.site_ai.package_tree import PackageTree

_RELEASE_PROFILE = "site-ai-package-release-v1"
_POINTER_PROFILE = "site-ai-package-runtime-pointer-v1"
_RELEASE_MANIFEST = "release.json"
_COMPLETE_MARKER = "COMPLETE"
_METADATA_MAX_BYTES = 64 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_STAGING_NAME_RE = re.compile(r"(?P<package>-?[1-9][0-9]*)-[0-9a-f]{32}\Z")
_POINTER_TEMP_RE = re.compile(
    r"\.(?P<package>-?[1-9][0-9]*)\.json\.[0-9a-f]{32}\.tmp\Z"
)


class PackageReleaseError(RuntimeError):
    """A runtime release is incomplete, mutable, or inconsistent with Git."""


class PackageReleaseReadError(PackageReleaseError):
    """Runtime storage could not be read with a reliable, stable outcome."""


class RuntimePointerConflict(PackageReleaseError):
    """The active runtime pointer changed before a compare-and-swap."""


@dataclass(frozen=True, slots=True)
class PackageRelease:
    package_id: int
    root: Path
    source: Path
    commit_oid: str
    tree_oid: str
    digest: str


@dataclass(frozen=True, slots=True)
class RuntimeSnapshot:
    package_id: int
    source: Path
    digest: str
    commit_oid: str | None
    tree_oid: str | None


class PackageReleaseStore:
    """Materialize exact Git trees and switch small atomic runtime pointers."""

    def __init__(self, layout: PackageLayout, repository: PackageRepository) -> None:
        if repository.layout != layout:
            raise PackageReleaseError("repository and release store layouts differ")
        self.layout = layout
        self.repository = repository

    def materialize_prepared(self, prepared: PreparedPackageCommit) -> PackageRelease:
        return self.materialize(
            package_id=prepared.package_id,
            commit_oid=prepared.commit_oid,
            expected_digest=prepared.digest,
        )

    def materialize(
        self,
        *,
        package_id: object,
        commit_oid: object,
        expected_digest: object,
    ) -> PackageRelease:
        package = nondefault_package_id(package_id)
        commit = _object_id(commit_oid, label="release commit")
        digest = _sha256(expected_digest, label="expected release digest")
        self.repository.ensure()
        self.layout.ensure_directories()

        # The same per-package lock protects the Git/release boundary, pointer
        # swaps, deletion, and staging GC.  Keep the source-object read inside
        # that boundary so a standalone materializer is safe too, rather than
        # relying on every caller to provide an outer lock.
        with self._pointer_lock(package):
            tree_oid = self.repository.commit_tree_oid(commit)
            tree = self.repository.tree_for_commit(commit)
            if tree.digest != digest:
                raise PackageReleaseError(
                    "Git tree differs from the expected release digest"
                )
            return self._materialize_locked(
                package=package,
                commit=commit,
                digest=digest,
                tree_oid=tree_oid,
                tree=tree,
            )

    def _materialize_locked(
        self,
        *,
        package: int,
        commit: str,
        digest: str,
        tree_oid: str,
        tree: PackageTree,
    ) -> PackageRelease:
        final = self.layout.release(package, commit)
        if final.exists() or final.is_symlink():
            return self._recover_existing_release(
                package_id=package,
                commit_oid=commit,
                expected_digest=digest,
            )

        _ensure_plain_directory(self.layout.package_releases(package))
        staging = self.layout.staged_release(package, uuid4().hex)
        staging.mkdir(mode=0o700)
        try:
            source = staging / "source"
            source.mkdir(mode=0o700)
            _write_package_tree(source, tree)
            manifest = {
                "profile": _RELEASE_PROFILE,
                "package_id": package,
                "commit_oid": commit,
                "tree_oid": tree_oid,
                "candidate_digest": tree.digest,
            }
            manifest_bytes = _canonical_json(manifest)
            _write_new_file(
                staging / _RELEASE_MANIFEST,
                manifest_bytes,
                mode=0o444,
            )

            # All source and manifest bytes are durable before the final marker
            # makes this directory eligible for a runtime pointer.
            _make_tree_read_only(source)
            sync_directory_tree_durably(staging)
            _write_new_file(
                staging / _COMPLETE_MARKER,
                _complete_bytes(manifest_bytes),
                mode=0o444,
            )
            staging.chmod(0o555)
            sync_directory_tree_durably(staging)
            try:
                publish_directory_durably(staging, final)
            except SitePackageError:
                # If another materializer won the no-replace rename, our
                # private staging tree still exists. A post-rename durability
                # failure removes it, and must remain an error for recovery.
                if staging.exists() and final.is_dir() and not final.is_symlink():
                    existing = self._recover_existing_release(
                        package_id=package,
                        commit_oid=commit,
                        expected_digest=digest,
                    )
                    _remove_private_tree(staging)
                    return existing
                raise
            return self.verify_release(
                package_id=package,
                commit_oid=commit,
                expected_digest=digest,
            )
        except BaseException:
            if staging.exists() and not staging.is_symlink():
                _remove_private_tree(staging)
            raise

    def verify_release(
        self,
        *,
        package_id: object,
        commit_oid: object,
        expected_digest: object | None = None,
    ) -> PackageRelease:
        package = nondefault_package_id(package_id)
        commit = _object_id(commit_oid, label="release commit")
        root = self.layout.release(package, commit)
        _require_plain_directory(root, label="runtime release")

        manifest_bytes = _read_plain_file(root / _RELEASE_MANIFEST)
        try:
            manifest = json.loads(manifest_bytes)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PackageReleaseError("runtime release manifest is invalid") from exc
        expected_keys = {
            "profile",
            "package_id",
            "commit_oid",
            "tree_oid",
            "candidate_digest",
        }
        if not isinstance(manifest, dict) or set(manifest) != expected_keys:
            raise PackageReleaseError("runtime release manifest shape is invalid")
        if _canonical_json(manifest) != manifest_bytes:
            raise PackageReleaseError("runtime release manifest is not canonical")
        if (
            manifest.get("profile") != _RELEASE_PROFILE
            or manifest.get("package_id") != package
            or manifest.get("commit_oid") != commit
        ):
            raise PackageReleaseError("runtime release manifest identity is invalid")
        tree_oid = _object_id(manifest.get("tree_oid"), label="release tree")
        digest = _sha256(
            manifest.get("candidate_digest"),
            label="runtime release digest",
        )
        if expected_digest is not None and digest != _sha256(
            expected_digest,
            label="expected release digest",
        ):
            raise PackageReleaseError("runtime release digest does not match expected")
        if _read_plain_file(root / _COMPLETE_MARKER) != _complete_bytes(manifest_bytes):
            raise PackageReleaseError("runtime release complete marker is invalid")

        source = root / "source"
        _require_plain_directory(source, label="runtime release source")
        _require_read_only_tree(root)
        release_tree = PackageTree.capture(source)
        if release_tree.digest != digest:
            raise PackageReleaseError("runtime release source digest is invalid")
        if self.repository.commit_tree_oid(commit) != tree_oid:
            raise PackageReleaseError("runtime release commit tree is invalid")
        git_tree = self.repository.tree_for_commit(commit)
        if git_tree.entries != release_tree.entries or git_tree.digest != digest:
            raise PackageReleaseError("runtime release source differs from Git")
        return PackageRelease(
            package_id=package,
            root=root,
            source=source,
            commit_oid=commit,
            tree_oid=tree_oid,
            digest=digest,
        )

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
            )
            self._stabilize_pointer(verified)
        return _snapshot(verified)

    def _recover_existing_release(
        self,
        *,
        package_id: int,
        commit_oid: str,
        expected_digest: str,
    ) -> PackageRelease:
        root = self.layout.release(package_id, commit_oid)
        sync_directory_tree_durably(root)
        sync_directory_durably(root.parent)
        sync_directory_durably(root.parent.parent)
        return self.verify_release(
            package_id=package_id,
            commit_oid=commit_oid,
            expected_digest=expected_digest,
        )

    def _stabilize_pointer(self, release: PackageRelease) -> None:
        _sync_regular_file_durably(self.layout.pointer(release.package_id))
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
        normalized = package_id(package_id_value)
        if normalized == 0:
            root = self.layout.default_package_root
            _require_plain_directory(root, label="default package")
            tree = PackageTree.capture(root)
            return RuntimeSnapshot(
                package_id=0,
                source=root,
                digest=tree.digest,
                commit_oid=None,
                tree_oid=None,
            )

        first_bytes, pointer = self._read_pointer(normalized)
        commit = _object_id(pointer.get("commit_oid"), label="runtime pointer commit")
        accepted = self.repository.accepted_commit(normalized)
        if accepted != commit:
            raise PackageReleaseError("runtime pointer differs from accepted Git ref")
        release = self.verify_release(
            package_id=normalized,
            commit_oid=commit,
            expected_digest=pointer.get("candidate_digest"),
        )
        if not _pointer_matches_release(pointer, release):
            raise PackageReleaseError("runtime pointer metadata is inconsistent")
        try:
            second_bytes, _second = self._read_pointer(normalized)
        except FileNotFoundError:
            raise RuntimePointerConflict(
                "runtime pointer disappeared while opening a frame"
            ) from None
        if (
            second_bytes != first_bytes
            or self.repository.accepted_commit(normalized) != commit
        ):
            raise RuntimePointerConflict(
                "runtime pointer changed while opening a frame"
            )
        return _snapshot(release)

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
            sync_directory_durably(pointer.parent)
            return True

    def pointer_commit(self, package_id_value: object) -> str | None:
        package = nondefault_package_id(package_id_value)
        observed = self._read_pointer_or_none(package)
        return None if observed is None else str(observed["commit_oid"])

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
                sync_directory_durably(path.parent)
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
                sync_directory_durably(path.parent)
                removed_pointers.append(path.name)

        # Retry barriers are useful even when a previous call removed the
        # entry and then lost the fsync result.
        sync_directory_durably(self.layout.release_staging)
        sync_directory_durably(self.layout.pointers)
        sync_directory_durably(self.layout.releases)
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

    def discard_release(
        self,
        package_id_value: object,
        *,
        commit_oid: object,
    ) -> bool:
        """Delete an immutable release only when no runtime pointer names it."""

        package = nondefault_package_id(package_id_value)
        commit = _object_id(commit_oid, label="release commit")
        with self._pointer_lock(package):
            observed = self._read_pointer_or_none(package)
            if observed is not None and observed.get("commit_oid") == commit:
                raise RuntimePointerConflict(
                    "runtime release is still selected by the package pointer"
                )
            release = self.layout.release(package, commit)
            if not release.exists() and not release.is_symlink():
                return False
            _require_plain_directory(release, label="runtime release")
            _remove_private_tree(release)
            sync_directory_durably(release.parent)
            return True

    def discard_package(self, package_id_value: object) -> bool:
        """Remove all runtime material for a never-activated deleted package."""

        package = nondefault_package_id(package_id_value)
        with self._pointer_lock(package):
            if self._read_pointer_or_none(package) is not None:
                raise RuntimePointerConflict(
                    "package runtime pointer must be cleared before cleanup"
                )
            root = self.layout.package_releases(package)
            if not root.exists() and not root.is_symlink():
                return False
            _require_plain_directory(root, label="package release directory")
            _remove_private_tree(root)
            sync_directory_durably(root.parent)
            return True

    def _read_pointer(self, package: int) -> tuple[bytes, dict[str, object]]:
        path = self.layout.pointer(package)
        raw = _read_plain_file(path, allow_missing=True)
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PackageReleaseError("runtime pointer is invalid") from exc
        expected_keys = {
            "profile",
            "package_id",
            "commit_oid",
            "tree_oid",
            "candidate_digest",
            "release",
        }
        if (
            not isinstance(payload, dict)
            or set(payload) != expected_keys
            or _canonical_json(payload) != raw
            or payload.get("profile") != _POINTER_PROFILE
            or payload.get("package_id") != package
        ):
            raise PackageReleaseError("runtime pointer shape is invalid")
        commit = _object_id(payload.get("commit_oid"), label="runtime pointer commit")
        _object_id(payload.get("tree_oid"), label="runtime pointer tree")
        _sha256(payload.get("candidate_digest"), label="runtime pointer digest")
        expected_relative = (
            self.layout.release(package, commit)
            .relative_to(self.layout.runtime)
            .as_posix()
        )
        if payload.get("release") != expected_relative:
            raise PackageReleaseError("runtime pointer release path is invalid")
        return raw, payload

    def _read_pointer_or_none(self, package: int) -> dict[str, object] | None:
        try:
            _raw, payload = self._read_pointer(package)
        except FileNotFoundError:
            return None
        return payload

    @contextmanager
    def _pointer_lock(self, package: int) -> Iterator[None]:
        try:
            with package_asset_lock(self.layout, package) as lease:
                yield
                lease.validate()
        except PackageAssetLockError as exc:
            raise PackageReleaseError("runtime pointer lock is unavailable") from exc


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


def _require_read_only_tree(root: Path) -> None:
    try:
        paths = (root, *root.rglob("*"))
    except OSError as exc:
        raise PackageReleaseReadError(
            "runtime release tree cannot be enumerated"
        ) from exc
    for path in paths:
        try:
            metadata = path.lstat()
        except OSError as exc:
            raise PackageReleaseReadError(
                "runtime release entry cannot be inspected"
            ) from exc
        if stat.S_ISLNK(metadata.st_mode):
            raise PackageReleaseError(f"runtime release contains a symlink: {path}")
        relative = path.relative_to(root)
        parts = relative.parts
        if parts and parts[0] not in {
            "source",
            _RELEASE_MANIFEST,
            _COMPLETE_MARKER,
        }:
            raise PackageReleaseError("runtime release contains an unknown entry")
        if len(parts) > 1 and parts[0] != "source":
            raise PackageReleaseError("runtime release metadata is not a file")
        mode = stat.S_IMODE(metadata.st_mode)
        if stat.S_ISDIR(metadata.st_mode):
            if parts and parts[0] != "source":
                raise PackageReleaseError("runtime release metadata is not a file")
            if mode != 0o555:
                raise PackageReleaseError(
                    "runtime release directory permissions are not canonical"
                )
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise PackageReleaseError(
                f"runtime release contains a special entry: {path}"
            )
        expected_modes = {0o444, 0o555} if parts[:1] == ("source",) else {0o444}
        if mode not in expected_modes:
            raise PackageReleaseError(
                "runtime release file permissions are not canonical"
            )


def _read_plain_file(path: Path, *, allow_missing: bool = False) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        if allow_missing:
            raise
        raise PackageReleaseError(f"runtime metadata is missing: {path}") from None
    except OSError as exc:
        raise PackageReleaseReadError(
            f"runtime metadata is unavailable: {path}"
        ) from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise PackageReleaseError(f"runtime metadata is not a regular file: {path}")
        if before.st_size > _METADATA_MAX_BYTES:
            raise PackageReleaseError(f"runtime metadata is too large: {path}")
        chunks: list[bytes] = []
        remaining = _METADATA_MAX_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        after = os.fstat(descriptor)
    except PackageReleaseError:
        raise
    except OSError as exc:
        raise PackageReleaseReadError(
            f"runtime metadata cannot be read: {path}"
        ) from exc
    finally:
        os.close(descriptor)
    if len(payload) > _METADATA_MAX_BYTES:
        raise PackageReleaseError(f"runtime metadata is too large: {path}")
    if (
        _metadata_fingerprint(after) != _metadata_fingerprint(before)
        or len(payload) != before.st_size
    ):
        raise PackageReleaseReadError(
            f"runtime metadata changed while reading: {path}"
        )
    return payload


def _metadata_fingerprint(metadata: os.stat_result) -> tuple[int, ...]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _sync_regular_file_durably(path: Path) -> None:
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
    sync_directory_durably(path.parent)


def _replace_file_durably(path: Path, payload: bytes) -> None:
    _ensure_plain_directory(path.parent)
    if path.exists() or path.is_symlink():
        metadata = path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
            raise PackageReleaseError("runtime pointer is not a regular file")
    temporary = path.parent / f".{path.name}.{uuid4().hex}.tmp"
    try:
        _write_new_file(temporary, payload, mode=0o444)
        os.replace(temporary, path)
        sync_directory_durably(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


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


def _canonical_json(payload: dict[str, object]) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _complete_bytes(manifest_bytes: bytes) -> bytes:
    return (hashlib.sha256(manifest_bytes).hexdigest() + "\n").encode("ascii")


def _object_id(value: object, *, label: str) -> str:
    try:
        return normalize_object_id(value)
    except PackageLayoutError as exc:
        raise PackageReleaseError(f"{label} is invalid") from exc


def _sha256(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise PackageReleaseError(f"{label} is invalid")
    return value


def _require_plain_directory(path: Path, *, label: str) -> None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        raise PackageReleaseError(f"{label} is missing: {path}") from None
    except OSError as exc:
        raise PackageReleaseReadError(f"{label} is unavailable: {path}") from exc
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise PackageReleaseError(f"{label} is not a plain directory: {path}")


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


__all__ = [
    "PackageRelease",
    "PackageReleaseError",
    "PackageReleaseReadError",
    "PackageReleaseStore",
    "RuntimePointerConflict",
    "RuntimeSnapshot",
]
