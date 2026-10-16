"""The bare Git object store holding every non-zero package revision."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
import io
import os
from pathlib import Path
import subprocess
import tarfile
from uuid import uuid4

from aichiver.authoring.global_notes import GLOBAL_NOTES_FILENAME
from aichiver.infra.durable_fs import publish_directory
from aichiver.packages.layout import PackageLayout

_ENV = {
    **{name: value for name, value in os.environ.items() if not name.startswith("GIT_")},
    "GIT_AUTHOR_NAME": "Aichiver Site-AI",
    "GIT_AUTHOR_EMAIL": "site-ai@aichiver.invalid",
    "GIT_COMMITTER_NAME": "Aichiver Site-AI",
    "GIT_COMMITTER_EMAIL": "site-ai@aichiver.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "LC_ALL": "C",
}
# Objects and refs are fsynced by Git; garbage collection only runs explicitly.
_CONFIG = (("core.fsync", "committed"), ("gc.auto", "0"))


class PackageRepositoryError(RuntimeError):
    """A Git command failed."""


class PackageRepository:
    """Claim commits, package revision refs and exact commit exports."""

    def __init__(self, layout: PackageLayout) -> None:
        self.layout = layout
        self.path = layout.repository

    def ensure(self) -> None:
        if not (self.path / "HEAD").exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._git("init", "--bare", "--quiet", str(self.path))
        for key, value in _CONFIG:
            self._git("config", key, value)

    def commit_candidate(self, *, job_id: int, claim_epoch: int, base_commit: str | None) -> str:
        """Commit the claim workspace on top of its latest candidate or ``base_commit``."""

        work = self.layout.candidate_workspace(job_id, claim_epoch)
        index = self.layout.candidate_index(job_id, claim_epoch)
        ref = self.layout.job_ref(job_id, claim_epoch)
        parent = self.candidate_commit(job_id, claim_epoch) or base_commit
        env = {"GIT_INDEX_FILE": str(index), "GIT_WORK_TREE": str(work)}
        Path(f"{index}.lock").unlink(missing_ok=True)  # left by an interrupted commit of this claim
        self._git("read-tree", parent or "--empty", env=env)
        self._git("add", "--all", "--", ".", cwd=work, env=env)
        # Round-local notes never become package source.
        self._git("update-index", "--force-remove", "--", GLOBAL_NOTES_FILENAME, cwd=work, env=env)
        tree = self._text("write-tree", env=env)
        if parent is not None and tree == self._text("rev-parse", f"{parent}^{{tree}}"):
            commit = parent
        else:
            commit = self._text(
                "commit-tree", tree, *(("-p", parent) if parent else ()),
                "-m", f"Site-AI candidate for job {job_id} claim {claim_epoch}",
            )
        self._git("update-ref", ref, commit)
        return commit

    def candidate_commit(self, job_id: int, claim_epoch: int) -> str | None:
        return self._text("for-each-ref", "--format=%(objectname)", self.layout.job_ref(job_id, claim_epoch)) or None

    def retain_candidate(self, *, job_id: int, claim_epoch: int, commit_oid: str) -> None:
        """Make an earlier claim's candidate the base of this claim's commits."""
        self._git("update-ref", self.layout.job_ref(job_id, claim_epoch), commit_oid)

    def retain_revision(self, package_id: int, commit_oid: str) -> None:
        """Keep a published revision reachable for as long as its ref exists."""
        self._git("update-ref", self.layout.revision_ref(package_id, commit_oid), commit_oid)

    def job_claim_refs(self, job_id: int | None = None) -> list[tuple[str, str]]:
        return self._refs("refs/jobs" if job_id is None else f"refs/jobs/{job_id}")

    def revision_refs(self, package_id: int | None = None) -> list[tuple[str, str]]:
        return self._refs(
            "refs/packages" if package_id is None else f"refs/packages/{package_id}/revisions"
        )

    def delete_refs(self, refs: Iterable[str]) -> None:
        payload = "".join(f"delete {ref}\n" for ref in refs)
        if payload:
            self._git("update-ref", "--stdin", input=payload.encode())

    def export_commit(self, commit_oid: str, destination: Path) -> Path:
        """Publish one commit's tree as a new read-only directory."""

        archive = self._git("archive", "--format=tar", commit_oid)
        staging = destination.with_name(f".{destination.name}.{uuid4().hex}")
        staging.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(staging, filter="data")
        for path in (*staging.rglob("*"), staging):
            path.chmod(path.stat().st_mode & ~0o222)
        publish_directory(staging, destination)
        return destination

    def collect_garbage(self, *, prune_before: datetime) -> None:
        """Pack unreachable objects into a cruft pack and drop those older than the grace."""
        cutoff = prune_before.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._git("gc", "--quiet", "--cruft", f"--prune={cutoff}", timeout=None)

    def _refs(self, prefix: str) -> list[tuple[str, str]]:
        listing = self._text("for-each-ref", "--format=%(refname) %(objectname)", prefix)
        return [tuple(line.split(" ")) for line in listing.splitlines()]  # type: ignore[misc]

    def _text(self, *arguments: str, **options: object) -> str:
        return self._git(*arguments, **options).decode().strip()

    def _git(
        self, *arguments: str, input: bytes | None = None, cwd: Path | None = None,
        env: dict[str, str] | None = None, timeout: float | None = 120,
    ) -> bytes:
        result = subprocess.run(
            ["git", f"--git-dir={self.path}", *arguments], input=input, cwd=cwd,
            env={**_ENV, **(env or {})}, capture_output=True, timeout=timeout,
        )
        if result.returncode:
            detail = result.stderr.decode(errors="replace").strip()[:1000]
            raise PackageRepositoryError(detail or f"git {arguments[0]} failed")
        return result.stdout


__all__ = ["PackageRepository", "PackageRepositoryError"]
