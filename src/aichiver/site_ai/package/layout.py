from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import stat
from threading import Lock

from aichiver.integer_limits import (
    validate_nonzero_signed_int32,
    validate_signed_int32,
)
from aichiver.paths import DEFAULT_PROJECT_ROOT, scripts_root, site_packages_root_in

_JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_NEGATIVE_JOB_ID_RE = re.compile(r"-[1-9][0-9]*\Z")
_REVISION_SEGMENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


class PackageLayoutError(ValueError):
    """A package-store identifier or configured path is unsafe."""


@dataclass(frozen=True, slots=True)
class PackageLayout:
    """All filesystem locations owned by the package store.

    ``state_root`` contains no main-project source. ``default_package_root`` is
    the application deployment source for package ``0``. Package ``0`` never
    receives a candidate, Git ref, or copied deployment tree.
    """

    state_root: Path
    default_package_root: Path
    project_root: Path | None = None
    _durability_lock: Lock = field(
        default_factory=Lock,
        init=False,
        repr=False,
        compare=False,
    )
    _durable_directories: dict[Path, tuple[int, int]] = field(
        default_factory=dict,
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        state_root = _absolute(self.state_root)
        default_root = _absolute(self.default_package_root)
        project_root = (
            _absolute(self.project_root) if self.project_root is not None else None
        )
        if (
            state_root == default_root
            or _contains(state_root, default_root)
            or _contains(default_root, state_root)
        ):
            raise PackageLayoutError(
                "package state and default package directories must not overlap"
            )
        if project_root is not None and _contains(project_root, state_root):
            raise PackageLayoutError(
                "non-zero package state must be outside the main project"
            )
        if project_root is not None and not _contains(project_root, default_root):
            raise PackageLayoutError(
                "default package must be inside the main project"
            )
        object.__setattr__(self, "state_root", state_root)
        object.__setattr__(self, "default_package_root", default_root)
        object.__setattr__(self, "project_root", project_root)

    @property
    def repository(self) -> Path:
        return self.state_root / "packages.git"

    @property
    def repository_lock(self) -> Path:
        return self.state_root / "repository.lock"

    @property
    def repository_ready(self) -> Path:
        return self.state_root / "repository.ready"

    @property
    def candidates(self) -> Path:
        return self.state_root / "candidates"

    @property
    def knowledge_proposals(self) -> Path:
        return self.state_root / "knowledge-proposals"

    @property
    def resources(self) -> Path:
        """Persistent package-owned files, separate from immutable package code."""

        return self.state_root / "resources"

    def package_resources(self, package_id_value: object) -> Path:
        return self.resources / str(package_id(package_id_value))

    def ensure_package_resources(self, package_id_value: object) -> Path:
        """Return a private, durable mutable-state directory for one package.

        Package source and committed static resources remain in immutable release
        trees.  This location is deliberately outside those trees and persists
        across normal operations and release revisions until lifecycle cleanup.
        """

        package = package_id(package_id_value)
        root = self.package_resources(package)
        with self._durability_lock:
            self._ensure_directory_durably(self.resources)
            identity = self._ensure_directory_durably(root)
            _set_private_directory_mode(root, identity)
            observed = _plain_directory_identity(root)
            if observed != identity:
                raise PackageLayoutError(
                    "package resource directory changed during initialization"
                )
            self._durable_directories[root] = identity
        return root

    def discard_package_resources(self, package_id_value: object) -> bool:
        """Remove one non-default package's mutable state after lifecycle lock.

        The caller must already hold ``package_asset_lock`` for this package.
        This intentionally does not remove immutable source/release trees, and
        refuses symlinks or non-regular entries rather than following them.
        """

        package = nondefault_package_id(package_id_value)
        root = self.package_resources(package)
        with self._durability_lock:
            self._ensure_directory_durably(self.resources)
            removed = _remove_plain_directory_child(self.resources, root.name)
            # Persist both an actual removal and a checked idempotent no-op.
            _sync_directory(self.resources)
            if removed:
                self._durable_directories.pop(root, None)
            return removed

    @property
    def runtime(self) -> Path:
        return self.state_root / "runtime"

    @property
    def releases(self) -> Path:
        return self.runtime / "releases"

    @property
    def export_staging(self) -> Path:
        return self.runtime / "export-staging"

    @property
    def asset_locks(self) -> Path:
        return self.state_root / "asset-locks"

    def ensure_directories(self) -> None:
        directories = (
            self.state_root,
            self.candidates,
            self.knowledge_proposals,
            self.resources,
            self.runtime,
            self.releases,
            self.export_staging,
            self.asset_locks,
        )
        with self._durability_lock:
            for directory in directories:
                self._ensure_directory_durably(directory)

    def sync_state_root(self) -> None:
        """Persist entries created directly below the package state root."""

        with self._durability_lock:
            identity = self._ensure_directory_durably(self.state_root)
            _sync_directory(self.state_root)
            observed = _plain_directory_identity(self.state_root)
            if observed != identity:
                raise PackageLayoutError(
                    "package state root changed during its durability barrier"
                )
            self._durable_directories[self.state_root] = identity

    def _ensure_directory_durably(self, directory: Path) -> tuple[int, int]:
        for path, identity in _ensure_plain_directory_chain(directory):
            if self._durable_directories.get(path) == identity:
                continue
            _sync_directory(path)
            if path.parent != path:
                _sync_directory(path.parent)
            observed = _plain_directory_identity(path)
            if observed != identity:
                raise PackageLayoutError(
                    f"package-store directory changed during initialization: {path}"
                )
            self._durable_directories[path] = identity
        return _plain_directory_identity(directory)

    def candidate(self, job_id: object) -> Path:
        return self.candidates / normalize_job_id(job_id)

    def candidate_claim(self, job_id: object, claim_epoch: object) -> Path:
        epoch = _positive_claim_epoch(claim_epoch)
        return self.candidate(job_id) / "claims" / str(epoch)

    def candidate_workspace(self, job_id: object, claim_epoch: object) -> Path:
        return self.candidate_claim(job_id, claim_epoch) / "work"

    def candidate_index(self, job_id: object, claim_epoch: object) -> Path:
        return self.candidate_claim(job_id, claim_epoch) / "git.index"

    def job_ref(self, job_id: object, claim_epoch: object, kind: str) -> str:
        if kind not in {"current", "best"}:
            raise PackageLayoutError("job ref kind must be current or best")
        return (
            f"refs/jobs/{normalize_job_id(job_id)}/"
            f"{_positive_claim_epoch(claim_epoch)}/{kind}"
        )

    def revision_ref(self, package_id: object, commit_oid: object) -> str:
        commit = normalize_revision_segment(commit_oid)
        return (
            f"refs/packages/{nondefault_package_id(package_id)}/"
            f"revisions/{commit}"
        )

    def package_releases(self, package_id: object) -> Path:
        return self.releases / str(nondefault_package_id(package_id))

    def release(self, package_id: object, commit_oid: object) -> Path:
        return self.package_releases(package_id) / normalize_revision_segment(commit_oid)

    def asset_lock(self, package_id: object) -> Path:
        return self.asset_locks / f"{nondefault_package_id(package_id)}.lock"


def default_package_layout() -> PackageLayout:
    from aichiver.settings import get_settings

    settings = get_settings()
    state_root = Path(settings.site_ai_package_store_root).expanduser()
    return PackageLayout(
        state_root=state_root,
        default_package_root=(
            site_packages_root_in(scripts_root(settings.scripts_root)) / "0"
        ),
        project_root=DEFAULT_PROJECT_ROOT,
    )


def package_id(value: object) -> int:
    if isinstance(value, bool):
        raise PackageLayoutError("package_id must be a canonical signed integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise PackageLayoutError(
            "package_id must be a canonical signed integer"
        ) from exc
    if str(parsed) != str(value):
        raise PackageLayoutError("package_id must use canonical decimal spelling")
    try:
        return validate_signed_int32(parsed, label="package_id")
    except ValueError as exc:
        raise PackageLayoutError(str(exc)) from exc


def nondefault_package_id(value: object) -> int:
    parsed = package_id(value)
    try:
        return validate_nonzero_signed_int32(parsed, label="non-default package_id")
    except ValueError as exc:
        raise PackageLayoutError(
            "package 0 is not managed by the non-zero package store"
        ) from exc


def normalize_job_id(value: object) -> str:
    text = str(value) if isinstance(value, str) else ""
    if _NEGATIVE_JOB_ID_RE.fullmatch(text):
        try:
            validate_signed_int32(int(text), label="job_id")
        except ValueError as exc:
            raise PackageLayoutError(str(exc)) from exc
        return text
    if (
        not _JOB_ID_RE.fullmatch(text)
        or ".." in text
        or text.endswith((".", ".lock"))
    ):
        raise PackageLayoutError("job_id must be a safe canonical path/ref segment")
    return text


def _positive_claim_epoch(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise PackageLayoutError("claim_epoch must be a positive integer")
    try:
        return validate_signed_int32(value, label="claim_epoch")
    except ValueError as exc:
        raise PackageLayoutError(str(exc)) from exc


def normalize_revision_segment(value: object) -> str:
    """Validate an already repository-owned revision for use in a path."""

    text = str(value) if isinstance(value, str) else ""
    if not _REVISION_SEGMENT_RE.fullmatch(text) or text in {".", ".."}:
        raise PackageLayoutError("source revision is not a safe path segment")
    return text


def _absolute(path: object) -> Path:
    expanded = os.fspath(Path(path).expanduser())
    return Path(os.path.realpath(os.path.abspath(expanded)))


def _contains(root: Path, child: Path) -> bool:
    try:
        child.relative_to(root)
    except ValueError:
        return False
    return True


def _ensure_plain_directory_chain(
    path: Path,
) -> Iterator[tuple[Path, tuple[int, int]]]:
    missing: list[Path] = []
    anchor = path
    while True:
        try:
            anchor_identity = _plain_directory_identity(anchor)
            break
        except PackageLayoutError:
            try:
                anchor.lstat()
            except FileNotFoundError:
                missing.append(anchor)
                parent = anchor.parent
                if parent == anchor:
                    raise PackageLayoutError(
                        f"package-store directory has no existing anchor: {path}"
                    )
                anchor = parent
                continue
            except OSError:
                pass
            raise

    if missing:
        # Re-synchronize the observed anchor as well: it may be the surviving
        # directory from a process that crashed between mkdir and parent fsync.
        yield anchor, anchor_identity
    for directory in reversed(missing):
        try:
            directory.mkdir()
        except FileExistsError:
            pass
        except OSError as exc:
            raise PackageLayoutError(
                f"package-store directory cannot be created: {directory}"
            ) from exc
        # Yield before creating the next descendant. The caller persists this
        # directory and its parent while this generator is suspended.
        yield directory, _plain_directory_identity(directory)
    if not missing:
        yield path, anchor_identity


def _plain_directory_identity(path: Path) -> tuple[int, int]:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise PackageLayoutError(
            f"package-store directory is unavailable: {path}"
        ) from exc
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise PackageLayoutError(f"package-store path is not a plain directory: {path}")
    return metadata.st_dev, metadata.st_ino


def _set_private_directory_mode(
    path: Path,
    expected_identity: tuple[int, int],
) -> None:
    """Set one already-proved directory to ``0700`` without following links."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise PackageLayoutError(
            f"package resource directory cannot be opened: {path}"
        ) from exc
    try:
        before = os.fstat(descriptor)
        identity = (before.st_dev, before.st_ino)
        if (
            not stat.S_ISDIR(before.st_mode)
            or stat.S_ISLNK(before.st_mode)
            or identity != expected_identity
        ):
            raise PackageLayoutError(
                f"package resource directory is not a plain directory: {path}"
            )
        os.fchmod(descriptor, 0o700)
        os.fsync(descriptor)
        after = os.fstat(descriptor)
    except PackageLayoutError:
        raise
    except OSError as exc:
        raise PackageLayoutError(
            f"package resource directory cannot be initialized: {path}"
        ) from exc
    finally:
        os.close(descriptor)
    if (after.st_dev, after.st_ino) != expected_identity:
        raise PackageLayoutError(
            f"package resource directory changed during initialization: {path}"
        )
    if _plain_directory_identity(path) != expected_identity:
        raise PackageLayoutError(
            f"package resource directory changed during initialization: {path}"
        )


def _remove_plain_directory_child(parent: Path, name: str) -> bool:
    """Delete one private directory child through no-follow descriptors."""

    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory:
        raise PackageLayoutError("secure package resource cleanup is unavailable")
    flags = os.O_RDONLY | os.O_CLOEXEC | directory | nofollow
    try:
        parent_fd = os.open(parent, flags)
    except OSError as exc:
        raise PackageLayoutError(
            f"package resource parent is unavailable: {parent}"
        ) from exc
    try:
        parent_metadata = os.fstat(parent_fd)
        if not stat.S_ISDIR(parent_metadata.st_mode):
            raise PackageLayoutError(
                f"package resource parent is not a plain directory: {parent}"
            )
        try:
            metadata = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise PackageLayoutError("package resource directory is unavailable") from exc
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise PackageLayoutError("package resource directory is not a plain directory")
        _remove_plain_directory_at(
            parent_fd,
            name,
            (metadata.st_dev, metadata.st_ino),
        )
        os.fsync(parent_fd)
        return True
    except PackageLayoutError:
        raise
    except OSError as exc:
        raise PackageLayoutError("package resource cleanup failed") from exc
    finally:
        os.close(parent_fd)


def _remove_plain_directory_at(
    parent_fd: int,
    name: str,
    expected_identity: tuple[int, int],
) -> None:
    """Recursively remove a proved directory without traversing a link."""

    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        descriptor = os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise PackageLayoutError("package resource directory cannot be opened") from exc
    try:
        metadata = os.fstat(descriptor)
        identity = (metadata.st_dev, metadata.st_ino)
        if not stat.S_ISDIR(metadata.st_mode) or identity != expected_identity:
            raise PackageLayoutError("package resource directory changed during cleanup")
        # A package may have made a state subdirectory read-only.  It remains
        # package-owned, so restore private owner permissions before unlinking.
        os.fchmod(descriptor, 0o700)
        for child in os.listdir(descriptor):
            child_metadata = os.stat(
                child,
                dir_fd=descriptor,
                follow_symlinks=False,
            )
            if stat.S_ISLNK(child_metadata.st_mode):
                raise PackageLayoutError("package resource tree contains a symlink")
            if stat.S_ISDIR(child_metadata.st_mode):
                _remove_plain_directory_at(
                    descriptor,
                    child,
                    (child_metadata.st_dev, child_metadata.st_ino),
                )
                continue
            if not stat.S_ISREG(child_metadata.st_mode) or child_metadata.st_nlink != 1:
                raise PackageLayoutError(
                    "package resource tree contains a non-private regular file"
                )
            os.unlink(child, dir_fd=descriptor)
        visible = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if (visible.st_dev, visible.st_ino) != expected_identity:
            raise PackageLayoutError("package resource directory changed during cleanup")
    except PackageLayoutError:
        raise
    except OSError as exc:
        raise PackageLayoutError("package resource cleanup failed") from exc
    finally:
        os.close(descriptor)
    try:
        os.rmdir(name, dir_fd=parent_fd)
    except OSError as exc:
        raise PackageLayoutError("package resource cleanup failed") from exc


def _sync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise PackageLayoutError(
            f"package-store directory cannot be opened for sync: {path}"
        ) from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISDIR(before.st_mode) or stat.S_ISLNK(before.st_mode):
            raise PackageLayoutError(
                f"package-store path is not a plain directory: {path}"
            )
        os.fsync(descriptor)
        after = os.fstat(descriptor)
    except PackageLayoutError:
        raise
    except OSError as exc:
        raise PackageLayoutError(
            f"package-store directory cannot be synchronized: {path}"
        ) from exc
    finally:
        os.close(descriptor)
    opened_identity = (before.st_dev, before.st_ino)
    if (after.st_dev, after.st_ino) != opened_identity:
        raise PackageLayoutError(
            f"package-store directory changed while being synchronized: {path}"
        )
    if _plain_directory_identity(path) != opened_identity:
        raise PackageLayoutError(
            f"package-store directory changed while being synchronized: {path}"
        )


__all__ = [
    "PackageLayout",
    "PackageLayoutError",
    "default_package_layout",
    "normalize_job_id",
    "normalize_revision_segment",
    "nondefault_package_id",
    "package_id",
]
