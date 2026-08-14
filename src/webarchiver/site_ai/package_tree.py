from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
from typing import Iterable

REGULAR_FILE_MODE = 0o100644
EXECUTABLE_FILE_MODE = 0o100755
_DIGEST_DOMAIN = b"webarchiver-site-ai-package-tree-v1\0"
_READ_CHUNK_BYTES = 1024 * 1024
_FORBIDDEN_DIRECTORY_NAMES = frozenset(
    {
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
    }
)
_FORBIDDEN_FILE_NAMES = frozenset({".DS_Store"})


class PackageTreeError(ValueError):
    """A candidate cannot be represented as an exact safe Git tree."""


class PackageTreeChanged(PackageTreeError):
    """The candidate changed while a snapshot was being captured."""


class PackageTreeLimitExceeded(PackageTreeError):
    """A candidate exceeded the host-owned capture budget."""

    def __init__(self) -> None:
        super().__init__("package tree exceeds capture limits")


@dataclass(frozen=True, slots=True)
class PackageTreeCaptureLimits:
    max_files: int = 4096
    max_entries: int = 8192
    max_file_bytes: int = 2 * 1024 * 1024
    max_total_bytes: int = 16 * 1024 * 1024
    max_depth: int = 128
    max_total_path_bytes: int = 8 * 1024 * 1024

    def __post_init__(self) -> None:
        for name in (
            "max_files",
            "max_entries",
            "max_file_bytes",
            "max_total_bytes",
            "max_depth",
            "max_total_path_bytes",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")


SITE_AI_CANDIDATE_TREE_LIMITS = PackageTreeCaptureLimits()


@dataclass(slots=True)
class _CaptureBudget:
    limits: PackageTreeCaptureLimits
    entries: int = 0
    files: int = 0
    total_bytes: int = 0
    total_path_bytes: int = 0

    def charge_entry(self, relative: str, *, depth: int) -> None:
        path_bytes = len(_path_bytes(relative))
        if (
            depth > self.limits.max_depth
            or self.entries >= self.limits.max_entries
            or path_bytes > self.limits.max_total_path_bytes - self.total_path_bytes
        ):
            raise PackageTreeLimitExceeded()
        self.entries += 1
        self.total_path_bytes += path_bytes

    def require_directory_recursion(self, *, depth: int) -> None:
        if depth >= self.limits.max_depth:
            raise PackageTreeLimitExceeded()

    def charge_file(self, size: int) -> None:
        if (
            self.files >= self.limits.max_files
            or size > self.limits.max_file_bytes
            or size > self.limits.max_total_bytes - self.total_bytes
        ):
            raise PackageTreeLimitExceeded()
        self.files += 1

    def require_opened_size(self, size: int) -> None:
        if (
            size > self.limits.max_file_bytes
            or size > self.limits.max_total_bytes - self.total_bytes
        ):
            raise PackageTreeLimitExceeded()

    @property
    def read_limit(self) -> int:
        return min(
            self.limits.max_file_bytes,
            self.limits.max_total_bytes - self.total_bytes,
        )

    def commit_payload(self, size: int) -> None:
        if size > self.limits.max_total_bytes - self.total_bytes:
            raise PackageTreeLimitExceeded()
        self.total_bytes += size


@dataclass(frozen=True, slots=True)
class PackageTreeEntry:
    path: str
    mode: int
    data: bytes

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", normalize_tree_path(self.path))
        if self.mode not in {REGULAR_FILE_MODE, EXECUTABLE_FILE_MODE}:
            raise PackageTreeError(f"unsupported Git file mode: {self.mode:o}")
        if not isinstance(self.data, bytes):
            raise PackageTreeError("package tree entry data must be bytes")

    @property
    def executable(self) -> bool:
        return self.mode == EXECUTABLE_FILE_MODE

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True, slots=True)
class PackageTree:
    entries: tuple[PackageTreeEntry, ...]
    digest: str = field(init=False)

    def __post_init__(self) -> None:
        ordered = tuple(sorted(self.entries, key=lambda item: _path_bytes(item.path)))
        paths = [entry.path for entry in ordered]
        if len(paths) != len(set(paths)):
            raise PackageTreeError("package tree contains duplicate paths")
        path_set = set(paths)
        for path in paths:
            parts = path.split("/")
            if any(
                "/".join(parts[:depth]) in path_set for depth in range(1, len(parts))
            ):
                raise PackageTreeError(
                    "package tree contains a file/directory collision"
                )
        object.__setattr__(self, "entries", ordered)
        object.__setattr__(self, "digest", _tree_digest(ordered))

    @classmethod
    def capture(
        cls,
        root: str | Path,
        *,
        limits: PackageTreeCaptureLimits | None = SITE_AI_CANDIDATE_TREE_LIMITS,
    ) -> PackageTree:
        if limits is not None and not isinstance(limits, PackageTreeCaptureLimits):
            raise TypeError("limits must be PackageTreeCaptureLimits or None")
        path = _absolute(root)
        try:
            root_metadata = path.lstat()
        except OSError as exc:
            raise PackageTreeError(f"package tree is unavailable: {path}") from exc
        if not stat.S_ISDIR(root_metadata.st_mode) or stat.S_ISLNK(
            root_metadata.st_mode
        ):
            raise PackageTreeError(
                f"package tree root is not a plain directory: {path}"
            )

        descriptor = _open_directory(path)
        try:
            _require_same_identity(root_metadata, os.fstat(descriptor), display=path)
            entries: list[PackageTreeEntry] = []
            _capture_directory(
                descriptor,
                path,
                "",
                entries,
                None if limits is None else _CaptureBudget(limits),
                depth=0,
                allow_empty=True,
            )
            captured = cls(tuple(entries))
            try:
                visible_root = path.lstat()
            except OSError as exc:
                raise PackageTreeChanged(
                    f"package tree root changed while scanning: {path}"
                ) from exc
            _require_same_identity(root_metadata, visible_root, display=path)
            if _fingerprint(visible_root) != _fingerprint(root_metadata):
                raise PackageTreeChanged(
                    f"package tree root changed while scanning: {path}"
                )
            return captured
        finally:
            os.close(descriptor)

    @classmethod
    def from_entries(cls, entries: Iterable[PackageTreeEntry]) -> PackageTree:
        return cls(tuple(entries))

    def get(self, path: str) -> PackageTreeEntry | None:
        normalized = normalize_tree_path(path)
        return next((entry for entry in self.entries if entry.path == normalized), None)

    def require_digest(self, expected: object) -> None:
        if not isinstance(expected, str) or expected != self.digest:
            raise PackageTreeChanged(
                f"package tree digest changed: expected={expected!r} actual={self.digest}"
            )


