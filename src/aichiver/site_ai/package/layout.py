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
_OBJECT_ID_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


class PackageLayoutError(ValueError):
    """A package-store identifier or configured path is unsafe."""


@dataclass(frozen=True, slots=True)
class PackageLayout:
    """All filesystem locations owned by the package store.

    ``state_root`` contains no main-project source. ``default_package_root`` is
    deployment input for package ``0``; workers only read its digest-addressed
    immutable deployment stored below ``state_root``. Package ``0`` never
    receives a candidate or Git ref.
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
    def runtime(self) -> Path:
        return self.state_root / "runtime"

    @property
    def releases(self) -> Path:
        return self.runtime / "releases"

    @property
    def release_staging(self) -> Path:
        return self.runtime / "staging"

    @property
    def pointers(self) -> Path:
        return self.runtime / "current"

    @property
    def pointer_locks(self) -> Path:
        return self.runtime / "locks"

    @property
    def default_deployment_root(self) -> Path:
        return self.runtime / "package-0"

    @property
    def default_deployments(self) -> Path:
        return self.default_deployment_root / "deployments"

    @property
    def default_deployment_staging(self) -> Path:
        return self.default_deployment_root / "staging"

    @property
    def default_deployment_pointer(self) -> Path:
        return self.default_deployment_root / "current.json"

    @property
    def default_deployment_lock(self) -> Path:
        return self.default_deployment_root / "deployment.lock"

    def default_deployment(self, digest: str) -> Path:
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise PackageLayoutError("default package digest must be lowercase SHA-256")
        return self.default_deployments / digest

    def ensure_directories(self) -> None:
        directories = (
            self.state_root,
            self.candidates,
            self.runtime,
            self.releases,
            self.release_staging,
            self.pointers,
            self.pointer_locks,
            self.default_deployment_root,
            self.default_deployments,
            self.default_deployment_staging,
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

    def accepted_ref(self, package_id: object) -> str:
        return f"refs/packages/{nondefault_package_id(package_id)}/accepted"

    def publishing_ref(
        self,
        package_id: object,
        job_id: object,
        kind: str,
    ) -> str:
        if kind not in {"base", "candidate"}:
            raise PackageLayoutError("publishing ref kind must be base or candidate")
        return (
            f"refs/packages/{nondefault_package_id(package_id)}/publishing/"
            f"{normalize_job_id(job_id)}/{kind}"
        )

    def package_releases(self, package_id: object) -> Path:
        return self.releases / str(nondefault_package_id(package_id))

    def release(self, package_id: object, commit_oid: object) -> Path:
        return self.package_releases(package_id) / normalize_object_id(commit_oid)

    def staged_release(self, package_id: object, token: object) -> Path:
        return self.release_staging / (
            f"{nondefault_package_id(package_id)}-{normalize_job_id(token)}"
        )

    def pointer(self, package_id: object) -> Path:
        return self.pointers / f"{nondefault_package_id(package_id)}.json"

    def pointer_lock(self, package_id: object) -> Path:
        return self.pointer_locks / f"{nondefault_package_id(package_id)}.lock"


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


def normalize_object_id(value: object) -> str:
    text = str(value) if isinstance(value, str) else ""
    if not _OBJECT_ID_RE.fullmatch(text):
        raise PackageLayoutError("Git object id must be canonical lowercase hex")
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
    "normalize_object_id",
    "nondefault_package_id",
    "package_id",
]
