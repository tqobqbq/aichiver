"""Filesystem locations of the package store and the per-package asset lock."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
from threading import Lock, RLock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aichiver.config import Settings

_COMMIT_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_PACKAGE_LOCKS: dict[int, RLock] = {}
_PACKAGE_LOCKS_GUARD = Lock()


def is_canonical_relative_path(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        bool(value) and "\\" not in value and "\x00" not in value and not path.is_absolute()
        and path.as_posix() == value and {".", ".."}.isdisjoint(path.parts)
    )


@contextmanager
def package_lock(package_id: int) -> Iterator[None]:
    """Serialize this process's work on one package's exports, frontend and resources."""

    with _PACKAGE_LOCKS_GUARD:
        lock = _PACKAGE_LOCKS.setdefault(package_id, RLock())
    with lock:
        yield


@dataclass(frozen=True, slots=True)
class PackageLayout:
    """``state_root`` holds revisions; package 0 initially uses deployment source."""

    state_root: Path
    default_package_root: Path

    @property
    def repository(self) -> Path:
        return self.state_root / "packages.git"

    @property
    def candidates(self) -> Path:
        return self.state_root / "candidates"

    @property
    def resources(self) -> Path:
        return self.state_root / "resources"

    @property
    def releases(self) -> Path:
        return self.state_root / "runtime" / "releases"

    @property
    def frontend_releases(self) -> Path:
        return self.state_root / "runtime" / "frontend"

    @property
    def pycache(self) -> Path:
        """Cells' bytecode cache (``sys.pycache_prefix``); exports stay pristine."""
        return self.state_root / "runtime" / "pycache"

    def ensure_directories(self) -> None:
        for directory in (self.candidates, self.resources, self.releases, self.frontend_releases):
            directory.mkdir(parents=True, exist_ok=True)

    def package_resources(self, package_id: int) -> Path:
        """Persistent package-owned files, outside immutable source and releases."""
        path = self.resources / str(package_id)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return path

    def candidate(self, job_id: int) -> Path:
        return self.candidates / str(job_id)

    def candidate_workspace(self, job_id: int) -> Path:
        return self.candidate(job_id) / "work"

    def candidate_index(self, job_id: int, claim_epoch: int) -> Path:
        return self.candidate(job_id) / "claims" / str(claim_epoch) / "git.index"

    @staticmethod
    def job_ref(job_id: int, claim_epoch: int) -> str:
        return f"refs/jobs/{job_id}/{claim_epoch}/current"

    @staticmethod
    def revision_ref(package_id: int, commit_oid: str) -> str:
        return f"refs/packages/{package_id}/revisions/{commit_oid}"

    def package_releases(self, package_id: int) -> Path:
        return self.releases / str(package_id)

    def release(self, package_id: int, commit_oid: str) -> Path:
        # The database value becomes a path segment here.
        if _COMMIT_RE.fullmatch(commit_oid) is None:
            raise ValueError(f"not a Git commit id: {commit_oid!r}")
        return self.package_releases(package_id) / commit_oid


def default_package_layout(settings: Settings | None = None) -> PackageLayout:
    from aichiver.config import get_settings

    settings = settings or get_settings()
    return PackageLayout(
        Path(settings.site_ai_package_store_root),
        Path(settings.scripts_root).expanduser().resolve() / "site_packages" / "0",
    )


__all__ = ["PackageLayout", "default_package_layout", "is_canonical_relative_path", "package_lock"]
