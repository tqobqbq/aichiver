from __future__ import annotations

import ctypes
import errno
import os
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from webarchiver.site_ai.errors import SitePackageError


_CLOEXEC = getattr(os, "O_CLOEXEC", None)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", None)
_DIRECTORY = getattr(os, "O_DIRECTORY", None)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_RENAME_NOREPLACE = 1
_LIBC = ctypes.CDLL(None, use_errno=True)
_SECURE_FD_PLATFORM_AVAILABLE = (
    os.name == "posix"
    and _CLOEXEC is not None
    and _NOFOLLOW is not None
    and _DIRECTORY is not None
    and os.open in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
    and os.scandir in os.supports_fd
)


@dataclass(frozen=True, slots=True)
class _Identity:
    device: int
    inode: int
    mode: int

    @classmethod
    def from_stat(cls, value: os.stat_result) -> _Identity:
        return cls(value.st_dev, value.st_ino, value.st_mode)


@dataclass(frozen=True, slots=True)
class _Fingerprint:
    identity: _Identity
    links: int
    size: int
    modified_ns: int
    changed_ns: int

    @classmethod
    def from_stat(cls, value: os.stat_result) -> _Fingerprint:
        return cls(
            identity=_Identity.from_stat(value),
            links=value.st_nlink,
            size=value.st_size,
            modified_ns=value.st_mtime_ns,
            changed_ns=value.st_ctime_ns,
        )


@dataclass(frozen=True, slots=True)
class _AnchoredDirectory:
    path: Path
    descriptor: int
    identity: _Identity
    anchor_path: Path
    anchor_descriptor: int
    anchor_identity: _Identity
    label: str


def publish_directory_durably(
    source: Path,
    target: Path,
    *,
    manifest_bytes: bytes | None = None,
) -> None:
    """Publish one private tree through a single fd-anchored, no-replace path."""

    _require_secure_platform()
    source, target = _publication_paths(source, target)
    with ExitStack() as stack:
        source_parent = stack.enter_context(
            _opened_anchored_directory(source.parent, label="source parent")
        )
        target_parent = stack.enter_context(
            _opened_anchored_directory(target.parent, label="target parent")
        )
        source_fd, source_identity = stack.enter_context(
            _opened_directory_at(
                source_parent.descriptor,
                source.name,
                display=source,
                label="staging directory",
            )
        )
        if len(
            {
                source_parent.identity.device,
                target_parent.identity.device,
                source_identity.device,
            }
        ) != 1:
            raise SitePackageError(
                "site package staging and target must be on the same filesystem"
            )
        _require_missing_entry(target_parent.descriptor, target.name, display=target)
        if manifest_bytes is not None:
            _write_new_regular_file(
                source_fd,
                "manifest.json",
                manifest_bytes,
                display=source / "manifest.json",
            )

        synced_source = _sync_directory_tree_fd(source_fd, source)
        _require_entry_fingerprint(
            source_parent.descriptor,
            source.name,
            synced_source,
            display=source,
        )
        _require_visible_anchored_directory(source_parent)
        _require_visible_anchored_directory(target_parent)

        try:
            _renameat2_noreplace(
                source_parent.descriptor,
                source.name,
                target_parent.descriptor,
                target.name,
            )
        except OSError as exc:
            if exc.errno in {errno.EEXIST, errno.ENOTEMPTY}:
                raise SitePackageError(
                    f"site package target already exists: {target}"
                ) from exc
            raise SitePackageError(
                f"atomic no-replace site package rename failed: {exc}"
            ) from exc

        published = _fingerprint_fd(source_fd, display=target)
        _require_rename_transition(synced_source, published)
        _verify_published_identity(
            source=source,
            target=target,
            source_fd=source_fd,
            source_parent=source_parent,
            target_parent=target_parent,
            expected=published,
        )
        _fsync_directory_fd(source_fd, target)
        _fsync_distinct_directories(
            (
                source_parent.descriptor,
                source_parent.path,
                source_parent.identity,
            ),
            (
                target_parent.descriptor,
                target_parent.path,
                target_parent.identity,
            ),
            (
                source_parent.anchor_descriptor,
                source_parent.anchor_path,
                source_parent.anchor_identity,
            ),
            (
                target_parent.anchor_descriptor,
                target_parent.anchor_path,
                target_parent.anchor_identity,
            ),
        )
        _verify_published_identity(
            source=source,
            target=target,
            source_fd=source_fd,
            source_parent=source_parent,
            target_parent=target_parent,
            expected=published,
        )


