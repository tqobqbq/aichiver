"""Claim-scoped writable directories used only while authoring a commit."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
from uuid import uuid4

from aichiver.site_ai.package.layout import PackageLayout, normalize_job_id


class CandidateWorkspaceError(RuntimeError):
    """A claim workspace is missing, unsafe, or could not be prepared."""


class CandidateWorkspaceStore:
    """Own ordinary model workspaces; Git commits own every durable revision."""

    def __init__(self, layout: PackageLayout) -> None:
        self.layout = layout

    def prepare(
        self,
        *,
        job_id: object,
        claim_epoch: int,
        source: Path | None,
    ) -> Path:
        self.layout.ensure_directories()
        workspace = self.layout.candidate_workspace(_job_id(job_id), claim_epoch)
        if workspace.exists() or workspace.is_symlink():
            _require_directory(workspace)
            return workspace

        claim = workspace.parent
        claim.mkdir(parents=True, exist_ok=True)
        _require_directory(claim)
        staging = claim / f".{workspace.name}.{uuid4().hex}.staging"
        try:
            if source is None:
                staging.mkdir(mode=0o700)
            else:
                _require_directory(source)
                shutil.copytree(source, staging, symlinks=False)
                _make_writable(staging)
            try:
                os.rename(staging, workspace)
            except FileExistsError:
                _require_directory(workspace)
            return workspace
        finally:
            if staging.exists() and not staging.is_symlink():
                shutil.rmtree(staging)

    def discard_claim(self, job_id: object, claim_epoch: int) -> bool:
        claim = self.layout.candidate_claim(_job_id(job_id), claim_epoch)
        return _discard_directory(claim)

    def discard_job(self, job_id: object) -> bool:
        root = self.layout.candidate(_job_id(job_id))
        return _discard_directory(root)

    def discard_other_claims(
        self,
        job_id: object,
        *,
        keep_claim_epoch: int,
    ) -> tuple[int, ...]:
        """Remove every inactive claim directory after durable takeover."""

        keep = _claim_epoch(keep_claim_epoch)
        claims = self.layout.candidate(_job_id(job_id)) / "claims"
        if not claims.exists() and not claims.is_symlink():
            return ()
        _require_directory(claims)
        removed: list[int] = []
        for claim in claims.iterdir():
            _require_directory(claim)
            epoch = _claim_epoch(claim.name)
            if epoch == keep:
                continue
            _discard_directory(claim)
            removed.append(epoch)
        return tuple(sorted(removed))

    def job_ids(self) -> tuple[str, ...]:
        self.layout.ensure_directories()
        jobs: list[str] = []
        for path in self.layout.candidates.iterdir():
            _require_directory(path)
            jobs.append(normalize_job_id(path.name))
        return tuple(sorted(jobs))


def _require_directory(path: Path) -> None:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise CandidateWorkspaceError(f"candidate directory is unavailable: {path}") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise CandidateWorkspaceError(f"candidate path is not a directory: {path}")


def _make_writable(root: Path) -> None:
    for directory, names, files in os.walk(root, topdown=False, followlinks=False):
        base = Path(directory)
        for name in files:
            path = base / name
            metadata = path.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
                raise CandidateWorkspaceError("candidate source contains a special entry")
            path.chmod(0o700 if metadata.st_mode & 0o111 else 0o600)
        for name in names:
            path = base / name
            _require_directory(path)
            path.chmod(0o700)
        base.chmod(0o700)


def _discard_directory(path: Path) -> bool:
    if not path.exists() and not path.is_symlink():
        return False
    _require_directory(path)
    _make_writable(path)
    shutil.rmtree(path)
    return True


def _claim_epoch(value: object) -> int:
    if isinstance(value, bool):
        raise CandidateWorkspaceError("claim epoch is invalid")
    try:
        epoch = int(value)
    except (TypeError, ValueError) as exc:
        raise CandidateWorkspaceError("claim epoch is invalid") from exc
    if epoch <= 0 or str(epoch) != str(value):
        raise CandidateWorkspaceError("claim epoch is invalid")
    return epoch


def _job_id(value: object) -> str:
    if isinstance(value, bool):
        raise CandidateWorkspaceError("candidate job id is invalid")
    try:
        return normalize_job_id(str(value))
    except ValueError as exc:
        raise CandidateWorkspaceError("candidate job id is invalid") from exc


__all__ = ["CandidateWorkspaceError", "CandidateWorkspaceStore"]