def candidate_digest(root: str | Path) -> str:
    return PackageTree.capture(root).digest


def normalize_tree_path(value: object) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise PackageTreeError("package path must be a canonical relative POSIX path")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise PackageTreeError("package path must be a canonical relative POSIX path")
    for part in path.parts[:-1]:
        _validate_entry_name(part, is_directory=True)
    _validate_entry_name(path.parts[-1], is_directory=False)
    _path_bytes(value)
    return value


def _capture_directory(
    descriptor: int,
    display: Path,
    prefix: str,
    entries: list[PackageTreeEntry],
    budget: _CaptureBudget | None,
    *,
    depth: int,
    allow_empty: bool,
) -> None:
    before = _fingerprint(os.fstat(descriptor))
    names = _capture_directory_names(
        descriptor,
        display,
        prefix=prefix,
        depth=depth + 1,
        budget=budget,
    )
    if not names and not allow_empty:
        raise PackageTreeError(f"package tree contains an empty directory: {display}")

    for name in names:
        try:
            metadata = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        except OSError as exc:
            raise PackageTreeChanged(
                f"package entry changed while scanning: {display / name}"
            ) from exc
        relative = f"{prefix}/{name}" if prefix else name
        entry_display = display / name
        if stat.S_ISDIR(metadata.st_mode):
            _validate_entry_name(name, is_directory=True)
            if budget is not None:
                budget.require_directory_recursion(depth=depth + 1)
            child = _open_directory(name, dir_fd=descriptor)
            try:
                _require_same_identity(metadata, os.fstat(child), display=entry_display)
                _capture_directory(
                    child,
                    entry_display,
                    relative,
                    entries,
                    budget,
                    depth=depth + 1,
                    allow_empty=False,
                )
            finally:
                os.close(child)
            _require_path_identity(descriptor, name, metadata, display=entry_display)
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise PackageTreeError(
                f"package tree accepts only regular files and directories: {entry_display}"
            )
        _validate_entry_name(name, is_directory=False)
        if budget is not None:
            budget.charge_file(metadata.st_size)
        entries.append(
            PackageTreeEntry(
                path=relative,
                mode=(
                    EXECUTABLE_FILE_MODE
                    if metadata.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                    else REGULAR_FILE_MODE
                ),
                data=_read_stable_file(
                    descriptor,
                    name,
                    metadata,
                    display=entry_display,
                    budget=budget,
                ),
            )
        )

    if _fingerprint(os.fstat(descriptor)) != before:
        raise PackageTreeChanged(f"package directory changed while scanning: {display}")
    if _directory_names(
        descriptor,
        display,
        maximum=None if budget is None else len(names),
    ) != names:
        raise PackageTreeChanged(
            f"package directory entries changed while scanning: {display}"
        )