def sync_directory_tree_durably(root: Path) -> None:
    """Fsync a stable, symlink-free tree through directory-relative opens."""

    _require_secure_platform()
    root = Path(root)
    with _opened_directory(root, label="tree root") as (root_fd, identity):
        expected = _sync_directory_tree_fd(root_fd, root)
        _require_visible_directory_identity(root, identity, label="tree root")
        if _fingerprint_fd(root_fd, display=root) != expected:
            raise SitePackageError(
                f"site package tree changed during durability barrier: {root}"
            )


def sync_directory_durably(path: Path) -> None:
    """Fsync one plain directory without scanning its children."""

    _require_secure_platform()
    _sync_directory(Path(path))


def _publication_paths(source: Path, target: Path) -> tuple[Path, Path]:
    source = Path(os.path.abspath(Path(source)))
    target = Path(os.path.abspath(Path(target)))
    if source == target or source in target.parents or target in source.parents:
        raise SitePackageError("package staging and target directories overlap")
    _entry_name(source.name)
    _entry_name(target.name)
    return source, target


def _require_secure_platform() -> None:
    if not _SECURE_FD_PLATFORM_AVAILABLE:
        raise SitePackageError(
            "secure fd-anchored package publication is unavailable on this platform"
        )


@contextmanager
def _opened_directory(path: Path, *, label: str) -> Iterator[tuple[int, _Identity]]:
    flags = os.O_RDONLY | int(_CLOEXEC) | int(_NOFOLLOW) | int(_DIRECTORY)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise SitePackageError(f"cannot open package {label}: {path}") from exc
    try:
        identity = _directory_identity(descriptor, display=path)
        yield descriptor, identity
    finally:
        os.close(descriptor)


@contextmanager
def _opened_directory_at(
    parent_fd: int,
    name: str,
    *,
    display: Path,
    label: str,
) -> Iterator[tuple[int, _Identity]]:
    name = _entry_name(name)
    flags = os.O_RDONLY | int(_CLOEXEC) | int(_NOFOLLOW) | int(_DIRECTORY)
    try:
        descriptor = os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise SitePackageError(f"cannot open package {label}: {display}") from exc
    try:
        identity = _directory_identity(descriptor, display=display)
        yield descriptor, identity
    finally:
        os.close(descriptor)


@contextmanager
def _opened_anchored_directory(
    path: Path,
    *,
    label: str,
) -> Iterator[_AnchoredDirectory]:
    anchor_path = path.parent
    anchor_label = label.replace(" parent", " grandparent")
    with ExitStack() as stack:
        anchor_descriptor, anchor_identity = stack.enter_context(
            _opened_directory(anchor_path, label=anchor_label)
        )
        descriptor, identity = stack.enter_context(
            _opened_directory_at(
                anchor_descriptor,
                path.name,
                display=path,
                label=label,
            )
        )
        yield _AnchoredDirectory(
            path=path,
            descriptor=descriptor,
            identity=identity,
            anchor_path=anchor_path,
            anchor_descriptor=anchor_descriptor,
            anchor_identity=anchor_identity,
            label=label,
        )


def _directory_identity(descriptor: int, *, display: Path) -> _Identity:
    try:
        info = os.fstat(descriptor)
    except OSError as exc:
        raise SitePackageError(f"cannot inspect package directory: {display}") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise SitePackageError(f"site package path is not a plain directory: {display}")
    return _Identity.from_stat(info)


