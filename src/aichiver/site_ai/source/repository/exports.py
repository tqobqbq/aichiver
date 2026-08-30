"""Exact commit export without a second package-tree identity."""

from __future__ import annotations

import os
from pathlib import Path
from pathlib import PurePosixPath
import shutil
import stat
from uuid import uuid4

from aichiver.site_ai.package.durability import (
    publish_directory_durably,
    sync_directory_durably,
    sync_directory_tree_durably,
)
from aichiver.site_ai.package.errors import SitePackageError

from .errors import PackageRepositoryError
from .lock import repository_operation_lock
from .models import CommitExport
from .oid import normalize_object_id


class _RepositoryExportsMixin:
    def export_commit(
        self,
        commit_oid: object,
        destination: str | Path,
    ) -> CommitExport:
        """Atomically export one exact commit into a new immutable directory."""

        commit = normalize_object_id(commit_oid)
        final = Path(destination).expanduser().absolute()
        parent = final.parent
        if final.exists() or final.is_symlink():
            raise PackageRepositoryError("commit export destination already exists")
        if not parent.is_dir() or parent.is_symlink():
            raise PackageRepositoryError("commit export parent is unavailable")
        staging = parent / f".{final.name}.{uuid4().hex}.staging"
        self.layout.ensure_directories()
        try:
            staging.mkdir(mode=0o700)
        except OSError as exc:
            raise PackageRepositoryError(
                "commit export staging could not be created"
            ) from exc
        published = False
        try:
            with repository_operation_lock(self.layout, exclusive=False):
                self._require_commit_locked(commit)
                entries = self._export_entries_locked(commit)
                for relative, executable, blob_oid in entries:
                    target = staging.joinpath(*PurePosixPath(relative).parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    payload = self._git("cat-file", "blob", blob_oid).stdout
                    try:
                        with target.open("xb") as stream:
                            stream.write(payload)
                    except OSError as exc:
                        raise PackageRepositoryError(
                            "Git export file could not be created"
                        ) from exc
                    target.chmod(0o755 if executable else 0o644)
            _make_export_read_only(staging)
            descriptor = _open_export_directory(staging)
            try:
                staged_identity = _descriptor_identity(descriptor)
                try:
                    publish_directory_durably(staging, final)
                except SitePackageError as exc:
                    # Keep the staging inode open across publish: an attacker or
                    # race cannot recycle its inode for a replacement final while
                    # ACK-unknown recovery compares identities.
                    staging_moved = not staging.exists() and not staging.is_symlink()
                    if (
                        staging_moved
                        and _plain_directory_identity(final) == staged_identity
                        and _descriptor_identity(descriptor) == staged_identity
                    ):
                        try:
                            sync_directory_tree_durably(final)
                            sync_directory_durably(final.parent)
                        except SitePackageError as recovery_error:
                            raise PackageRepositoryError(
                                "commit export publication outcome is unknown"
                            ) from recovery_error
                        published = True
                    elif staging_moved:
                        # The no-replace rename may have succeeded before its
                        # durability acknowledgement was lost.  Once the source
                        # name vanished, a different actor can replace the final
                        # name; identity mismatch is therefore indeterminate,
                        # never evidence that publication did not happen.
                        raise PackageRepositoryError(
                            "commit export publication outcome is unknown"
                        ) from exc
                    else:
                        raise PackageRepositoryError(
                            "commit export could not be published durably"
                        ) from exc
                else:
                    published = True
            finally:
                os.close(descriptor)
        except BaseException:
            if staging.is_dir() and not staging.is_symlink():
                _make_export_writable(staging)
                shutil.rmtree(staging)
            raise
        if not published:
            raise PackageRepositoryError("commit export publication did not complete")
        return CommitExport(commit_oid=commit, source=final)

    def _export_entries_locked(
        self,
        commit: str,
    ) -> tuple[tuple[str, bool, str], ...]:
        listing = self._git("ls-tree", "-r", "-z", "--full-tree", commit).stdout
        if listing and not listing.endswith(b"\0"):
            raise PackageRepositoryError("Git export metadata is malformed")
        entries: list[tuple[str, bool, str]] = []
        for record in listing[:-1].split(b"\0") if listing else ():
            try:
                metadata, raw_path = record.split(b"\t", 1)
                mode, kind, raw_oid = metadata.split(b" ")
                relative = raw_path.decode("utf-8")
                oid = normalize_object_id(raw_oid.decode("ascii"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise PackageRepositoryError(
                    "Git export metadata is malformed"
                ) from exc
            if kind != b"blob" or mode not in {b"100644", b"100755"}:
                raise PackageRepositoryError(
                    "Git export contains a symlink, gitlink, or special entry"
                )
            _require_export_path(relative)
            entries.append((relative, mode == b"100755", oid))
        return tuple(entries)


def _make_export_read_only(root: Path) -> None:
    for directory, names, files in os.walk(root, topdown=False, followlinks=False):
        base = Path(directory)
        for name in files:
            path = base / name
            metadata = path.lstat()
            if stat.S_ISLNK(metadata.st_mode):
                raise PackageRepositoryError("Git export contains a symlink")
            if not stat.S_ISREG(metadata.st_mode):
                raise PackageRepositoryError("Git export contains a special file")
            path.chmod(0o555 if metadata.st_mode & 0o111 else 0o444)
        for name in names:
            path = base / name
            metadata = path.lstat()
            if stat.S_ISLNK(metadata.st_mode):
                raise PackageRepositoryError("Git export contains a symlink")
            if not stat.S_ISDIR(metadata.st_mode):
                raise PackageRepositoryError("Git export contains a special entry")
            path.chmod(0o555)
    root.chmod(0o555)


def _make_export_writable(root: Path) -> None:
    for directory, names, files in os.walk(root, topdown=False, followlinks=False):
        base = Path(directory)
        for name in files:
            path = base / name
            if not path.is_symlink():
                path.chmod(0o600)
        for name in names:
            path = base / name
            if not path.is_symlink():
                path.chmod(0o700)
        base.chmod(0o700)


def _plain_directory_identity(path: Path) -> tuple[int, int] | None:
    try:
        metadata = path.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        return None
    return metadata.st_dev, metadata.st_ino


def _open_export_directory(path: Path) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        return os.open(path, flags)
    except OSError as exc:
        raise PackageRepositoryError("commit export staging cannot be opened") from exc


def _descriptor_identity(descriptor: int) -> tuple[int, int]:
    try:
        metadata = os.fstat(descriptor)
    except OSError as exc:
        raise PackageRepositoryError("commit export staging cannot be verified") from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise PackageRepositoryError("commit export staging is not a directory")
    return metadata.st_dev, metadata.st_ino


def _require_export_path(value: str) -> None:
    path = PurePosixPath(value)
    if (
        not value
        or "\\" in value
        or path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise PackageRepositoryError("Git export path is not canonical UTF-8")


__all__ = []