def _read_stable_file(
    parent_fd: int,
    name: str,
    expected: os.stat_result,
    *,
    display: Path,
    budget: _CaptureBudget | None,
) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise PackageTreeChanged(
            f"package file changed while opening: {display}"
        ) from exc
    try:
        opened = os.fstat(descriptor)
        _require_same_identity(expected, opened, display=display)
        if not stat.S_ISREG(opened.st_mode):
            raise PackageTreeError(f"package entry is not a regular file: {display}")
        if budget is not None:
            budget.require_opened_size(opened.st_size)
        chunks: list[bytes] = []
        observed = 0
        while True:
            read_size = _READ_CHUNK_BYTES
            if budget is not None:
                remaining = budget.read_limit + 1 - observed
                if remaining <= 0:
                    raise PackageTreeLimitExceeded()
                read_size = min(read_size, remaining)
            chunk = os.read(descriptor, read_size)
            if not chunk:
                break
            chunks.append(chunk)
            observed += len(chunk)
            if budget is not None and observed > budget.read_limit:
                raise PackageTreeLimitExceeded()
        if _fingerprint(os.fstat(descriptor)) != _fingerprint(opened):
            raise PackageTreeChanged(f"package file changed while reading: {display}")
        _require_path_identity(parent_fd, name, expected, display=display)
        payload = b"".join(chunks)
        if budget is not None:
            budget.commit_payload(len(payload))
        return payload
    finally:
        os.close(descriptor)


def _capture_directory_names(
    descriptor: int,
    display: Path,
    *,
    prefix: str,
    depth: int,
    budget: _CaptureBudget | None,
) -> tuple[str, ...]:
    if budget is None:
        return _directory_names(descriptor, display, maximum=None)
    names: list[str] = []
    try:
        with os.scandir(descriptor) as iterator:
            for entry in iterator:
                name = entry.name
                _validate_entry_name(name, is_directory=False)
                relative = f"{prefix}/{name}" if prefix else name
                budget.charge_entry(relative, depth=depth)
                names.append(name)
    except OSError as exc:
        raise PackageTreeChanged(
            f"package directory cannot be scanned: {display}"
        ) from exc
    return tuple(sorted(names, key=_path_bytes))