def _write_new_regular_file(
    directory_fd: int,
    name: str,
    data: bytes,
    *,
    display: Path,
) -> None:
    name = _entry_name(name)
    if not isinstance(data, bytes):
        raise TypeError("package file data must be bytes")
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | int(_CLOEXEC)
        | int(_NOFOLLOW)
        | _NONBLOCK
    )
    try:
        descriptor = os.open(name, flags, 0o644, dir_fd=directory_fd)
    except FileExistsError as exc:
        raise SitePackageError(f"site package file already exists: {display}") from exc
    except OSError as exc:
        raise SitePackageError(f"cannot create package file: {display}") from exc
    try:
        created = _regular_file_fingerprint(descriptor, display=display)
        view = memoryview(data)
        written = 0
        while written < len(view):
            count = os.write(descriptor, view[written:])
            if count <= 0:
                raise OSError(errno.EIO, "short package file write")
            written += count
        _fsync_file_fd(descriptor, display)
        final = _regular_file_fingerprint(descriptor, display=display)
        if final.identity != created.identity or final.size != len(data):
            raise SitePackageError(f"package file changed while being written: {display}")
        _require_entry_fingerprint(directory_fd, name, final, display=display)
    finally:
        os.close(descriptor)


def _sync_directory_tree_fd(root_fd: int, display: Path) -> _Fingerprint:
    before = _fingerprint_fd(root_fd, display=display)
    if not stat.S_ISDIR(before.identity.mode):
        raise SitePackageError(f"site package path is not a plain directory: {display}")
    names = _directory_entry_names(root_fd, display=display)
    synced: dict[str, _Fingerprint] = {}
    for name in names:
        entry_display = display / name
        inspected = _lstat_entry(root_fd, name, display=entry_display)
        if stat.S_ISREG(inspected.st_mode):
            descriptor = _open_regular_entry(root_fd, name, display=entry_display)
            try:
                opened = _regular_file_fingerprint(descriptor, display=entry_display)
                if opened != _Fingerprint.from_stat(inspected):
                    raise SitePackageError(
                        f"package file changed while being opened: {entry_display}"
                    )
                _fsync_file_fd(descriptor, entry_display)
                final = _regular_file_fingerprint(descriptor, display=entry_display)
            finally:
                os.close(descriptor)
        elif stat.S_ISDIR(inspected.st_mode):
            descriptor = _open_directory_entry(root_fd, name, display=entry_display)
            try:
                opened = _fingerprint_fd(descriptor, display=entry_display)
                if opened != _Fingerprint.from_stat(inspected):
                    raise SitePackageError(
                        f"package directory changed while being opened: {entry_display}"
                    )
                final = _sync_directory_tree_fd(descriptor, entry_display)
            finally:
                os.close(descriptor)
        else:
            raise SitePackageError(
                f"site package contains a symlink or non-regular entry: {entry_display}"
            )
        _require_entry_fingerprint(root_fd, name, final, display=entry_display)
        synced[name] = final

    if _directory_entry_names(root_fd, display=display) != names:
        raise SitePackageError(f"site package directory changed during sync: {display}")
    for name, expected in synced.items():
        _require_entry_fingerprint(root_fd, name, expected, display=display / name)
    _fsync_directory_fd(root_fd, display)
    after = _fingerprint_fd(root_fd, display=display)
    if after != before:
        raise SitePackageError(
            f"site package directory changed during durability barrier: {display}"
        )
    return after


def _directory_entry_names(directory_fd: int, *, display: Path) -> tuple[str, ...]:
    try:
        with os.scandir(directory_fd) as iterator:
            names = tuple(sorted(_entry_name(entry.name) for entry in iterator))
    except SitePackageError:
        raise
    except OSError as exc:
        raise SitePackageError(
            f"cannot enumerate package directory for durability: {display}"
        ) from exc
    if len(names) != len(set(names)):
        raise SitePackageError(f"package directory contains duplicate names: {display}")
    return names


