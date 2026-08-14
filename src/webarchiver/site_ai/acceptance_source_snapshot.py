"""Private executable source snapshot for production Site-AI acceptance.

The source-set digest detects drift, but hashing a live checkout does not make
later imports immutable.  This module copies the complete v2 source policy into
one private root before the guardian starts, seals that copy read-only, and
keeps a process-local cleanup capability.  The guardian must be launched from
``snapshot.root`` and use it as its only project/import/migration source.

The snapshot is designed for the actual model/candidate threat boundary: its
random root is never exposed to the model and the candidate namespace must not
have a writable route to it.  Read-only Unix modes do not claim resistance to
an arbitrary same-UID process or host root; pre/post identity checks make such
tampering fail closed when observed.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import stat
import tempfile
from threading import Lock

from webarchiver.site_ai.acceptance_source_set import (
    AcceptanceSourceSet,
    AcceptanceSourceSetError,
    _capture_acceptance_source_set,
    _capture_policy_source_payloads,
    acceptance_source_set_paths,
)

ACCEPTANCE_SOURCE_SNAPSHOT_PROFILE = "webarchiver-site-ai-acceptance-source-snapshot-v1"

_SNAPSHOT_ISSUER = object()
_SNAPSHOT_LOCK = Lock()
_LIVE_SNAPSHOTS: dict["AcceptanceSourceSnapshot", "_SnapshotState"] = {}
_SNAPSHOT_PARENT = Path("/tmp")
_SNAPSHOT_PREFIX = "webarchiver-acceptance-source-"
_SNAPSHOT_NAME_RE = re.compile(r"webarchiver-acceptance-source-[A-Za-z0-9_-]{8,64}\Z")
_FILE_MODE = 0o400
_DIRECTORY_MODE = 0o500


class AcceptanceSourceSnapshotError(RuntimeError):
    """A private acceptance source snapshot is unavailable or changed."""


@dataclass(frozen=True, slots=True, eq=False)
class AcceptanceSourceSnapshot:
    profile: str
    root: Path
    source_set: AcceptanceSourceSet
    root_device: int
    root_inode: int
    root_mode: int
    root_uid: int
    root_gid: int
    _nonce: bytes
    _issuer: object

    def __post_init__(self) -> None:
        if (
            self._issuer is not _SNAPSHOT_ISSUER
            or self.profile != ACCEPTANCE_SOURCE_SNAPSHOT_PROFILE
            or not isinstance(self.root, Path)
            or type(self.source_set) is not AcceptanceSourceSet
            or type(self._nonce) is not bytes
            or len(self._nonce) != 32
            or any(
                type(value) is not int or value < 0
                for value in (
                    self.root_device,
                    self.root_inode,
                    self.root_mode,
                    self.root_uid,
                    self.root_gid,
                )
            )
        ):
            raise ValueError("acceptance source snapshot is invalid")

    @property
    def tree_sha256(self) -> str:
        return self.source_set.sha256

    @property
    def root_identity(self) -> tuple[int, int, int, int, int]:
        return (
            self.root_device,
            self.root_inode,
            self.root_mode,
            self.root_uid,
            self.root_gid,
        )

    def __repr__(self) -> str:
        return "<AcceptanceSourceSnapshot>"

    def __reduce__(self) -> object:
        raise AcceptanceSourceSnapshotError("acceptance source snapshot is unavailable")


@dataclass(frozen=True, slots=True)
class _SnapshotState:
    snapshot: AcceptanceSourceSnapshot
    owner_pid: int
    nonce: bytes
    root_identity: tuple[int, ...]
    paths: tuple[str, ...]


def _clear_inherited_snapshot_authority() -> None:
    global _SNAPSHOT_LOCK
    _LIVE_SNAPSHOTS.clear()
    _SNAPSHOT_LOCK = Lock()


os.register_at_fork(after_in_child=_clear_inherited_snapshot_authority)


def create_acceptance_source_snapshot() -> AcceptanceSourceSnapshot:
    """Capture and materialize one private, read-only executable source tree."""

    repository_root = Path(__file__).resolve(strict=True).parents[3]
    try:
        source_set, sources = _capture_policy_source_payloads(repository_root)
    except AcceptanceSourceSetError:
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot input is unavailable"
        ) from None
    paths = tuple(path for path, _payload in sources)
    if paths != tuple(entry.path for entry in source_set.entries):
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot input is inconsistent"
        )

    parent = _validated_snapshot_parent()
    root = Path(tempfile.mkdtemp(prefix=_SNAPSHOT_PREFIX, dir=parent))
    registered = False
    try:
        if _SNAPSHOT_NAME_RE.fullmatch(root.name) is None or root.parent != parent:
            raise AcceptanceSourceSnapshotError(
                "acceptance source snapshot root is invalid"
            )
        _materialize_sources(root, sources)
        confirmed = _capture_acceptance_source_set(root, paths)
        if confirmed != source_set or acceptance_source_set_paths(root) != paths:
            raise AcceptanceSourceSnapshotError(
                "acceptance source snapshot verification failed"
            )
        inventory = _snapshot_inventory(root, expected_paths=paths)
        if inventory != paths:
            raise AcceptanceSourceSnapshotError(
                "acceptance source snapshot inventory is invalid"
            )
        root_identity = _root_identity(root)
        nonce = secrets.token_bytes(32)
        snapshot = AcceptanceSourceSnapshot(
            profile=ACCEPTANCE_SOURCE_SNAPSHOT_PROFILE,
            root=root,
            source_set=source_set,
            root_device=root_identity[0],
            root_inode=root_identity[1],
            root_mode=root_identity[2],
            root_uid=root_identity[4],
            root_gid=root_identity[5],
            _nonce=nonce,
            _issuer=_SNAPSHOT_ISSUER,
        )
        state = _SnapshotState(
            snapshot=snapshot,
            owner_pid=os.getpid(),
            nonce=nonce,
            root_identity=root_identity,
            paths=paths,
        )
        with _SNAPSHOT_LOCK:
            _LIVE_SNAPSHOTS[snapshot] = state
        registered = True
        require_acceptance_source_snapshot(
            snapshot,
            expected_sha256=source_set.sha256,
        )
        return snapshot
    except BaseException as primary:
        if registered:
            with _SNAPSHOT_LOCK:
                _LIVE_SNAPSHOTS.pop(snapshot, None)
        cleanup_failure: BaseException | None = None
        try:
            _remove_snapshot_root(root, expected_paths=None)
        except BaseException as exc:
            cleanup_failure = exc
        if cleanup_failure is not None:
            _raise_snapshot_failures(
                "acceptance source snapshot creation and cleanup failed",
                [primary, cleanup_failure],
            )
        raise primary.with_traceback(primary.__traceback__)


def require_acceptance_source_snapshot(
    snapshot: object,
    *,
    expected_sha256: object,
) -> AcceptanceSourceSet:
    """Revalidate exact capability identity, root identity, inventory and bytes."""

    state = _snapshot_state(snapshot)
    if (
        type(expected_sha256) is not str
        or expected_sha256 != state.snapshot.source_set.sha256
    ):
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot binding is invalid"
        )
    before = _root_identity(state.snapshot.root)
    if before != state.root_identity:
        raise AcceptanceSourceSnapshotError("acceptance source snapshot root changed")
    inventory = _snapshot_inventory(
        state.snapshot.root,
        expected_paths=state.paths,
    )
    if inventory != state.paths:
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot inventory changed"
        )
    try:
        confirmed = _capture_acceptance_source_set(
            state.snapshot.root,
            state.paths,
        )
    except AcceptanceSourceSetError:
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot changed"
        ) from None
    after = _root_identity(state.snapshot.root)
    if (
        before != after
        or after != state.root_identity
        or confirmed != state.snapshot.source_set
        or not secrets.compare_digest(confirmed.sha256, expected_sha256)
    ):
        raise AcceptanceSourceSnapshotError("acceptance source snapshot changed")
    return confirmed


def cleanup_acceptance_source_snapshot(snapshot: object) -> None:
    """Consume the parent cleanup capability and prove the private root absent."""

    state = _snapshot_state(snapshot)
    require_acceptance_source_snapshot(
        state.snapshot,
        expected_sha256=state.snapshot.source_set.sha256,
    )
    with _SNAPSHOT_LOCK:
        current = _LIVE_SNAPSHOTS.get(state.snapshot)
        if current is not state:
            raise AcceptanceSourceSnapshotError(
                "acceptance source snapshot is unavailable"
            )
        _LIVE_SNAPSHOTS.pop(state.snapshot, None)
    _remove_snapshot_root(
        state.snapshot.root,
        expected_paths=state.paths,
    )
    if state.snapshot.root.exists() or state.snapshot.root.is_symlink():
        raise AcceptanceSourceSnapshotError("acceptance source snapshot cleanup failed")


def _snapshot_state(snapshot: object) -> _SnapshotState:
    if type(snapshot) is not AcceptanceSourceSnapshot:
        raise AcceptanceSourceSnapshotError("acceptance source snapshot is unavailable")
    with _SNAPSHOT_LOCK:
        state = _LIVE_SNAPSHOTS.get(snapshot)
    if (
        state is None
        or state.snapshot is not snapshot
        or state.owner_pid != os.getpid()
        or not secrets.compare_digest(state.nonce, snapshot._nonce)
    ):
        raise AcceptanceSourceSnapshotError("acceptance source snapshot is unavailable")
    return state


def _validated_snapshot_parent() -> Path:
    try:
        resolved = _SNAPSHOT_PARENT.resolve(strict=True)
        metadata = _SNAPSHOT_PARENT.lstat()
    except OSError:
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot parent is unavailable"
        ) from None
    if (
        resolved != _SNAPSHOT_PARENT
        or not stat.S_ISDIR(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or metadata.st_uid != 0
        or metadata.st_mode & stat.S_IWOTH == 0
        or metadata.st_mode & stat.S_ISVTX == 0
    ):
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot parent is unsafe"
        )
    return resolved


def _materialize_sources(
    root: Path,
    sources: tuple[tuple[str, bytes], ...],
) -> None:
    root_metadata = root.lstat()
    if (
        not stat.S_ISDIR(root_metadata.st_mode)
        or stat.S_ISLNK(root_metadata.st_mode)
        or root_metadata.st_uid != os.geteuid()
    ):
        raise AcceptanceSourceSnapshotError("acceptance source snapshot root is unsafe")
    directories = {
        parent.as_posix()
        for path, _payload in sources
        for parent in PurePosixPath(path).parents
        if parent.as_posix() != "."
    }
    for relative in sorted(
        directories,
        key=lambda value: (len(PurePosixPath(value).parts), value),
    ):
        target = root / relative
        target.mkdir(mode=0o700, exist_ok=False)
        metadata = target.lstat()
        if (
            not stat.S_ISDIR(metadata.st_mode)
            or stat.S_ISLNK(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
        ):
            raise AcceptanceSourceSnapshotError(
                "acceptance source snapshot directory is unsafe"
            )

    for relative, payload in sources:
        target = root / relative
        descriptor = os.open(
            target,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            offset = 0
            while offset < len(payload):
                written = os.write(descriptor, payload[offset:])
                if written <= 0:
                    raise OSError("snapshot write made no progress")
                offset += written
            os.fsync(descriptor)
            os.fchmod(descriptor, _FILE_MODE)
            metadata = os.fstat(descriptor)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or stat.S_IMODE(metadata.st_mode) != _FILE_MODE
                or metadata.st_uid != os.geteuid()
                or metadata.st_nlink != 1
                or metadata.st_size != len(payload)
            ):
                raise OSError("snapshot file identity is invalid")
        finally:
            os.close(descriptor)

    all_directories = [root / relative for relative in directories]
    for directory in sorted(
        all_directories,
        key=lambda value: len(value.parts),
        reverse=True,
    ):
        descriptor = os.open(
            directory,
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            os.fsync(descriptor)
            os.fchmod(descriptor, _DIRECTORY_MODE)
        finally:
            os.close(descriptor)
    root_descriptor = os.open(
        root,
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        os.fsync(root_descriptor)
        os.fchmod(root_descriptor, _DIRECTORY_MODE)
    finally:
        os.close(root_descriptor)


def _snapshot_inventory(
    root: Path,
    *,
    expected_paths: tuple[str, ...],
) -> tuple[str, ...]:
    observed: list[str] = []
    expected = set(expected_paths)
    for directory, raw_directories, raw_files in os.walk(
        root,
        topdown=True,
        followlinks=False,
    ):
        current = Path(directory)
        directory_metadata = current.lstat()
        if (
            not stat.S_ISDIR(directory_metadata.st_mode)
            or stat.S_ISLNK(directory_metadata.st_mode)
            or stat.S_IMODE(directory_metadata.st_mode) != _DIRECTORY_MODE
            or directory_metadata.st_uid != os.geteuid()
        ):
            raise AcceptanceSourceSnapshotError(
                "acceptance source snapshot directory changed"
            )
        for name in sorted(raw_directories):
            child = current / name
            metadata = child.lstat()
            if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
                raise AcceptanceSourceSnapshotError(
                    "acceptance source snapshot contains an unsafe directory"
                )
        for name in sorted(raw_files):
            child = current / name
            metadata = child.lstat()
            relative = child.relative_to(root).as_posix()
            if (
                relative not in expected
                or not stat.S_ISREG(metadata.st_mode)
                or stat.S_ISLNK(metadata.st_mode)
                or stat.S_IMODE(metadata.st_mode) != _FILE_MODE
                or metadata.st_uid != os.geteuid()
                or metadata.st_nlink != 1
            ):
                raise AcceptanceSourceSnapshotError(
                    "acceptance source snapshot contains an unsafe file"
                )
            observed.append(relative)
    return tuple(sorted(observed))


def _root_identity(root: Path) -> tuple[int, ...]:
    try:
        metadata = root.lstat()
    except OSError:
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot root is unavailable"
        ) from None
    identity = (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_nlink,
        metadata.st_uid,
        metadata.st_gid,
    )
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or stat.S_IMODE(metadata.st_mode) != _DIRECTORY_MODE
        or metadata.st_uid != os.geteuid()
        or root.parent != _SNAPSHOT_PARENT
        or _SNAPSHOT_NAME_RE.fullmatch(root.name) is None
    ):
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot root is invalid"
        )
    return identity


def _remove_snapshot_root(
    root: Path,
    *,
    expected_paths: tuple[str, ...] | None,
) -> None:
    if (
        root.parent != _SNAPSHOT_PARENT
        or _SNAPSHOT_NAME_RE.fullmatch(root.name) is None
    ):
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot cleanup target is invalid"
        )
    if not root.exists() and not root.is_symlink():
        return
    metadata = root.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise AcceptanceSourceSnapshotError(
            "acceptance source snapshot cleanup target changed"
        )
    if expected_paths is not None:
        inventory = _snapshot_inventory(root, expected_paths=expected_paths)
        if inventory != expected_paths:
            raise AcceptanceSourceSnapshotError(
                "acceptance source snapshot cleanup inventory changed"
            )

    for directory, raw_directories, raw_files in os.walk(
        root,
        topdown=False,
        followlinks=False,
    ):
        current = Path(directory)
        for name in raw_files:
            child = current / name
            child_metadata = child.lstat()
            if not stat.S_ISREG(child_metadata.st_mode) or stat.S_ISLNK(
                child_metadata.st_mode
            ):
                raise AcceptanceSourceSnapshotError(
                    "acceptance source snapshot cleanup found a special file"
                )
            child.chmod(0o600)
            child.unlink()
        for name in raw_directories:
            child = current / name
            child_metadata = child.lstat()
            if not stat.S_ISDIR(child_metadata.st_mode) or stat.S_ISLNK(
                child_metadata.st_mode
            ):
                raise AcceptanceSourceSnapshotError(
                    "acceptance source snapshot cleanup found a symlink"
                )
            child.chmod(0o700)
            child.rmdir()
    root.chmod(0o700)
    root.rmdir()


def _raise_snapshot_failures(
    message: str,
    failures: list[BaseException],
) -> None:
    if len(failures) == 1:
        failure = failures[0]
        raise failure.with_traceback(failure.__traceback__)
    if all(isinstance(failure, Exception) for failure in failures):
        raise ExceptionGroup(
            message,
            [failure for failure in failures if isinstance(failure, Exception)],
        )
    raise BaseExceptionGroup(message, failures)


__all__ = [
    "ACCEPTANCE_SOURCE_SNAPSHOT_PROFILE",
    "AcceptanceSourceSnapshot",
    "AcceptanceSourceSnapshotError",
    "cleanup_acceptance_source_snapshot",
    "create_acceptance_source_snapshot",
    "require_acceptance_source_snapshot",
]