def _directory_names(
    descriptor: int,
    display: Path,
    *,
    maximum: int | None,
) -> tuple[str, ...]:
    try:
        with os.scandir(descriptor) as iterator:
            names: list[str] = []
            for entry in iterator:
                if maximum is not None and len(names) >= maximum:
                    raise PackageTreeLimitExceeded()
                names.append(entry.name)
    except OSError as exc:
        raise PackageTreeChanged(
            f"package directory cannot be scanned: {display}"
        ) from exc
    for name in names:
        _validate_entry_name(name, is_directory=False)
    return tuple(sorted(names, key=_path_bytes))


def _validate_entry_name(name: str, *, is_directory: bool) -> None:
    if not name or name in {".", ".."} or "/" in name or "\x00" in name:
        raise PackageTreeError(f"invalid package entry name: {name!r}")
    _path_bytes(name)
    if name.casefold() == ".git":
        raise PackageTreeError("embedded .git entries are not accepted")
    if is_directory and name in _FORBIDDEN_DIRECTORY_NAMES:
        raise PackageTreeError(f"generated cache directory is not accepted: {name}")
    if not is_directory and (
        name in _FORBIDDEN_FILE_NAMES or name.endswith((".pyc", ".pyo"))
    ):
        raise PackageTreeError(f"generated cache file is not accepted: {name}")


def _open_directory(path: str | Path, *, dir_fd: int | None = None) -> int:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_DIRECTORY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        return os.open(path, flags, dir_fd=dir_fd)
    except OSError as exc:
        raise PackageTreeChanged(
            f"package directory changed while opening: {path}"
        ) from exc


def _require_path_identity(
    parent_fd: int,
    name: str,
    expected: os.stat_result,
    *,
    display: Path,
) -> None:
    try:
        observed = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError as exc:
        raise PackageTreeChanged(
            f"package entry changed while scanning: {display}"
        ) from exc
    _require_same_identity(expected, observed, display=display)
    if _fingerprint(observed) != _fingerprint(expected):
        raise PackageTreeChanged(f"package entry changed while scanning: {display}")


def _require_same_identity(
    expected: os.stat_result,
    observed: os.stat_result,
    *,
    display: Path,
) -> None:
    if (
        expected.st_dev,
        expected.st_ino,
        stat.S_IFMT(expected.st_mode),
    ) != (
        observed.st_dev,
        observed.st_ino,
        stat.S_IFMT(observed.st_mode),
    ):
        raise PackageTreeChanged(f"package entry identity changed: {display}")


def _fingerprint(value: os.stat_result) -> tuple[int, int, int, int, int, int, int]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_size,
        value.st_nlink,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


def _tree_digest(entries: tuple[PackageTreeEntry, ...]) -> str:
    digest = hashlib.sha256()
    digest.update(_DIGEST_DOMAIN)
    digest.update(len(entries).to_bytes(8, "big"))
    for entry in entries:
        path = _path_bytes(entry.path)
        digest.update(b"blob\0")
        digest.update(entry.mode.to_bytes(4, "big"))
        _digest_field(digest, path)
        _digest_field(digest, entry.data)
    return digest.hexdigest()


def _digest_field(digest: "hashlib._Hash", value: bytes) -> None:
    digest.update(len(value).to_bytes(8, "big"))
    digest.update(value)


def _path_bytes(value: str) -> bytes:
    try:
        return value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise PackageTreeError("package paths must be valid UTF-8") from exc


def _absolute(path: str | Path) -> Path:
    return Path(os.path.abspath(os.fspath(Path(path).expanduser())))


__all__ = [
    "EXECUTABLE_FILE_MODE",
    "PackageTree",
    "PackageTreeCaptureLimits",
    "PackageTreeChanged",
    "PackageTreeEntry",
    "PackageTreeError",
    "PackageTreeLimitExceeded",
    "REGULAR_FILE_MODE",
    "SITE_AI_CANDIDATE_TREE_LIMITS",
    "candidate_digest",
    "normalize_tree_path",
]