def _open_regular_entry(parent_fd: int, name: str, *, display: Path) -> int:
    flags = os.O_RDONLY | int(_CLOEXEC) | int(_NOFOLLOW) | _NONBLOCK
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise SitePackageError(f"cannot open package file for durability: {display}") from exc


def _open_directory_entry(parent_fd: int, name: str, *, display: Path) -> int:
    flags = os.O_RDONLY | int(_CLOEXEC) | int(_NOFOLLOW) | int(_DIRECTORY)
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise SitePackageError(
            f"cannot open package directory for durability: {display}"
        ) from exc


def _regular_file_fingerprint(descriptor: int, *, display: Path) -> _Fingerprint:
    fingerprint = _fingerprint_fd(descriptor, display=display)
    if not stat.S_ISREG(fingerprint.identity.mode) or fingerprint.links != 1:
        raise SitePackageError(
            f"package path is not a private regular file: {display}"
        )
    return fingerprint


def _fingerprint_fd(descriptor: int, *, display: Path) -> _Fingerprint:
    try:
        return _Fingerprint.from_stat(os.fstat(descriptor))
    except OSError as exc:
        raise SitePackageError(f"cannot inspect opened package path: {display}") from exc


def _lstat_entry(parent_fd: int, name: str, *, display: Path) -> os.stat_result:
    try:
        return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError as exc:
        raise SitePackageError(f"cannot inspect package entry: {display}") from exc


def _require_entry_fingerprint(
    parent_fd: int,
    name: str,
    expected: _Fingerprint,
    *,
    display: Path,
) -> None:
    current = _Fingerprint.from_stat(_lstat_entry(parent_fd, name, display=display))
    if current != expected:
        raise SitePackageError(f"package entry identity changed during publication: {display}")


def _require_missing_entry(parent_fd: int, name: str, *, display: Path) -> None:
    try:
        os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SitePackageError(f"cannot inspect site package target: {display}") from exc
    raise SitePackageError(f"site package target already exists: {display}")


def _require_absent_entry(parent_fd: int, name: str, *, display: Path) -> None:
    try:
        os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SitePackageError(f"cannot inspect former staging entry: {display}") from exc
    raise SitePackageError(f"former staging entry reappeared during publication: {display}")


def _require_visible_directory_identity(
    path: Path,
    expected: _Identity,
    *,
    label: str,
) -> None:
    _require_visible_directory_chain(path, expected, label=label)


def _require_identity(
    actual: _Identity,
    expected: _Identity,
    *,
    label: str,
    display: Path,
) -> None:
    if actual != expected:
        raise SitePackageError(
            f"package {label} identity changed during publication: {display}"
        )


def _require_directory_entry_identity(
    parent_fd: int,
    name: str,
    expected: _Identity,
    *,
    label: str,
    display: Path,
) -> None:
    actual = _Identity.from_stat(_lstat_entry(parent_fd, name, display=display))
    _require_identity(actual, expected, label=label, display=display)


def _require_visible_directory_chain(
    root: Path,
    expected_root: _Identity,
    *,
    label: str,
    children: tuple[tuple[str, Path, str, _Identity], ...] = (),
) -> None:
    with ExitStack() as stack:
        descriptor, actual = stack.enter_context(_opened_directory(root, label=label))
        _require_identity(actual, expected_root, label=label, display=root)
        for name, display, child_label, expected in children:
            descriptor, actual = stack.enter_context(
                _opened_directory_at(
                    descriptor,
                    name,
                    display=display,
                    label=child_label,
                )
            )
            _require_identity(actual, expected, label=child_label, display=display)


def _require_visible_anchored_directory(directory: _AnchoredDirectory) -> None:
    _require_visible_directory_chain(
        directory.anchor_path,
        directory.anchor_identity,
        label=directory.label.replace(" parent", " grandparent"),
        children=(
            (
                directory.path.name,
                directory.path,
                directory.label,
                directory.identity,
            ),
        ),
    )


def _verify_published_identity(
    *,
    source: Path,
    target: Path,
    source_fd: int,
    source_parent: _AnchoredDirectory,
    target_parent: _AnchoredDirectory,
    expected: _Fingerprint,
) -> None:
    if _fingerprint_fd(source_fd, display=target) != expected:
        raise SitePackageError("published package directory changed after rename")
    _require_absent_entry(source_parent.descriptor, source.name, display=source)
    _require_entry_fingerprint(
        target_parent.descriptor,
        target.name,
        expected,
        display=target,
    )
    _require_directory_entry_identity(
        source_parent.anchor_descriptor,
        source_parent.path.name,
        source_parent.identity,
        label="source parent",
        display=source_parent.path,
    )
    _require_directory_entry_identity(
        target_parent.anchor_descriptor,
        target_parent.path.name,
        target_parent.identity,
        label="target parent",
        display=target_parent.path,
    )
    _require_visible_anchored_directory(source_parent)
    _require_visible_directory_chain(
        target_parent.anchor_path,
        target_parent.anchor_identity,
        label="target grandparent",
        children=(
            (
                target_parent.path.name,
                target_parent.path,
                "target parent",
                target_parent.identity,
            ),
            (
                target.name,
                target,
                "published directory",
                expected.identity,
            ),
        ),
    )


def _require_rename_transition(
    before: _Fingerprint,
    after: _Fingerprint,
) -> None:
    if (
        after.identity != before.identity
        or after.links != before.links
        or after.size != before.size
        or after.modified_ns != before.modified_ns
        or after.changed_ns < before.changed_ns
    ):
        raise SitePackageError("published package directory changed during rename")


def _renameat2_noreplace(
    source_parent_fd: int,
    source_name: str,
    target_parent_fd: int,
    target_name: str,
) -> None:
    try:
        renameat2 = _LIBC.renameat2
    except AttributeError as exc:
        raise OSError(errno.ENOSYS, "renameat2 is unavailable") from exc
    renameat2.argtypes = (
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    )
    renameat2.restype = ctypes.c_int
    ctypes.set_errno(0)
    result = renameat2(
        source_parent_fd,
        os.fsencode(_entry_name(source_name)),
        target_parent_fd,
        os.fsencode(_entry_name(target_name)),
        _RENAME_NOREPLACE,
    )
    if result != 0:
        code = ctypes.get_errno() or errno.EIO
        raise OSError(code, os.strerror(code), target_name)


def _fsync_file_fd(descriptor: int, display: Path) -> None:
    try:
        os.fsync(descriptor)
    except OSError as exc:
        raise SitePackageError(f"cannot fsync package file: {display}") from exc


def _fsync_directory_fd(descriptor: int, display: Path) -> None:
    try:
        os.fsync(descriptor)
    except OSError as exc:
        raise SitePackageError(f"cannot fsync package directory: {display}") from exc


def _fsync_distinct_directories(
    *directories: tuple[int, Path, _Identity],
) -> None:
    synced: set[tuple[int, int]] = set()
    for descriptor, display, identity in directories:
        key = (identity.device, identity.inode)
        if key in synced:
            continue
        _fsync_directory_fd(descriptor, display)
        synced.add(key)


def _sync_directory(path: Path) -> None:
    with _opened_directory(path, label="directory") as (descriptor, identity):
        _fsync_directory_fd(descriptor, path)
        _require_visible_directory_identity(path, identity, label="directory")


def _entry_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name
        or name in {".", ".."}
        or "/" in name
        or "\x00" in name
    ):
        raise SitePackageError(f"invalid package directory entry name: {name!r}")
    return name


__all__ = [
    "publish_directory_durably",
    "sync_directory_durably",
    "sync_directory_tree_durably",
]
